"""输入层：SendInput 后端 + 拟人执行器。

后端做成接口，以后要换硬件 HID / Interception 只实现 InputBackend 即可，
上层模块完全不用改。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol

from . import win32
from .humanize import Humanizer, HumanProfile
from .safety import ActionBlocked, RealInputWatcher
from .window import GameWindow

log = logging.getLogger(__name__)

BUTTONS = {"left": (win32.MOUSEEVENTF_LEFTDOWN, win32.MOUSEEVENTF_LEFTUP),
           "right": (win32.MOUSEEVENTF_RIGHTDOWN, win32.MOUSEEVENTF_RIGHTUP),
           "middle": (win32.MOUSEEVENTF_MIDDLEDOWN, win32.MOUSEEVENTF_MIDDLEUP)}

VK_NAMES: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21, "pagedown": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "win": 0x5B,
}
for _i in range(1, 13):
    VK_NAMES[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_NAMES[_c] = ord(_c.upper())
for _c in "0123456789":
    VK_NAMES[_c] = ord(_c)


def vk_of(name: str) -> int:
    key = name.strip().lower()
    if key in VK_NAMES:
        return VK_NAMES[key]
    if len(key) == 1:
        return ord(key.upper())
    raise KeyError(f"不认识的键名: {name}")


class InputBackend(Protocol):
    name: str

    def move_abs(self, x: int, y: int) -> None: ...
    def mouse_down(self, button: str = "left") -> None: ...
    def mouse_up(self, button: str = "left") -> None: ...
    def wheel(self, delta: int) -> None: ...
    def key_down(self, vk: int) -> None: ...
    def key_up(self, vk: int) -> None: ...


class SendInputBackend:
    name = "sendinput"

    def __init__(self) -> None:
        self.vx, self.vy, self.vw, self.vh = win32.virtual_screen()

    def _scale(self, x: int, y: int) -> tuple[int, int]:
        # 归一化到虚拟桌面 0~65535 的绝对坐标
        nx = int(round((x - self.vx) * 65535 / max(1, self.vw - 1)))
        ny = int(round((y - self.vy) * 65535 / max(1, self.vh - 1)))
        return max(0, nx), max(0, ny)

    def move_abs(self, x: int, y: int) -> None:
        nx, ny = self._scale(x, y)
        win32.send_mouse(
            win32.MOUSEEVENTF_MOVE | win32.MOUSEEVENTF_ABSOLUTE | win32.MOUSEEVENTF_VIRTUALDESK,
            nx,
            ny,
        )

    def mouse_down(self, button: str = "left") -> None:
        win32.send_mouse(BUTTONS[button][0])

    def mouse_up(self, button: str = "left") -> None:
        win32.send_mouse(BUTTONS[button][1])

    def wheel(self, delta: int) -> None:
        win32.send_mouse(win32.MOUSEEVENTF_WHEEL, 0, 0, int(delta))

    def key_down(self, vk: int) -> None:
        scan = win32._user32.MapVirtualKeyW(vk, 0)
        win32.send_key(vk, scan, win32.KEYEVENTF_SCANCODE)

    def key_up(self, vk: int) -> None:
        scan = win32._user32.MapVirtualKeyW(vk, 0)
        win32.send_key(vk, scan, win32.KEYEVENTF_SCANCODE | win32.KEYEVENTF_KEYUP)


class InputController:
    """把"想点哪里"翻译成拟人动作。

    坐标约定：所有公开方法都用 **客户区像素**，内部换算到屏幕。

    硬约束：
      - 禁点区域（加速/购买/直播挂件）里的点一律拒绝
      - 默认拒绝按 Esc（游戏里 Esc 会弹退出确认）
    """

    # 每个公开动作进入时开豁免、每次底层注入前续、结束时再续一个尾巴。
    # 长动作靠逐帧续命，不再被固定的 SELF_INJECT_GRACE_S 卡住。
    INJECT_TAIL_S = RealInputWatcher.SELF_INJECT_TAIL_S

    def __init__(
        self,
        backend: InputBackend | None = None,
        humanizer: Humanizer | None = None,
        guard: Callable[[], None] | None = None,
        allow_escape: bool = False,
    ) -> None:
        self.backend = backend or SendInputBackend()
        self.humanizer = humanizer or Humanizer(HumanProfile())
        self.guard = guard
        self.on_inject: Callable[..., None] | None = None
        self.allow_escape = allow_escape
        self.window: GameWindow | None = None
        # (名称, 归一化矩形 x1,y1,x2,y2)
        self.blocked: list[tuple[str, tuple[float, float, float, float]]] = []

    def bind(self, window: GameWindow | None) -> None:
        self.window = window

    def set_blocked(self, entries: list[tuple[str, tuple[float, float, float, float]]]) -> None:
        self.blocked = list(entries)

    # ---------------- 内部 ----------------
    def _check(self) -> None:
        if self.guard is not None:
            self.guard()

    def _notify_inject(
        self,
        grace_s: float | None = None,
        pos: tuple[int, int] | None = None,
        keys: tuple[int, ...] | None = None,
        buttons: tuple[str, ...] | None = None,
    ) -> None:
        """告诉输入监视器"这段输入是我干的"。

        grace_s: 豁免时长，None 用动作尾长（逐帧续命即覆盖整个动作）
        pos:     这次注入命令光标去的地方（屏幕坐标），供监视器区分谁在动光标
        keys:    这次注入按下的虚拟键，它们的按下边沿不算真人
        buttons: 这次注入按下的鼠标键名，它们的按下边沿不算真人
        """
        if self.on_inject is None:
            return
        self.on_inject(
            grace_s=self.INJECT_TAIL_S if grace_s is None else grace_s,
            pos=pos,
            keys=keys,
            buttons=buttons,
        )

    def _begin_action(self) -> None:
        """动作开始：开一块豁免，免得自己的轨迹被判成真人。"""
        self._notify_inject()

    def _end_action(self) -> None:
        """动作结束（含异常路径）：续一个尾巴，盖住游戏对我们输入的反应。"""
        self._notify_inject(grace_s=self.INJECT_TAIL_S)

    def _move_abs(self, x: int, y: int) -> None:
        # 先记账再注入：监视器下一帧看到的光标位置就是这里
        self._notify_inject(pos=(x, y))
        self.backend.move_abs(x, y)

    def _mouse_down(self, button: str) -> None:
        self._notify_inject(buttons=(button,))
        self.backend.mouse_down(button)

    def _mouse_up(self, button: str) -> None:
        self._notify_inject(buttons=(button,))
        self.backend.mouse_up(button)

    def _key_down(self, vk: int) -> None:
        self._notify_inject(keys=(vk,))
        self.backend.key_down(vk)

    def _key_up(self, vk: int) -> None:
        self._notify_inject(keys=(vk,))
        self.backend.key_up(vk)

    def _wheel(self, delta: int) -> None:
        self._notify_inject()
        self.backend.wheel(delta)

    def _assert_allowed(self, x: int, y: int) -> None:
        if not self.blocked or self.window is None:
            return
        width, height = self.window.size
        if width <= 0 or height <= 0:
            return
        nx, ny = x / width, y / height
        for name, (x1, y1, x2, y2) in self.blocked:
            if x1 <= nx <= x2 and y1 <= ny <= y2:
                raise ActionBlocked(f"拒绝点击禁点区域「{name}」")

    def _to_screen(self, x: int, y: int) -> tuple[int, int]:
        if self.window is not None:
            return self.window.to_screen(x, y)
        return x, y

    def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        time.sleep(seconds)

    # ---------------- 动作 ----------------
    def move_to(self, x: int, y: int, humanize: bool = True) -> None:
        self._check()
        self._assert_allowed(x, y)
        self._begin_action()
        try:
            sx, sy = self._to_screen(x, y)
            if not humanize:
                self._move_abs(sx, sy)
                return
            start = win32.cursor_pos()
            plan = self.humanizer.plan_move(start, (sx, sy))
            for i, (px, py, dt) in enumerate(plan.points):
                if i % 8 == 0:
                    self._check()
                self._move_abs(int(round(px)), int(round(py)))
                self._sleep(dt)
            # 落点校正：偏差超过 2px 就补一下
            cx, cy = win32.cursor_pos()
            if abs(cx - sx) > 2 or abs(cy - sy) > 2:
                self._move_abs(sx, sy)
        finally:
            self._end_action()

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self._check()
        self._begin_action()
        try:
            self.move_to(x, y)
            self._sleep(self.humanizer.rng.uniform(0.06, 0.18))
            for _ in range(max(1, clicks)):
                self._check()
                hold = self.humanizer.click_hold()
                self._mouse_down(button)
                self._sleep(hold)
                self._mouse_up(button)
                if clicks > 1:
                    self._sleep(self.humanizer.rng.uniform(0.08, 0.18))
        finally:
            self._end_action()

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left", steps: int = 18) -> None:
        self._check()
        self._assert_allowed(x1, y1)
        self._assert_allowed(x2, y2)
        self._begin_action()
        try:
            self.move_to(x1, y1)
            self._sleep(self.humanizer.rng.uniform(0.08, 0.16))
            self._mouse_down(button)
            self._sleep(self.humanizer.rng.uniform(0.03, 0.06))
            try:
                sx, sy = self._to_screen(x1, y1)
                ex, ey = self._to_screen(x2, y2)
                for i in range(1, steps + 1):
                    self._check()
                    t = i / steps
                    # 拖拽也带缓入缓出
                    u = 10 * t**3 - 15 * t**4 + 6 * t**5
                    self._move_abs(int(round(sx + (ex - sx) * u)), int(round(sy + (ey - sy) * u)))
                    self._sleep(self.humanizer.rng.uniform(0.008, 0.02))
            finally:
                self._sleep(self.humanizer.rng.uniform(0.04, 0.08))
                self._mouse_up(button)
        finally:
            self._end_action()

    def press(self, key: str | int, hold: float | None = None) -> None:
        self._check()
        self._begin_action()
        try:
            vk = vk_of(key) if isinstance(key, str) else int(key)
            if vk == 0x1B and not self.allow_escape:
                raise ActionBlocked("禁止按 Esc：游戏里会弹出退出确认")
            hold = hold if hold is not None else self.humanizer.click_hold()
            self._key_down(vk)
            self._sleep(hold)
            self._key_up(vk)
        finally:
            self._end_action()

    def hotkey(self, *keys: str) -> None:
        self._begin_action()
        try:
            vks = [vk_of(k) if isinstance(k, str) else int(k) for k in keys]
            for vk in vks:
                self._key_down(vk)
                self._sleep(self.humanizer.rng.uniform(0.02, 0.05))
            for vk in reversed(vks):
                self._key_up(vk)
                self._sleep(self.humanizer.rng.uniform(0.02, 0.05))
        finally:
            self._end_action()

    def wheel(self, delta: int) -> None:
        self._check()
        self._begin_action()
        try:
            self._wheel(delta)
        finally:
            self._end_action()

    def idle_micro_move(self) -> None:
        """空闲时让鼠标像手搭在桌上一样轻微动一下。"""
        if self.humanizer.rng.random() > 0.5:
            return
        self._begin_action()
        try:
            x, y = win32.cursor_pos()
            dx, dy = self.humanizer.micro_offset()
            self._move_abs(int(x + dx), int(y + dy))
        finally:
            self._end_action()

