"""抓一帧调试图，打印窗口信息。"""

from __future__ import annotations

import logging
import sys
import time

from ..core.capture import Capturer
from ..core.config import Config
from ..core.logging import setup_logging
from ..core.paths import LOG_DIR, REPORT_DIR, ensure_dirs
from ..core.vision import save_png
from ..core.window import WindowLocator

log = logging.getLogger("ilafk.probe")


def main() -> int:
    ensure_dirs()
    cfg = Config()
    setup_logging(LOG_DIR, cfg.app.get("log", {}).get("level", "INFO"))
    window_cfg = cfg.app.get("window", {})
    locator = WindowLocator(window_cfg.get("process", "infinite_lagrange_cn.exe"), window_cfg.get("title", ""))
    window = locator.find(force=True)
    if window is None:
        print("找不到游戏窗口")
        return 1
    width, height = window.size
    print(f"窗口: {window.title} hwnd={window.hwnd}")
    print(f"客户区: {width}x{height} dpi={window.dpi} 前台={window.is_foreground}")
    print(f"屏幕原点: {window.origin}")

    capturer = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
    started = time.perf_counter()
    frame = capturer.grab(window)
    elapsed = (time.perf_counter() - started) * 1000
    if frame is None:
        print(f"抓帧失败: {capturer.last_error}")
        return 1
    print(f"抓帧成功: {frame.width}x{frame.height} 后端={frame.backend} 耗时={elapsed:.1f}ms")
    path = REPORT_DIR / time.strftime("probe_%Y%m%d_%H%M%S.png")
    save_png(path, frame.image)
    print(f"已保存: {path}")

    if "--ocr" in sys.argv:
        from ..core.ocr import OcrEngine

        engine = OcrEngine.instance(2)
        t0 = time.perf_counter()
        items = engine.read(frame.image)
        print(f"OCR: {len(items)} 条，耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")
        for item in items[:40]:
            print(f"  ({item.cx:4d},{item.cy:4d}) {item.score:.2f} {item.text}")

    capturer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
