"""输入自检：验证 SendInput 能真正落到游戏窗口。

用法：
    uv run ilafk clicktest            # 只移动鼠标，不点击
    uv run ilafk clicktest --click 2400 40   # 移动到 (2400,40) 并点一下
"""

from __future__ import annotations

import sys
import time

from ..core import win32
from ..core.config import Config
from ..core.humanize import Humanizer, profile_from_config
from ..core.input import InputController
from ..core.logging import setup_logging
from ..core.paths import LOG_DIR, REPORT_DIR
from ..core.window import WindowLocator


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    cfg = Config()
    setup_logging(LOG_DIR, "INFO")
    window_cfg = cfg.app.get("window", {})
    locator = WindowLocator(window_cfg.get("process", "infinite_lagrange_cn.exe"), window_cfg.get("title", ""))
    window = locator.find(force=True)
    if window is None:
        print("找不到游戏窗口")
        return 1
    width, height = window.size
    print(f"窗口 {width}x{height}，准备切前台…")
    if not window.activate():
        print("切前台失败（可能被系统限制），动作可能不生效")
    time.sleep(0.4)

    humanizer = Humanizer(profile_from_config(cfg.human))
    controller = InputController(humanizer=humanizer)
    controller.bind(window)

    targets = [(width // 2, height // 2), (width // 4, height // 3), (width // 2, height // 2)]
    click_at = None
    if "--click" in argv:
        idx = argv.index("--click")
        try:
            click_at = (int(argv[idx + 1]), int(argv[idx + 2]))
        except (IndexError, ValueError):
            print("--click 需要两个整数坐标")
            return 1

    for tx, ty in targets:
        t0 = time.perf_counter()
        controller.move_to(tx, ty)
        elapsed = (time.perf_counter() - t0) * 1000
        cx, cy = win32.cursor_pos()
        err = ((cx - tx) ** 2 + (cy - ty) ** 2) ** 0.5
        print(f"  移动到 ({tx},{ty}) 实际 ({cx},{cy}) 误差 {err:.1f}px 用时 {elapsed:.0f}ms")
        time.sleep(0.3)

    if click_at:
        from ..core.capture import Capturer
        from ..core.vision import frame_diff, save_png

        capturer = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
        before = capturer.grab(window)
        print(f"点击 {click_at} …（{before.backend if before else '无'} 抓帧）")
        controller.click(*click_at)
        time.sleep(1.0)
        after = capturer.grab(window)
        if before is not None and after is not None:
            diff = frame_diff(before.image, after.image)
            print(f"点击前后画面差异 {diff:.5f}（>{0.002:.3f} 说明点击真的生效了）")
            save_png(REPORT_DIR / "click_before.png", before.image)
            save_png(REPORT_DIR / "click_after.png", after.image)
        else:
            print(f"抓帧失败: {capturer.last_error}")
        capturer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
