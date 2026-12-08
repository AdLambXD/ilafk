"""界面地图命令行工具（不开 GUI 也能验）。

    uv run ilafk uimap list
    uv run ilafk uimap verify            # 抓当前游戏画面，给每个页面打分
    uv run ilafk uimap verify --image reports/probe_x.png
"""

from __future__ import annotations

import sys

import cv2
import numpy as np

from ..core import win32
from ..core.capture import Capturer
from ..core.config import Config
from ..core.ocr import OcrEngine
from ..core.paths import REPORT_DIR, UI_MAP_FILE
from ..core.uimap import UiMap
from ..core.vision import save_png
from ..core.window import WindowLocator


def _load_image(path: str) -> np.ndarray | None:
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    return image


def _grab_live() -> np.ndarray | None:
    cfg = Config()
    window_cfg = cfg.app.get("window", {})
    game = WindowLocator(
        window_cfg.get("process", "infinite_lagrange_cn.exe"),
        window_cfg.get("title", ""),
    ).find(force=True)
    if game is None:
        print("找不到游戏窗口")
        return None
    cap = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
    frame = cap.grab(game)
    cap.close()
    if frame is None:
        print("抓帧失败")
        return None
    print(f"抓帧 {frame.width}x{frame.height} 后端={frame.backend}")
    return frame.image


def cmd_list() -> int:
    uimap = UiMap()
    uimap.load(force=True)
    if not uimap.pages:
        print(f"{UI_MAP_FILE} 还没有页面，先跑校准中心：uv run ilafk calibrate")
        return 1
    for page in uimap.pages.values():
        print(f"[{page.name}]  {len(page.elements)} 个元素")
        for element in page.elements:
            extra = ""
            if element.to:
                extra += f" -> {element.to}"
            if element.expect:
                extra += f"  expect={element.expect}"
            if element.template:
                extra += f"  tmpl={element.template}"
            print(f"    {element.name:22s} {element.type:7s} {element.box}{extra}")
    return 0


class _Wrap:
    """read_text 需要 frame.image，这里包一层。"""

    def __init__(self, image: np.ndarray) -> None:
        self.image = image


def cmd_verify(argv: list[str]) -> int:
    image = None
    if "--image" in argv:
        index = argv.index("--image")
        if index + 1 < len(argv):
            image = _load_image(argv[index + 1])
            print(f"用图片: {argv[index + 1]}")
    if image is None:
        win32.enable_dpi_awareness()
        image = _grab_live()
    if image is None:
        return 1

    uimap = UiMap()
    uimap.load(force=True)
    if not uimap.pages:
        print("ui_map 为空，先跑 uv run ilafk calibrate")
        return 1

    ocr = OcrEngine.instance()
    results = uimap.match_pages(image)
    best_page = results[0][0] if results else None
    print("页面匹配：")
    for page, score in results:
        mark = "  <-- 当前" if score >= uimap.threshold else ""
        print(f"  {page.name:18s} {score:.3f}{mark}")

    if best_page is None:
        return 1

    canvas = image.copy()
    failures = 0
    print(f"\n验证「{best_page.name}」（{len(best_page.elements)} 个元素）")
    for element in best_page.elements:
        height, width = image.shape[:2]
        x0, y0, x1, y1 = element.px(width, height)
        good = True
        detail = ""
        if element.type in ("anchor", "image"):
            score = uimap.match_element(image, element)
            good = score >= uimap.threshold
            detail = f"匹配 {score:.3f}"
        elif element.type == "text":
            texts, matched = uimap.read_text(_Wrap(image), element, ocr)
            good = matched
            detail = f"读作 {'/'.join(texts)[:30]!r}"
        elif element.type == "list":
            detail = f"rows={element.rows} cols={element.cols}"
        else:
            good = bool(element.to)
            detail = f"-> {element.to or '（未填）'}"
        if not good and element.optional:
            good = True
            detail += "（可选）"
        if not good:
            failures += 1
        color = (80, 220, 120) if good else (60, 60, 240)
        cv2.rectangle(canvas, (x0, y0), (x1, y1), color, 2)
        cv2.putText(
            canvas, element.name, (x0, max(12, y0 - 4)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA,
        )
        print(f"  {'OK ' if good else 'BAD'} {element.name:20s} {element.type:6s} {detail}")

    path = REPORT_DIR / f"uimap_verify_{best_page.name}.png"
    save_png(path, canvas)
    print(f"\n标注图: {path}")
    print(f"通过 {len(best_page.elements) - failures}/{len(best_page.elements)}")
    return 0 if failures == 0 else 1


class _Wrap:
    """read_text 需要 frame.image，这里包一层。"""

    def __init__(self, image: np.ndarray) -> None:
        self.image = image


def main(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    command = args[0]
    if command == "list":
        return cmd_list()
    if command == "verify":
        return cmd_verify(args[1:])
    print(f"未知子命令: {command}")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
