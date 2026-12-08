"""屏幕采集：PrintWindow（后台可用）/ mss（前台）/ dxcam（可选）。"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from . import win32
from .window import GameWindow

log = logging.getLogger(__name__)


@dataclass
class Frame:
    image: np.ndarray  # HxWx3, BGR
    ts: float
    rect: tuple[int, int, int, int]  # 屏幕物理坐标 left, top, w, h
    backend: str

    @property
    def width(self) -> int:
        return self.image.shape[1]

    @property
    def height(self) -> int:
        return self.image.shape[0]

    def blank(self, threshold: float = 2.0) -> bool:
        """判断是不是黑屏/无效帧。"""
        return float(self.image.std()) < threshold or float(self.image.mean()) < 1.0


class CaptureBackend(Protocol):
    name: str

    def grab(self, window: GameWindow) -> Frame | None: ...
    def close(self) -> None: ...


class PrintWindowBackend:
    """GDI PrintWindow：游戏在后台/被遮挡也能抓到，实测 2560x1600 约 29ms。"""

    name = "printwindow"

    def __init__(self) -> None:
        self._surface: win32.GdiSurface | None = None
        self._size: tuple[int, int] = (0, 0)
        self._fail = 0

    def _ensure(self, w: int, h: int) -> win32.GdiSurface:
        if self._surface is None or self._size != (w, h):
            self.close()
            self._surface = win32.GdiSurface(w, h)
            self._size = (w, h)
        return self._surface

    def grab(self, window: GameWindow) -> Frame | None:
        w, h = window.size
        if w <= 0 or h <= 0:
            return None
        surface = self._ensure(w, h)
        if not surface.print_window(window.hwnd):
            self._fail += 1
            return None
        buf = surface.read_buffer()
        arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
        image = arr[:, :, :3].copy()
        ox, oy = window.origin
        frame = Frame(image=image, ts=time.time(), rect=(ox, oy, w, h), backend=self.name)
        if frame.blank():
            self._fail += 1
            return None
        self._fail = 0
        return frame

    def close(self) -> None:
        if self._surface is not None:
            self._surface.close()
            self._surface = None
            self._size = (0, 0)


class MssBackend:
    """桌面复制（mss）：只有窗口在前台且未被遮挡时才是游戏画面。"""

    name = "mss"

    def __init__(self) -> None:
        self._local = threading.local()

    def _sct(self):
        import mss

        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._local.sct = sct
        return sct

    def grab(self, window: GameWindow) -> Frame | None:
        if not window.is_visible or window.is_minimized or not window.is_foreground:
            return None
        w, h = window.size
        ox, oy = window.origin
        try:
            shot = self._sct().grab({"left": ox, "top": oy, "width": w, "height": h})
        except Exception as exc:  # pragma: no cover
            log.debug("mss 抓帧失败: %s", exc)
            return None
        arr = np.asarray(shot, dtype=np.uint8)
        image = arr[:, :, :3].copy()
        frame = Frame(image=image, ts=time.time(), rect=(ox, oy, w, h), backend=self.name)
        if frame.blank():
            return None
        return frame

    def close(self) -> None:  # pragma: no cover
        sct = getattr(self._local, "sct", None)
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass
            self._local.sct = None


class DxgiBackend:
    """DXGI 桌面复制（可选，需要 dxcam）。"""

    name = "dxgi"

    def __init__(self) -> None:
        import dxcam  # noqa: F401

        self._camera = None
        self._size: tuple[int, int] = (0, 0)

    def _ensure(self, w: int, h: int):
        if self._camera is None or self._size != (w, h):
            import dxcam

            self.close()
            self._camera = dxcam.create(output_idx=0)
            self._size = (w, h)
        return self._camera

    def grab(self, window: GameWindow) -> Frame | None:
        if not window.is_foreground:
            return None
        w, h = window.size
        ox, oy = window.origin
        camera = self._ensure(w, h)
        try:
            img = camera.grab(region=(ox, oy, ox + w, oy + h))
        except Exception as exc:  # pragma: no cover
            log.debug("dxcam 抓帧失败: %s", exc)
            return None
        if img is None:
            return None
        image = np.ascontiguousarray(img[:, :, :3])
        return Frame(image=image, ts=time.time(), rect=(ox, oy, w, h), backend=self.name)

    def close(self) -> None:  # pragma: no cover
        if self._camera is not None:
            try:
                self._camera.release()
            except Exception:
                pass
            self._camera = None


_BACKENDS = {
    "printwindow": PrintWindowBackend,
    "mss": MssBackend,
    "dxgi": DxgiBackend,
}


class Capturer:
    """多后端自动降级。

    前台上报时优先最快的桌面复制，后台优先 PrintWindow（不抢焦点也能抓）。
    """

    FOREGROUND_ORDER = ("dxgi", "mss", "printwindow")
    BACKGROUND_ORDER = ("printwindow", "dxgi", "mss")

    def __init__(self, names: list[str] | None = None) -> None:
        self.backends: dict[str, CaptureBackend] = {}
        wanted = list(names or ["printwindow", "mss"])
        for name in ("dxgi", "printwindow", "mss"):
            if name not in wanted:
                continue
            cls = _BACKENDS.get(name)
            if cls is None:
                log.warning("未知抓帧后端: %s", name)
                continue
            try:
                self.backends[name] = cls()
            except Exception as exc:  # pragma: no cover
                log.info("抓帧后端 %s 不可用: %s", name, exc)
        self.last_error: str | None = None
        self.last_backend: str | None = None

    def _order(self, window: GameWindow) -> list[str]:
        preferred = self.FOREGROUND_ORDER if window.is_foreground else self.BACKGROUND_ORDER
        names = [n for n in preferred if n in self.backends]
        if self.last_backend in names:
            names.remove(self.last_backend)
            names.insert(0, self.last_backend)
        return names

    def grab(self, window: GameWindow | None) -> Frame | None:
        if window is None:
            self.last_error = "窗口不存在"
            return None
        for name in self._order(window):
            backend = self.backends[name]
            try:
                frame = backend.grab(window)
            except Exception as exc:  # pragma: no cover
                self.last_error = f"{name}: {exc}"
                log.debug("后端 %s 异常: %s", name, exc)
                continue
            if frame is not None:
                self.last_backend = name
                self.last_error = None
                return frame
            self.last_error = f"{name}: 返回空帧"
        return None

    def close(self) -> None:
        for backend in self.backends.values():
            try:
                backend.close()
            except Exception:
                pass
        self.backends.clear()


def crop(frame: Frame, box: tuple[int, int, int, int]) -> np.ndarray:
    """按客户区像素裁剪 (x1, y1, x2, y2)。"""
    x1, y1, x2, y2 = box
    h, w = frame.image.shape[:2]
    x1 = max(0, min(w, int(x1)))
    x2 = max(x1, min(w, int(x2)))
    y1 = max(0, min(h, int(y1)))
    y2 = max(y1, min(h, int(y2)))
    return frame.image[y1:y2, x1:x2]
