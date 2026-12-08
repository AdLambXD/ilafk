"""游戏窗口定位与坐标换算。"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

from . import win32

log = logging.getLogger(__name__)


@dataclass
class GameWindow:
    hwnd: int
    title: str
    process: str

    # ---------------- 几何 ----------------
    @property
    def client_rect(self) -> win32.RECT:
        return win32.client_rect(self.hwnd)

    @property
    def size(self) -> tuple[int, int]:
        r = self.client_rect
        return r.width, r.height

    @property
    def origin(self) -> tuple[int, int]:
        """客户区左上角在屏幕上的物理坐标。"""
        return win32.client_to_screen(self.hwnd, 0, 0)

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        return win32.client_to_screen(self.hwnd, int(x), int(y))

    def to_client(self, sx: int, sy: int) -> tuple[int, int]:
        ox, oy = self.origin
        return int(sx) - ox, int(sy) - oy

    # ---------------- 状态 ----------------
    @property
    def is_foreground(self) -> bool:
        return win32.foreground_window() == self.hwnd

    @property
    def is_minimized(self) -> bool:
        return win32.is_iconic(self.hwnd)

    @property
    def is_visible(self) -> bool:
        return win32.is_window_visible(self.hwnd)

    @property
    def dpi(self) -> int:
        return win32.dpi_for_window(self.hwnd)

    def activate(self) -> bool:
        if self.is_foreground:
            return True
        return win32.set_foreground(self.hwnd)

    def __str__(self) -> str:  # pragma: no cover
        w, h = self.size
        return f"<GameWindow hwnd={self.hwnd} {w}x{h} '{self.title}'>"


class WindowLocator:
    """按进程名查找窗口，缓存并在失效时自动重找。"""

    def __init__(self, process: str, title: str = "", refresh_s: float = 3.0) -> None:
        self.process = process.lower()
        self.title = title
        self.refresh_s = refresh_s
        self._window: GameWindow | None = None
        self._last_scan = 0.0

    def find(self, force: bool = False) -> GameWindow | None:
        now = time.monotonic()
        if (
            not force
            and self._window is not None
            and win32.is_window_visible(self._window.hwnd)
            and not self._stale(now)
        ):
            return self._window
        if not force and now - self._last_scan < self.refresh_s:
            return self._window
        self._last_scan = now
        window = self._scan()
        if window is None and self._window is not None:
            log.debug("窗口丢失，清空缓存")
        self._window = window
        return window

    def _stale(self, now: float) -> bool:
        return now - self._last_scan > self.refresh_s and False

    def _scan(self) -> GameWindow | None:
        target_name = os.path.basename(self.process)
        candidates: list[GameWindow] = []
        for hwnd in win32.enum_windows():
            if not win32.is_window_visible(hwnd):
                continue
            pid = win32.window_pid(hwnd)
            if not pid:
                continue
            path = win32.process_image_path(pid)
            if not path:
                continue
            if os.path.basename(path).lower() != target_name:
                continue
            title = win32.window_title(hwnd)
            r = win32.client_rect(hwnd)
            if r.width < 200 or r.height < 200:
                continue
            candidates.append(GameWindow(hwnd=hwnd, title=title, process=path))
        if not candidates:
            return None
        # 多个候选时优先标题匹配、其次面积最大
        if self.title:
            for c in candidates:
                if self.title in c.title:
                    return c
        return max(candidates, key=lambda c: c.size[0] * c.size[1])


def client_point(window: GameWindow, nx: float, ny: float) -> tuple[int, int]:
    """归一化坐标 (0~1) 转客户区物理像素。"""
    w, h = window.size
    return int(round(nx * (w - 1))), int(round(ny * (h - 1)))
