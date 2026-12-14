"""安全护栏：真人输入监视 + 动作许可 + 单实例锁。"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections import deque
from typing import ClassVar

from . import win32

log = logging.getLogger(__name__)


class ActionBlocked(RuntimeError):
    """当前不允许执行动作。"""


class RealInputWatcher:
    """判断"是不是真人正在操作"，并顺带采样真人鼠标轨迹。

    这台机器装不了全局低级钩子（SetWindowsHookExW 直接返回 0），所以改用轮询：

      - GetLastInputInfo → 距离上次任意键鼠输入多久（系统级，拦不住）
      - GetAsyncKeyState → 鼠标键 / 常用键的按下边沿（带细节，可用于录制）
      - GetCursorPos     → 真人鼠标轨迹（拟人参数标定用）

    自己注入的输入同样会刷新系统空闲时间，所以每次注入前后都记一笔
    note_inject()，在窗口期内把这些事件判定成"自己干的"。

    光有时间窗口不够：长动作会超出窗口，游戏自己也会挪光标（我们发完
    MOVE_ABSOLUTE 之后常会回中/吸附），光看"光标变了"必然误判。所以再加一层
    "我刚命令过的坐标"（note_inject(pos=...) 记录）：光标落在这些点 ±4px 内
    就是自己造成的；离开命令坐标、且连续两帧单帧位移 >4px 才算真人拖鼠标。
    """

    # 单次注入的默认豁免时长（动作作用域由 InputController 逐帧续）
    SELF_INJECT_GRACE_S = 2.0
    # 动作结束时续的尾巴
    SELF_INJECT_TAIL_S = 0.35
    POLL_S = 0.008
    # 兜底判据（见 _note_idle_reset）：系统空闲时间"被重置"= 有新输入。
    # 相邻两次重置至少隔这么久才算两次事件——同一个事件会被相邻好几轮轮询读到
    # （POLL_S 比任何判定窗都密），间隔不到一个动作的就并成一次。
    REPEAT_MIN_GAP_S = 0.20
    # 重置事件只在这个窗口里累计：窗口内凑够 2 次才说明有人在持续输入
    REPEAT_WINDOW_S = 1.5
    # idle 比上一轮少了至少这么多毫秒才算"被重置"（正常情况下只会随轮询间隔变大）
    IDLE_RESET_MIN_DROP_MS = POLL_S * 1000.0
    # 最近记住几个"我命令光标去过的点"
    COMMAND_POS_KEEP = 8
    # 落在命令坐标 ±这么多像素内，算自己造成的
    COMMAND_POS_TOLERANCE_PX = 4
    # 自己注入的鼠标按下边沿只认这么短的一段（游戏可能在点击前把光标挪走，
    # 光看坐标不可靠；但这段窗口必须短，不能把真人的点击一起盖掉）
    BUTTON_EDGE_GRACE_S = 0.08

    # 值得逐帧看边沿的键（用于录制 + 判断真人在敲键盘）
    KEY_VKS: ClassVar[list[int]] = [
        *range(0x30, 0x3A),                    # 0-9
        *range(0x41, 0x5B),                    # A-Z
        0x08, 0x09, 0x0D, 0x1B, 0x20,          # backspace tab enter esc space
        0x10, 0x11, 0x12, 0x5B, 0x5C,          # shift ctrl alt win
        0x14, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22,  # caps ins del home end pgup pgdn
        0x25, 0x26, 0x27, 0x28,                # arrows
        *range(0x70, 0x7C),                    # F1-F12
        *range(0x60, 0x6A),                    # 小键盘 0-9（NUMPAD0..9）
        0x6A, 0x6B, 0x6D, 0x6F,                # 小键盘 * + - /（0x6C/0x6E 是分隔符和小数点）
    ]
    MOUSE_VKS = ((win32.VK_LBUTTON, "left"), (win32.VK_RBUTTON, "right"), (win32.VK_MBUTTON, "middle"))

    def __init__(self, on_event=None) -> None:
        self.last_real_ts = 0.0
        self._on_event = on_event
        self._thread: threading.Thread | None = None
        self._running = False
        self._injected_until = 0.0
        self._lock = threading.Lock()
        self._prev_keys: dict[int, bool] = {}
        self._prev_buttons: dict[int, bool] = {}
        self._last_pos: tuple[int, int] | None = None
        # 刚命令过的光标落点（最近的 COMMAND_POS_KEEP 个）
        self._command_positions: deque[tuple[int, int]] = deque(maxlen=self.COMMAND_POS_KEEP)
        # 刚注入按下的键 → 豁免截止时间（它们的按下边沿不是真人）
        self._command_keys: dict[int, float] = {}
        # 刚注入按下的鼠标键名 → 截止时间
        self._command_buttons: dict[str, float] = {}
        # 上一帧是否已经是"离开命令坐标 + 明显位移"
        self._prev_excursion = False
        # 上一轮读到的系统空闲时间（毫秒；None = 还没读）
        self._prev_idle: int | None = None
        # 兜底判据认定过的"空闲时间被重置"的时刻（只留 REPEAT_WINDOW_S 内的）
        self._idle_resets: deque[float] = deque()

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="input-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None

    # ---------------- 查询 ----------------
    def real_recent(self, ms: int) -> bool:
        if self.last_real_ts <= 0:
            return False
        return (time.monotonic() - self.last_real_ts) * 1000.0 < ms

    def note_real(self, kind: str, detail: str = "") -> None:
        self.last_real_ts = time.monotonic()
        log.debug("真人输入：%s %s", kind, detail)
        if self._on_event is not None:
            try:
                self._on_event(kind, detail)
            except Exception:  # pragma: no cover
                pass

    def note_inject(
        self,
        grace_s: float | None = None,
        pos: tuple[int, int] | None = None,
        keys: tuple[int, ...] | list[int] | None = None,
        buttons: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        """标记"我马上/刚刚注入了输入"，这段时间内的事件不算真人操作。

        grace_s: 这次豁免多久，None 用 SELF_INJECT_GRACE_S（单次注入的默认豁免）。
        pos:     这次注入把光标放到的屏幕坐标，记下来供 _poll 区分是谁动的光标。
        keys:    这次注入按下的虚拟键，它们的按下边沿同样不算真人。
        buttons: 这次注入按下的鼠标键名（left/right/middle）。
        """
        grace = self.SELF_INJECT_GRACE_S if grace_s is None else grace_s
        now = time.monotonic()
        with self._lock:
            self._injected_until = max(self._injected_until, now + grace)
            if pos is not None:
                self._command_positions.append((int(pos[0]), int(pos[1])))
            if keys:
                for vk in keys:
                    key = int(vk)
                    self._command_keys[key] = max(self._command_keys.get(key, 0.0), now + grace)
            if buttons:
                edge_until = now + self.BUTTON_EDGE_GRACE_S
                for name in buttons:
                    key = str(name)
                    self._command_buttons[key] = max(self._command_buttons.get(key, 0.0), edge_until)

    # ---------------- 轮询线程 ----------------
    def _run(self) -> None:
        win32.enable_dpi_awareness()
        self._seed_state()
        while self._running:
            try:
                self._poll()
            except Exception:  # pragma: no cover
                log.debug("输入轮询异常", exc_info=True)
            time.sleep(self.POLL_S)

    def _seed_state(self) -> None:
        """先把当前按下的键记下来，避免启动瞬间误判成"刚按下"。"""
        self._prev_keys = {vk: win32.key_pressed(vk) for vk in self.KEY_VKS}
        self._prev_buttons = {vk: win32.key_pressed(vk) for vk, _ in self.MOUSE_VKS}
        self._last_pos = win32.cursor_pos()
        # 空闲时间也取个基线：重启监视线程时不能拿旧值当"上一轮"
        self._prev_idle = win32.idle_ms()
        self._idle_resets.clear()

    def _poll(self) -> None:
        now = time.monotonic()
        with self._lock:
            injected = now < self._injected_until
            command_positions = tuple(self._command_positions)
            command_keys = self._live(self._command_keys, now)
            command_buttons = self._live(self._command_buttons, now)

        # 1) 鼠标移动：只认"不在命令坐标上、而且连续两帧都在明显位移"的情况。
        #    我们自己的拟人轨迹 / 游戏回中光标→坐标对得上；游戏只是把光标挪回去
        #    的那一两帧→坐标对不上但通常发生在注入窗口尾巴里，也会被 injected 挡掉。
        pos = win32.cursor_pos()
        prev = self._last_pos
        self._last_pos = pos
        moved = prev is not None and pos != prev
        ours = self._near_command(pos, command_positions)
        if moved and not injected and not ours:
            dx = abs(pos[0] - prev[0])
            dy = abs(pos[1] - prev[1])
            if max(dx, dy) > self.COMMAND_POS_TOLERANCE_PX:
                if self._prev_excursion:
                    # 连续两帧都在离开命令坐标后大幅移动 → 真人在拖鼠标
                    self.note_real("mouse-move", f"{pos[0]},{pos[1]}")
                self._prev_excursion = True
            else:
                self._prev_excursion = False
        else:
            self._prev_excursion = False

        # 2) 鼠标键：真人在别处按下鼠标要立刻让行；我们自己刚注入的按下边沿、
        #    以及落在命令坐标上的按下都算自己干的。真人按键不受豁免窗口限制。
        for vk, name in self.MOUSE_VKS:
            down = win32.key_pressed(vk)
            if (
                down
                and not self._prev_buttons.get(vk)
                and not ours
                and name not in command_buttons
            ):
                self.note_real(f"mouse-{name}-down", f"{pos[0]},{pos[1]}")
            self._prev_buttons[vk] = down

        # 3) 键盘：只认真人按键的按下边沿（自己注入的键单独记账，不受时间窗口限制）
        for vk in self.KEY_VKS:
            down = win32.key_pressed(vk)
            if down and not self._prev_keys.get(vk) and vk not in command_keys:
                self.note_real("key-down", str(vk))
            self._prev_keys[vk] = down

        # 4) 兜底：系统空闲时间被"重置"= 有新输入（可能是上面没覆盖的东西：滚轮没有
        #    虚拟键，NumLock 关着的小键盘键也不在 GetAsyncKeyState 的常规键码里）。
        #
        #    判据不能是"idle 很小"：POLL_S=8ms 比任何判定窗都密，一个事件之后的几轮
        #    轮询都会读到"idle 很小"，所以"连续两次轮询都很小"这种窄化根本挡不住；
        #    而游戏自己产生的输入事件（发完 MOVE_ABSOLUTE 之后的回中/吸附等）同样会
        #    把系统空闲时间归零，于是没人动也报"检测到真人操作，让行"（实测 16:25:47
        #    那一次就是这么来的）。
        #
        #    改成看"重置"而不是"小"：idle 从上一轮明显倒退，才是刚刚发生了新事件。
        #    单次事件不算（游戏也会零星制造事件），只有 REPEAT_WINDOW_S 内出现了至少
        #    两次、且相邻两次相隔 >= REPEAT_MIN_GAP_S 的重置，才说明有人在持续输入
        #    （滚轮一格一格滚、小键盘连按）。相隔太近的两次是同一事件被相邻几轮轮询
        #    重复读到，并成一次。
        #
        #    注入尾巴里、光标刚被我们命令过、或者光标正在动（那是第 1 条的活儿，
        #    而且游戏回中光标同样会重置 idle）时一概不算。
        idle = win32.idle_ms()
        if idle >= 0:
            prev_idle = self._prev_idle
            self._prev_idle = idle
            if (
                prev_idle is not None
                and idle <= prev_idle - self.IDLE_RESET_MIN_DROP_MS
                and not injected
                and not moved
                and not ours
            ):
                self._note_idle_reset(now)

    def _note_idle_reset(self, now: float) -> None:
        """兜底判据：记一次"空闲时间被重置"，窗口内够频率就认定真人在持续输入。"""
        if self._idle_resets and now - self._idle_resets[-1] < self.REPEAT_MIN_GAP_S:
            # 同一个事件被相邻几轮轮询读到：不重复计数，也不往后推时间戳
            return
        while self._idle_resets and now - self._idle_resets[0] > self.REPEAT_WINDOW_S:
            self._idle_resets.popleft()
        self._idle_resets.append(now)
        if len(self._idle_resets) >= 2:
            self.note_real("activity", f"idle-reset x{len(self._idle_resets)}")

    @staticmethod
    def _live(store: dict, now: float) -> frozenset:
        """取出还没过期的键，顺便把过期的删掉（调用方需持有 _lock）。"""
        for key in [k for k, until in store.items() if until <= now]:
            del store[key]
        return frozenset(store)

    @classmethod
    def _near_command(cls, pos: tuple[int, int], command_positions: tuple[tuple[int, int], ...]) -> bool:
        """这个坐标是不是刚被我们命令过（含 ±4px 容差）。"""
        tol = cls.COMMAND_POS_TOLERANCE_PX
        return any(abs(pos[0] - x) <= tol and abs(pos[1] - y) <= tol for x, y in command_positions)


class SafetyGate:
    """所有动作前的统一检查点。"""

    def __init__(
        self,
        watcher: RealInputWatcher | None = None,
        window_provider=None,
        idle_grace_ms: int = 700,
        require_foreground: bool = True,
        stall_timeout_s: float = 300.0,
    ) -> None:
        self.watcher = watcher
        self._window_provider = window_provider
        self.idle_grace_ms = idle_grace_ms
        self.require_foreground = require_foreground
        self.stall_timeout_s = stall_timeout_s
        self.paused = False
        self.stopped = False
        self._last_progress = time.monotonic()
        self._reason = ""
        self._lock = threading.Lock()

    # ---------------- 状态 ----------------
    def pause(self, value: bool | None = None) -> bool:
        self.paused = (not self.paused) if value is None else bool(value)
        log.info("模块%s", "已暂停" if self.paused else "已恢复")
        return self.paused

    def stop(self) -> None:
        self.stopped = True
        self.paused = True
        log.warning("紧急停止：所有动作已终止")

    def resume(self) -> None:
        self.stopped = False
        self.paused = False
        self._last_progress = time.monotonic()

    def mark_progress(self) -> None:
        self._last_progress = time.monotonic()

    def stalled(self) -> bool:
        return (time.monotonic() - self._last_progress) > self.stall_timeout_s

    # ---------------- 检查 ----------------
    def ensure_can_act(self) -> None:
        if self.stopped:
            raise ActionBlocked("已紧急停止")
        if self.paused:
            raise ActionBlocked("模块已暂停")
        if self.watcher is not None and self.watcher.real_recent(self.idle_grace_ms):
            raise ActionBlocked("检测到真人操作，让行")
        if self.require_foreground and self._window_provider is not None:
            window = self._window_provider()
            if window is None:
                raise ActionBlocked("游戏窗口不存在")
            if not window.is_foreground:
                raise ActionBlocked("游戏不在前台")


class SingleInstance:
    """命名互斥量，避免两个进程抢着操作游戏。"""

    def __init__(self, name: str = "Local\\ilafk-singleton") -> None:
        self.name = name
        self._handle = None

    def acquire(self) -> bool:
        self._handle = win32._kernel32.CreateMutexW(None, False, self.name)
        return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS

    def release(self) -> None:
        if self._handle:
            win32._kernel32.CloseHandle(self._handle)
            self._handle = None


def is_running(name: str = "Local\\ilafk-singleton") -> bool:
    """主程序是不是还在跑（同名互斥量已存在）。校准前用它提醒用户。"""
    handle = win32._kernel32.CreateMutexW(None, False, name)
    try:
        return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    finally:
        if handle:
            win32._kernel32.CloseHandle(handle)
