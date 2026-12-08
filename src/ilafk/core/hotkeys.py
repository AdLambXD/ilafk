"""全局热键（轮询版，不依赖任何第三方库）。

为什么不用 keyboard / 低级钩子：这台机器上 SetWindowsHookExW(WH_KEYBOARD_LL)
直接失败（错误 1426，系统策略不允许全局钩子），keyboard 库装钩子也是静默失败。
改成 GetAsyncKeyState 轮询：20ms 一轮，和窗口焦点无关，游戏全屏也能收到，
也不会因为注册冲突而失效。

combo 写法：`f6`、`ctrl+alt+1`、`shift+space`、`ctrl+alt+q`。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from . import win32

log = logging.getLogger(__name__)

POLL_S = 0.02
RETRIGGER_S = 0.35  # 同一个热键最短重复间隔

_MODIFIERS = {
    "ctrl": win32.VK_CONTROL,
    "control": win32.VK_CONTROL,
    "alt": win32.VK_MENU,
    "shift": win32.VK_SHIFT,
    "win": win32.VK_LWIN,
    "meta": win32.VK_LWIN,
}

_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "\\": 0xDC,
    "`": 0xC0,
}


def parse_combo(combo: str) -> tuple[list[int], int]:
    """'ctrl+alt+1' -> ([VK_CONTROL, VK_MENU], 0x31)。解析失败抛 ValueError。"""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("空热键")
    mods: list[int] = []
    main: int | None = None
    for part in parts:
        if part in _MODIFIERS:
            mods.append(_MODIFIERS[part])
            continue
        if main is not None:
            raise ValueError(f"热键里有多个主键: {combo}")
        main = _parse_key(part)
    if main is None:
        raise ValueError(f"热键缺少主键: {combo}")
    return mods, main


def _parse_key(name: str) -> int:
    if name in _KEYS:
        return _KEYS[name]
    if len(name) == 1:
        ch = name.upper()
        if "0" <= ch <= "9" or "A" <= ch <= "Z":
            return ord(ch)
    if name.startswith("f") and name[1:].isdigit():
        num = int(name[1:])
        if 1 <= num <= 24:
            return 0x6F + num  # VK_F1 = 0x70
    raise ValueError(f"认不出的键: {name}")


@dataclass
class _Binding:
    action: str
    mods: list[int]
    main: int
    was_down: bool = False
    last_fire: float = 0.0


class HotkeyManager:
    """后台线程轮询按键状态，命中组合就回调 handler(action)。"""

    def __init__(self, bindings: dict[str, str], handler) -> None:
        self.bindings = {action: combo for action, combo in bindings.items() if combo}
        self.handler = handler
        self._items: list[_Binding] = []
        self._thread: threading.Thread | None = None
        self._running = False
        self.available = False

    # ---------------- 生命周期 ----------------
    def start(self) -> bool:
        self._items = []
        for action, combo in self.bindings.items():
            try:
                mods, main = parse_combo(combo)
            except ValueError as exc:
                log.warning("热键解析失败 %s=%s: %s", action, combo, exc)
                continue
            self._items.append(_Binding(action, mods, main))
        if not self._items:
            log.warning("没有可用的热键绑定")
            return False
        # 先记下当前状态，避免启动瞬间把"已经按住的键"当成刚按下
        for item in self._items:
            item.was_down = self._is_down(item)
        self._running = True
        self._thread = threading.Thread(target=self._run, name="hotkey-poller", daemon=True)
        self._thread.start()
        self.available = True
        for action, combo in self.bindings.items():
            log.info("热键 %-14s -> %s", combo, action)
        return True

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None

    # ---------------- 轮询 ----------------
    @staticmethod
    def _is_down(item: _Binding) -> bool:
        if not all(win32.key_pressed(vk) for vk in item.mods):
            return False
        return win32.key_pressed(item.main)

    def _run(self) -> None:
        while self._running:
            now = time.monotonic()
            for item in self._items:
                down = self._is_down(item)
                if down and not item.was_down and (now - item.last_fire) >= RETRIGGER_S:
                    item.last_fire = now
                    self._fire(item.action)
                item.was_down = down
            time.sleep(POLL_S)

    def _fire(self, action: str) -> None:
        try:
            self.handler(action)
        except Exception:  # pragma: no cover
            log.exception("热键处理异常: %s", action)
