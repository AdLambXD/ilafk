"""游戏画面上直接框选：半透明变暗层 + 放大镜。

为什么不用全透明：Tk 的全透明走的是 `-transparentcolor` + 分层窗口，
在这台机器上实测会变成看不见或黑块。这里改成**半透明变暗**（alpha≈0.42），
不依赖颜色键，边框一定看得见；游戏仍然清楚可辨。

用法（校准中心内部调用）：

    rect = pick_rect(root, frame_image, (left, top, width, height))

返回客户区像素坐标 (x0, y0, x1, y1)；右键 / Esc 取消返回 None。

Esc 只发给我们这个覆盖层，不会传到游戏里。
"""

from __future__ import annotations

import logging
import tkinter as tk

import numpy as np
import PIL.Image
import PIL.ImageTk

log = logging.getLogger(__name__)

DIM_ALPHA = 0.42
RECT_COLOR = "#39ff88"
CROSS_COLOR = "#39ff88"
TEXT_BG = "#101418"
TEXT_FG = "#d7e3ee"
SIZE = 1500  # 放大镜边长（像素）

MAG_CROP = 26      # 放大镜在原图取多大半径
MAG_ZOOM = 8       # 放大倍数
MAG_MARGIN = 16


class _Picker:
    def __init__(
        self,
        root: tk.Tk,
        frame_image: np.ndarray,
        rect: tuple[int, int, int, int],
    ) -> None:
        self.frame = frame_image
        self.frame_h, self.frame_w = frame_image.shape[:2]
        self.left, self.top, self.width, self.height = rect
        self.result: tuple[int, int, int, int] | None = None
        self.start: tuple[float, float] | None = None
        self.last: tuple[float, float] | None = None
        self._pending: tuple[int, int, int, int] | None = None
        self._rect_id: int | None = None
        self._photo: PIL.ImageTk.PhotoImage | None = None

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-alpha", DIM_ALPHA)
        except Exception:  # pragma: no cover - 少数环境不支持
            pass
        self.win.configure(bg="#000000")
        self.win.geometry(f"{self.width}x{self.height}+{self.left}+{self.top}")
        self.canvas = tk.Canvas(
            self.win, bg="#000000", highlightthickness=0, bd=0, cursor="crosshair"
        )
        self.canvas.pack(fill="both", expand=True)

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_move)
        self.canvas.bind("<ButtonPress-3>", lambda _event: self._cancel())
        self.win.bind("<Escape>", lambda _event: self._cancel())
        self.win.bind("<Return>", lambda _event: self._finish())

        self.canvas.create_text(
            14,
            12,
            anchor="nw",
            text="拖拽框选元素　·　右键/Esc 取消　·　Enter 确认",
            fill=TEXT_FG,
            font=("Microsoft YaHei", 11, "bold"),
        )
        self.size_text = self.canvas.create_text(
            14,
            40,
            anchor="nw",
            text="",
            fill="#ffd479",
            font=("Consolas", 10),
        )

        self.win.update_idletasks()
        self.win.focus_force()
        try:
            self.win.grab_set()
        except Exception:  # pragma: no cover
            pass

    # ---------------- 坐标 ----------------
    def _to_frame(self, x: float, y: float) -> tuple[int, int]:
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        fx = int(x * self.frame_w / cw)
        fy = int(y * self.frame_h / ch)
        return (
            max(0, min(self.frame_w - 1, fx)),
            max(0, min(self.frame_h - 1, fy)),
        )

    def _to_canvas(self, fx: int, fy: int) -> tuple[float, float]:
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        return fx * cw / self.frame_w, fy * ch / self.frame_h

    # ---------------- 放大镜 ----------------
    def _draw_magnifier(self, fx: int, fy: int) -> None:
        x0 = max(0, fx - MAG_CROP)
        x1 = min(self.frame_w, fx + MAG_CROP)
        y0 = max(0, fy - MAG_CROP)
        y1 = min(self.frame_h, fy + MAG_CROP)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return
        crop = self.frame[y0:y1, x0:x1]
        big = np.repeat(np.repeat(crop, MAG_ZOOM, axis=0), MAG_ZOOM, axis=1)
        image = PIL.Image.fromarray(big[:, :, ::-1])
        self._photo = PIL.ImageTk.PhotoImage(image)
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        size = min(big.shape[1], big.shape[0])
        mx = cw - size - MAG_MARGIN
        my = ch - size - MAG_MARGIN
        self.canvas.delete("mag")
        self.canvas.create_rectangle(
            mx - 2, my - 2, mx + size + 2, my + size + 2,
            outline=RECT_COLOR, width=2, tags="mag",
        )
        self.canvas.create_image(mx, my, anchor="nw", image=self._photo, tags="mag")
        mid = size // 2
        self.canvas.create_line(mx + mid - 10, my + mid, mx + mid + 10, my + mid,
                                fill="#ff5555", width=1, tags="mag")
        self.canvas.create_line(mx + mid, my + mid - 10, mx + mid, my + mid + 10,
                                fill="#ff5555", width=1, tags="mag")

    # ---------------- 事件 ----------------
    def _on_move(self, event) -> None:
        fx, fy = self._to_frame(event.x, event.y)
        self._draw_magnifier(fx, fy)
        self.canvas.delete("cross")
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        self.canvas.create_line(0, event.y, cw, event.y, fill=CROSS_COLOR,
                                dash=(3, 6), tags="cross")
        self.canvas.create_line(event.x, 0, event.x, ch, fill=CROSS_COLOR,
                                dash=(3, 6), tags="cross")

    def _on_press(self, event) -> None:
        self.start = (event.x, event.y)
        self.last = (event.x, event.y)
        self._pending = None
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        self._rect_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline=RECT_COLOR, width=2
        )

    def _on_drag(self, event) -> None:
        if self.start is None or self._rect_id is None:
            return
        self.last = (event.x, event.y)
        self.canvas.coords(self._rect_id, self.start[0], self.start[1], event.x, event.y)
        fx0, fy0 = self._to_frame(*self.start)
        fx1, fy1 = self._to_frame(event.x, event.y)
        w = abs(fx1 - fx0)
        h = abs(fy1 - fy0)
        self.canvas.itemconfigure(
            self.size_text,
            text=f"({min(fx0, fx1)},{min(fy0, fy1)})  {w}×{h} px",
        )
        self._draw_magnifier(fx1, fy1)

    def _on_release(self, event) -> None:
        if self.start is None:
            return
        self.last = (event.x, event.y)
        fx0, fy0 = self._to_frame(*self.start)
        fx1, fy1 = self._to_frame(event.x, event.y)
        x0, x1 = sorted((fx0, fx1))
        y0, y1 = sorted((fy0, fy1))
        self.start = (self.start[0], self.start[1])
        self._pending = (x0, y0, x1, y1)
        if x1 - x0 < 3 or y1 - y0 < 3:
            # 只是点了一下，不算框选
            return
        self._finish()

    def _finish(self) -> None:
        pending = getattr(self, "_pending", None)
        if pending is not None and pending[2] - pending[0] >= 3 and pending[3] - pending[1] >= 3:
            self.result = pending
        else:
            self.result = None
        self._close()

    def _cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.grab_release()
        except Exception:  # pragma: no cover
            pass
        self.win.destroy()

    def wait(self) -> tuple[int, int, int, int] | None:
        self.win.wait_window()
        return self.result


def pick_rect(
    root: tk.Tk,
    frame_image: np.ndarray,
    rect: tuple[int, int, int, int],
) -> tuple[int, int, int, int] | None:
    """在游戏画面上拖一个矩形，返回客户区像素坐标；取消返回 None。"""
    picker = _Picker(root, frame_image, rect)
    return picker.wait()
