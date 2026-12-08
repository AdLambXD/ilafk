"""置顶穿透 HUD：显示模块状态、倒计时、识别框。"""

from __future__ import annotations

import logging
import time
import tkinter as tk

from . import win32

log = logging.getLogger(__name__)

TRANSPARENT = "#010203"


class Hud:
    def __init__(self) -> None:
        self.root: tk.Tk | None = None
        self.canvas: tk.Canvas | None = None
        self.visible = True
        self._status: list[str] = []
        self._boxes: list[tuple[int, int, int, int, str]] = []
        self._last_draw = 0.0
        self._ready = False

    # ---------------- 生命周期 ----------------
    def start(self) -> bool:
        try:
            root = tk.Tk()
        except Exception as exc:  # pragma: no cover
            log.warning("HUD 初始化失败: %s", exc)
            return False
        root.title("ilafk-hud")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-transparentcolor", TRANSPARENT)
        except Exception:
            pass
        vx, vy, vw, vh = win32.virtual_screen()
        root.geometry(f"{vw}x{vh}+{vx}+{vy}")
        root.configure(bg=TRANSPARENT)
        canvas = tk.Canvas(root, bg=TRANSPARENT, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        self.root = root
        self.canvas = canvas
        self._apply_click_through()
        self._ready = True
        log.info("HUD 已启动")
        return True

    def _apply_click_through(self) -> None:
        if self.root is None:
            return
        try:
            hwnd = int(self.root.winfo_id())
            ex = win32.get_window_long(hwnd, win32.GWL_EXSTYLE)
            ex |= win32.WS_EX_LAYERED | win32.WS_EX_TRANSPARENT | win32.WS_EX_NOACTIVATE
            ex |= win32.WS_EX_TOOLWINDOW | win32.WS_EX_TOPMOST
            win32.set_window_long(hwnd, win32.GWL_EXSTYLE, ex)
        except Exception as exc:  # pragma: no cover
            log.debug("HUD 穿透样式设置失败: %s", exc)

    # ---------------- 更新 ----------------
    def set_status(self, lines: list[str]) -> None:
        self._status = lines

    def set_boxes(self, boxes: list[tuple[int, int, int, int, str]]) -> None:
        self._boxes = boxes

    def toggle(self) -> bool:
        self.visible = not self.visible
        self.pump(force=True)
        return self.visible

    def pump(self, force: bool = False) -> None:
        if not self._ready or self.root is None or self.canvas is None:
            return
        now = time.monotonic()
        if not force and now - self._last_draw < 0.25:
            self.root.update_idletasks()
            self.root.update()
            return
        self._last_draw = now
        canvas = self.canvas
        canvas.delete("all")
        if self.visible:
            self._draw_status()
            self._draw_boxes()
        self.root.update_idletasks()
        self.root.update()

    def _draw_status(self) -> None:
        assert self.canvas is not None
        x, y = 24, 24
        pad = 10
        line_h = 20
        width = 460
        height = pad * 2 + line_h * max(1, len(self._status))
        self.canvas.create_rectangle(
            x, y, x + width, y + height, fill="#101418", outline="#2f3a44", width=1
        )
        if not self._status:
            self.canvas.create_text(
                x + pad, y + pad, anchor="nw", fill="#8a97a3", font=("Microsoft YaHei", 10),
                text="ilafk 待机（F10 隐藏）",
            )
            return
        for i, line in enumerate(self._status):
            self.canvas.create_text(
                x + pad,
                y + pad + i * line_h,
                anchor="nw",
                fill="#d7e3ee",
                font=("Consolas", 10),
                text=line,
            )

    def _draw_boxes(self) -> None:
        assert self.canvas is not None
        for x, y, w, h, label in self._boxes:
            self.canvas.create_rectangle(x, y, x + w, y + h, outline="#39d353", width=2)
            if label:
                self.canvas.create_text(
                    x + 4, max(12, y - 2), anchor="sw", fill="#39d353",
                    font=("Consolas", 9), text=label,
                )

    def close(self) -> None:
        self._ready = False
        if self.root is not None:
            try:
                self.root.destroy()
            except Exception:
                pass
            self.root = None
            self.canvas = None
