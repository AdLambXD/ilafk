"""M0 自检：窗口 / DPI / 抓帧时序 / 帧是否实时 / 坐标换算。

用法：uv run ilafk selftest
"""

from __future__ import annotations

import logging
import sys
import time

from ..core.capture import Capturer
from ..core.config import Config
from ..core.logging import setup_logging
from ..core.paths import LOG_DIR, REPORT_DIR, ensure_dirs
from ..core.vision import frame_diff, save_png
from ..core.window import WindowLocator

log = logging.getLogger("ilafk.selftest")


def main() -> int:
    ensure_dirs()
    cfg = Config()
    setup_logging(LOG_DIR, "INFO")
    window_cfg = cfg.app.get("window", {})
    locator = WindowLocator(window_cfg.get("process", "infinite_lagrange_cn.exe"), window_cfg.get("title", ""))
    window = locator.find(force=True)
    if window is None:
        print("[!!] 找不到游戏窗口")
        return 1

    width, height = window.size
    print(f"[OK] 窗口 {window.title!r} hwnd={window.hwnd}")
    print(f"  客户区 {width}x{height} dpi={window.dpi} 前台={window.is_foreground}")
    print(f"  屏幕原点 {window.origin}")

    capturer = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
    frames = []
    times = []
    for i in range(5):
        t0 = time.perf_counter()
        frame = capturer.grab(window)
        dt = (time.perf_counter() - t0) * 1000
        if frame is None:
            print(f"[!!] 第 {i + 1} 次抓帧失败: {capturer.last_error}")
            return 1
        frames.append(frame)
        times.append(dt)
        print(f"  第 {i + 1} 帧 {dt:6.1f}ms 后端={frame.backend} 尺寸={frame.width}x{frame.height}")
        time.sleep(0.4)

    print(f"[OK] 平均 {sum(times) / len(times):.1f}ms（首次含初始化）")
    diffs = [frame_diff(frames[i].image, frames[i + 1].image) for i in range(len(frames) - 1)]
    print(f"[OK] 相邻帧差异: {[round(d, 5) for d in diffs]}")
    if max(diffs) < 1e-6:
        print("  [!] 帧完全一致，PrintWindow 可能给的是静态缓存，需要换 DXGI/WGC 后端")
    else:
        print("  [OK] 画面在变化，抓帧是实时的")

    out = REPORT_DIR / time.strftime("selftest_%Y%m%d_%H%M%S.png")
    save_png(out, frames[-1].image)
    print(f"[OK] 最后一帧已保存 {out}")

    # 坐标换算自检
    cx, cy = width // 2, height // 2
    sx, sy = window.to_screen(cx, cy)
    bx, by = window.to_client(sx, sy)
    ok = abs(bx - cx) <= 1 and abs(by - cy) <= 1
    print(f"{'[OK]' if ok else '[!!]'} 坐标换算 client({cx},{cy}) -> screen({sx},{sy}) -> client({bx},{by})")

    capturer.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
