"""图形化标定：框选区域、裁剪模板。

用法：
    uv run ilafk calibrate
操作：
    1. 在游戏里切到目标界面
    2. 点「重新截图」
    3. 在图上按住左键拖出矩形
    4. 填区域名（如 btn_onekey），点「保存区域」
       勾选「同时裁剪为模板」会额外生成 assets/templates/btn_onekey.png
"""

from __future__ import annotations

import sys
import time
import tkinter as tk
from tkinter import messagebox

import numpy as np
import PIL.Image
import PIL.ImageTk

from ..core.capture import Capturer
from ..core.config import Config
from ..core.paths import TEMPLATES, ensure_dirs
from ..core.window import WindowLocator

MAX_W, MAX_H = 1400, 860


class Calibrator:
    def __init__(self, root: tk.Tk, cfg: Config) -> None:
        self.root = root
        self.cfg = cfg
        window_cfg = cfg.app.get("window", {})
        self.locator = WindowLocator(window_cfg.get("process", "infinite_lagrange_cn.exe"), window_cfg.get("title", ""))
        self.capturer = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
        self.frame = None
        self.scale = 1.0
        self.origin_xy = (0, 0)
        self.start = None
        self.rect_id = None
        self.selection: tuple[int, int, int, int] | None = None

        self._build_ui()
        self.refresh()

    # ---------------- UI ----------------
    def _build_ui(self) -> None:
        self.root.title("ilafk 标定工具")
        bar = tk.Frame(self.root, padx=8, pady=6)
        bar.pack(fill="x")
        tk.Button(bar, text="重新截图", command=self.refresh).pack(side="left")
        tk.Label(bar, text="区域名").pack(side="left", padx=(12, 4))
        self.name_var = tk.StringVar(value="btn_onekey")
        tk.Entry(bar, textvariable=self.name_var, width=20).pack(side="left")
        self.as_template = tk.BooleanVar(value=True)
        tk.Checkbutton(bar, text="同时裁剪为模板", variable=self.as_template).pack(side="left", padx=8)
        tk.Button(bar, text="保存区域", command=self.save).pack(side="left")
        tk.Button(bar, text="仅裁剪模板", command=self.save_template_only).pack(side="left", padx=6)
        self.info = tk.Label(self.root, text="等待截图…", anchor="w", padx=8)
        self.info.pack(fill="x")

        self.canvas = tk.Canvas(self.root, bg="#111", width=MAX_W, height=MAX_H, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        self.photo = None

    # ---------------- 截图 ----------------
    def refresh(self) -> None:
        window = self.locator.find(force=True)
        if window is None:
            self.info.config(text="找不到游戏窗口")
            return
        frame = self.capturer.grab(window)
        if frame is None:
            self.info.config(text=f"抓帧失败: {self.capturer.last_error}")
            return
        self.frame = frame
        image = PIL.Image.fromarray(frame.image[:, :, ::-1])
        w, h = image.size
        self.scale = min(MAX_W / w, MAX_H / h, 1.0)
        self.origin_xy = ((MAX_W - int(w * self.scale)) // 2, (MAX_H - int(h * self.scale)) // 2)
        image = image.resize((int(w * self.scale), int(h * self.scale)), PIL.Image.LANCZOS)
        self.photo = PIL.ImageTk.PhotoImage(image)
        self.canvas.delete("all")
        self.canvas.create_image(*self.origin_xy, anchor="nw", image=self.photo)
        self.selection = None
        self.info.config(
            text=f"截图 {w}x{h} 后端={frame.backend} 缩放={self.scale:.3f}｜拖动框选后填名字保存"
        )

    # ---------------- 选框 ----------------
    def _to_image_xy(self, cx: int, cy: int) -> tuple[int, int]:
        x = int((cx - self.origin_xy[0]) / self.scale)
        y = int((cy - self.origin_xy[1]) / self.scale)
        if self.frame is not None:
            x = max(0, min(self.frame.width - 1, x))
            y = max(0, min(self.frame.height - 1, y))
        return x, y

    def _on_press(self, event) -> None:
        self.start = self._to_image_xy(event.x, event.y)
        if self.rect_id is not None:
            self.canvas.delete(self.rect_id)
        sx = self.start[0] * self.scale + self.origin_xy[0]
        sy = self.start[1] * self.scale + self.origin_xy[1]
        self.rect_id = self.canvas.create_rectangle(sx, sy, sx, sy, outline="#39d353", width=2)

    def _on_drag(self, event) -> None:
        if self.start is None or self.rect_id is None:
            return
        cur = self._to_image_xy(event.x, event.y)
        sx = self.start[0] * self.scale + self.origin_xy[0]
        sy = self.start[1] * self.scale + self.origin_xy[1]
        ex = cur[0] * self.scale + self.origin_xy[0]
        ey = cur[1] * self.scale + self.origin_xy[1]
        self.canvas.coords(self.rect_id, sx, sy, ex, ey)
        self._update_selection(cur)

    def _on_release(self, event) -> None:
        if self.start is None:
            return
        self._update_selection(self._to_image_xy(event.x, event.y))
        self.start = None

    def _update_selection(self, cur: tuple[int, int]) -> None:
        if self.start is None or self.frame is None:
            return
        x1, x2 = sorted((self.start[0], cur[0]))
        y1, y2 = sorted((self.start[1], cur[1]))
        if x2 - x1 < 3 or y2 - y1 < 3:
            return
        self.selection = (x1, y1, x2, y2)
        w, h = self.frame.width, self.frame.height
        norm = (x1 / w, y1 / h, x2 / w, y2 / h)
        self.info.config(
            text=f"选区 px=({x1},{y1})-({x2},{y2}) 归一化=({norm[0]:.4f},{norm[1]:.4f},{norm[2]:.4f},{norm[3]:.4f})"
        )

    # ---------------- 保存 ----------------
    def save(self) -> None:
        if self.selection is None or self.frame is None:
            messagebox.showwarning("提示", "先在图上拖出一个矩形")
            return
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning("提示", "区域名不能为空")
            return
        x1, y1, x2, y2 = self.selection
        w, h = self.frame.width, self.frame.height
        norm = [x1 / w, y1 / h, x2 / w, y2 / h]
        template = None
        if self.as_template.get():
            template = f"{name}.png"
            self._crop(x1, y1, x2, y2, template)
        self.cfg.save_region(name, norm, template)
        messagebox.showinfo("已保存", f"区域 {name} 已写入 assets/regions.toml" + ("\n模板已裁剪" if template else ""))

    def save_template_only(self) -> None:
        if self.selection is None:
            messagebox.showwarning("提示", "先框选")
            return
        name = self.name_var.get().strip() or "template"
        x1, y1, x2, y2 = self.selection
        self._crop(x1, y1, x2, y2, f"{name}.png")
        messagebox.showinfo("已保存", f"模板 assets/templates/{name}.png")

    def _crop(self, x1: int, y1: int, x2: int, y2: int, filename: str) -> None:
        assert self.frame is not None
        TEMPLATES.mkdir(parents=True, exist_ok=True)
        crop = self.frame.image[y1:y2, x1:x2]
        PIL.Image.fromarray(crop[:, :, ::-1]).save(TEMPLATES / filename)

    def close(self) -> None:
        self.capturer.close()
        self.root.destroy()


def main() -> int:
    ensure_dirs()
    cfg = Config()
    root = tk.Tk()
    app = Calibrator(root, cfg)
    root.protocol("WM_DELETE_WINDOW", app.close)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
