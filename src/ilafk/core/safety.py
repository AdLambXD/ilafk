"""安全护栏：真人输入监视 + 动作许可 + 单实例锁。"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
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
    """

    SELF_INJECT_GRACE_S = 2.0
    POLL_S = 0.008

    # 值得逐帧看边沿的键（用于录制 + 判断真人在敲键盘）
    KEY_VKS: ClassVar[list[int]] = [
        *range(0x30, 0x3A),                    # 0-9
        *range(0x41, 0x5B),                    # A-Z
        0x08, 0x09, 0x0D, 0x1B, 0x20,          # backspace tab enter esc space
        0x10, 0x11, 0x12, 0x5B, 0x5C,          # shift ctrl alt win
        0x14, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22,  # caps ins del home end pgup pgdn
        0x25, 0x26, 0x27, 0x28,                # arrows
        *range(0x70, 0x7C),                    # F1-F12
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
        if self._on_event is not None:
            try:
                self._on_event(kind, detail)
            except Exception:  # pragma: no cover
                pass

    def note_inject(self, grace_s: float | None = None) -> None:
        """标记"我马上/刚刚注入了输入"，这段时间内的事件不算真人操作。"""
        grace = self.SELF_INJECT_GRACE_S if grace_s is None else grace_s
        with self._lock:
            self._injected_until = max(self._injected_until, time.monotonic() + grace)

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

    def _poll(self) -> None:
        now = time.monotonic()
        injected = now < self._injected_until

        # 1) 鼠标移动
        pos = win32.cursor_pos()
        moved = self._last_pos is not None and pos != self._last_pos
        self._last_pos = pos
        if moved and not injected:
            self.note_real("mouse-move", f"{pos[0]},{pos[1]}")

        # 2) 鼠标键
        for vk, name in self.MOUSE_VKS:
            down = win32.key_pressed(vk)
            if down and not injected and not self._prev_buttons.get(vk):
                self.note_real(f"mouse-{name}-down", f"{pos[0]},{pos[1]}")
            self._prev_buttons[vk] = down

        # 3) 键盘：只看按下边沿
        for vk in self.KEY_VKS:
            down = win32.key_pressed(vk)
            if down and not injected and not self._prev_keys.get(vk):
                self.note_real("key-down", str(vk))
            self._prev_keys[vk] = down

        # 4) 兜底：系统空闲时间突然归零，说明有输入（可能是上面没覆盖的键）
        if not injected and not moved:
            idle = win32.idle_ms()
            if 0 <= idle < self.POLL_S * 1000 * 1.5:
                self.note_real("activity", "")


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
