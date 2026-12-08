"""置顶状态面板（HUD）。

设计取舍：不做全屏透明覆盖层。
  - Tk 的全屏透明层要靠 WS_EX_LAYERED + 色彩键，一动样式就会变成看不见或黑块，
    实测非常脆；而且全屏覆盖会吃掉游戏点击（除非穿透属性正好生效）。
  - 所以 HUD 就是一个左上角的小面板：不透明、固定大小、置顶、不抢焦点。
识别框这类"要画在游戏画面上"的东西，直接用带标注的 PNG（reports/*.png）看。
"""

from __future__ import annotations

import logging
import time
import tkinter as tk

from . import win32

log = logging.getLogger(__name__)

BG = "#0f1317"
FG = "#d7e3ee"
FG_DIM = "#8a97a3"
ACCENT = "#ffb020"
WARN = "#ff6b6b"
OK = "#39d353"

WIDTH = 760
PAD = 10
TITLE_H = 22
LINE_H = 21
MAX_LINES = 9

# HUD 位置：右上角，但压在分享/收起按钮下面。
# 不能放左上角——那里是「基地建设」标题，而且桌面复制抓帧时会把 HUD 一起拍进去，
# 标题被盖住就判不出页面（实测 unknown）。
HUD_Y = 132
HUD_GAP_RIGHT = 16


class Hud:
    """右上角状态面板。F10 显示/隐藏。"""

    def __init__(self) -> None:
        self.root: tk.Tk | None = None
        self.canvas: tk.Canvas | None = None
        self.visible = True
        self._status: list[str] = []
        self._last_draw = 0.0
        self._last_text = ""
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
        root.configure(bg=BG)
        height = PAD * 2 + TITLE_H + LINE_H * 4
        canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0, width=WIDTH, height=height)
        canvas.pack()
        self.root = root
        self.canvas = canvas
        self._place(height)
        root.update_idletasks()
        self._make_overlay(height)
        self._ready = True
        log.info("HUD 已启动")
        return True

    def _place(self, height: int) -> None:
        """右上角贴边：横坐标按屏幕宽度算，纵坐标让开顶部按钮。"""
        if self.root is None:
            return
        try:
            screen_w = self.root.winfo_screenwidth()
        except Exception:  # pragma: no cover
            screen_w = 1920
        x = max(16, screen_w - WIDTH - HUD_GAP_RIGHT)
        self.root.geometry(f"{WIDTH}x{height}+{x}+{HUD_Y}")

    def _make_overlay(self, height: int) -> None:
        """置顶 + 不抢焦点。只 OR，不清 LAYERED（那是 Tk 自己的透明实现）。"""
        if self.root is None:
            return
        try:
            child = int(self.root.winfo_id())
            hwnd = int(win32._user32.GetParent(child)) or child
            ex = win32.get_window_long(hwnd, win32.GWL_EXSTYLE)
            ex |= win32.WS_EX_NOACTIVATE | win32.WS_EX_TOOLWINDOW | win32.WS_EX_TOPMOST
            win32.set_window_long(hwnd, win32.GWL_EXSTYLE, ex)
        except Exception as exc:  # pragma: no cover
            log.debug("HUD 样式设置失败: %s", exc)

    # ---------------- 更新 ----------------
    def set_status(self, lines: list[str]) -> None:
        self._status = list(lines)

    def toggle(self) -> bool:
        self.visible = not self.visible
        if self.root is not None:
            try:
                if self.visible:
                    self.root.deiconify()
                    self.root.attributes("-topmost", True)
                else:
                    self.root.withdraw()
            except Exception:  # pragma: no cover
                pass
        self._last_text = ""
        self.pump(force=True)
        return self.visible

    def pump(self, force: bool = False) -> None:
        if not self._ready or self.root is None or self.canvas is None:
            return
        text = "\n".join(self._status)
        now = time.monotonic()
        if not force and text == self._last_text and now - self._last_draw < 0.5:
            return
        self._last_text = text
        self._last_draw = now
        if self.visible:
            self._draw_status()
        try:
            self.root.update_idletasks()
            self.root.update()
        except Exception:  # pragma: no cover
            pass

    # ---------------- 绘制 ----------------
    def _draw_status(self) -> None:
        assert self.canvas is not None and self.root is not None
        canvas = self.canvas
        canvas.delete("all")

        lines = self._status[:MAX_LINES] or ["ilafk 待机（F10 隐藏）"]
        height = PAD * 2 + TITLE_H + LINE_H * len(lines)
        canvas.configure(height=height)
        self._place(height)

        canvas.create_rectangle(0, 0, WIDTH - 1, height - 1, fill=BG, outline="#2a343d")
        canvas.create_rectangle(0, 0, 4, height - 1, fill=ACCENT, outline=ACCENT)
        canvas.create_text(
            PAD + 4, PAD, anchor="nw", fill=ACCENT,
            font=("Microsoft YaHei", 10, "bold"), text="星际猎人 AFK",
        )
        for i, line in enumerate(lines):
            canvas.create_text(
                PAD + 4,
                PAD + TITLE_H + i * LINE_H,
                anchor="nw",
                fill=self._color_of(line),
                font=("Microsoft YaHei", 9),
                text=line,
            )

    @staticmethod
    def _color_of(line: str) -> str:
        if line.startswith("F6 "):  # 底部热键提示
            return FG_DIM
        if "已停止" in line or "紧急" in line:
            return WARN
        if "暂停" in line or "不认识" in line or "找不到" in line:
            return ACCENT
        if "dry-run" in line:
            return FG_DIM
        if "已启动" in line or "可点" in line:
            return OK
        return FG

    def close(self) -> None:
        self._ready = False
        if self.root is not None:
            try:
                self.root.destroy()
            except Exception:
                pass
            self.root = None
            self.canvas = None
