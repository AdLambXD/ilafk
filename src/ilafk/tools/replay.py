"""离线复放：对一张截图跑整套识别，不碰游戏。

用法：
    uv run ilafk replay reports/probe_xxx.png
    uv run ilafk replay reports/probe_xxx.png --ocr          # 加跑区域 OCR
    uv run ilafk replay reports/probe_xxx.png --box btn_upgrade  # 只看某个区域

用途：
    - 改完识别规则，先用旧截图验证，再进游戏
    - 标定完检查归一化坐标对不对
    - 排查"为什么页面没认出来"
"""

from __future__ import annotations

import sys
import time

import cv2
import numpy as np

from ..core.capture import Frame
from ..core.config import Config
from ..core.pages import PageDetector
from ..core.vision import save_png


def _load(path: str) -> Frame:
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"读不到图片: {path}")
    h, w = img.shape[:2]
    return Frame(image=img, ts=0.0, rect=(0, 0, w, h), backend="file")


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    if not argv:
        print(__doc__)
        return 1
    path = argv[0]
    frame = _load(path)
    print(f"图片 {path}  {frame.width}x{frame.height}")

    cfg = Config()
    detector = PageDetector()
    t0 = time.perf_counter()
    det = detector.detect(frame, None)
    print(f"页面识别: {det.kind.value}  score={det.score:.3f}  {det.evidence}  ({(time.perf_counter()-t0)*1000:.0f}ms)")

    regions = {}
    with (cfg.root / ".." / "assets" / "regions.toml").resolve().open("rb") as fh:
        import tomllib

        regions = tomllib.load(fh)

    names = [argv[argv.index("--box") + 1]] if "--box" in argv else sorted(regions)

    print("\n区域坐标（归一化 -> 像素）：")
    for name in names:
        box = regions.get(name)
        if not isinstance(box, list) or len(box) != 4:
            continue
        x1, y1, x2, y2 = [float(v) for v in box]
        px = (int(x1 * frame.width), int(y1 * frame.height), int(x2 * frame.width), int(y2 * frame.height))
        print(f"  {name:16s} {box} -> {px}")

    if "--ocr" in argv:
        from ..core.ocr import OcrEngine

        engine = OcrEngine.instance(2)
        print("\n区域 OCR：")
        for name in names:
            box = regions.get(name)
            if not isinstance(box, list) or len(box) != 4:
                continue
            x1, y1, x2, y2 = [float(v) for v in box]
            px = (int(x1 * frame.width), int(y1 * frame.height), int(x2 * frame.width), int(y2 * frame.height))
            roi = frame.image[px[1]:px[3], px[0]:px[2]]
            if roi.size == 0:
                continue
            t0 = time.perf_counter()
            items = engine.read(roi, use_cache=False)
            dt = (time.perf_counter() - t0) * 1000
            print(f"  [{name}] {dt:.0f}ms {len(items)} 条")
            for item in items:
                print(f"      {item.text!r} {item.score:.2f}")

    if "--annotate" in argv:
        canvas = frame.image.copy()
        for name, box in regions.items():
            if not isinstance(box, list) or len(box) != 4:
                continue
            x1, y1, x2, y2 = [float(v) for v in box]
            p1 = (int(x1 * frame.width), int(y1 * frame.height))
            p2 = (int(x2 * frame.width), int(y2 * frame.height))
            cv2.rectangle(canvas, p1, p2, (0, 255, 0), 2)
            cv2.putText(
                canvas,
                name,
                (p1[0] + 3, max(14, p1[1] - 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (0, 255, 0),
                1,
                cv2.LINE_AA,
            )
        out = f"{path.rsplit('.', 1)[0]}_annotated.png"
        save_png(out, canvas)
        print(f"\n标注图: {out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
