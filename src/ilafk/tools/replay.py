"""离线复放：对截图或会话录像跑整套识别，不碰游戏。

用法：
    uv run ilafk replay reports/probe_xxx.png
    uv run ilafk replay reports/probe_xxx.png --ocr          # 加跑区域 OCR
    uv run ilafk replay reports/probe_xxx.png --box btn_upgrade  # 只看某个区域
    uv run ilafk replay --session data/sessions/session_20261210_153000
    uv run ilafk replay --session data/sessions/xxx --json out.jsonl   # 逐帧结论写 jsonl
    uv run ilafk replay --session data/sessions/xxx --ocr     # 顺带跑该页面的区域 OCR

用途：
    - 改完识别规则，先用旧截图/旧录像验证，再进游戏
    - 标定完检查归一化坐标对不对
    - 排查"为什么页面没认出来"
    - 给「影子模式」攒下来的会话打离线标签
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..core.capture import Frame
from ..core.config import Config
from ..core.pages import Detection, PageDetector
from ..core.vision import save_png


def _opt(argv: list[str], name: str) -> str | None:
    """从 argv 里取 `--name 值`（简单命令行，保持跟现有参数风格一致）。"""
    if name not in argv:
        return None
    index = argv.index(name)
    if index + 1 >= len(argv):
        raise SystemExit(f"{name} 缺少参数")
    return argv[index + 1]


def _load(path: str) -> Frame:
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"读不到图片: {path}")
    h, w = img.shape[:2]
    return Frame(image=img, ts=0.0, rect=(0, 0, w, h), backend="file")


def _load_regions(cfg: Config) -> dict:
    with (cfg.root / ".." / "assets" / "regions.toml").resolve().open("rb") as fh:
        import tomllib

        return tomllib.load(fh)


def _pixel_box(box: Any, width: int, height: int) -> tuple[int, int, int, int] | None:
    if not isinstance(box, list) or len(box) != 4:
        return None
    x1, y1, x2, y2 = [float(v) for v in box]
    return (int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height))


def _rule_regions(detector: PageDetector, det: Detection) -> list[str]:
    """识别出来的页面在 pages.toml 里登记了哪些要 OCR 的区域。"""
    names: list[str] = []
    for rule in detector.rules:
        if rule.kind == det.kind:
            for name in rule.regions.values():
                if name not in names:
                    names.append(name)
    return names


def _read_meta(session: Path) -> list[dict]:
    """读 meta.jsonl；没有就按 frame_* 文件名（png/jpg 都行）兜底。"""
    rows: list[dict] = []
    meta_path = session / "meta.jsonl"
    if meta_path.exists():
        for lineno, line in enumerate(meta_path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                print(f"跳过坏行 meta.jsonl:{lineno}")
                continue
            if isinstance(row, dict):
                rows.append(row)
    if not rows:
        for path in sorted(session.glob("frame_*")):
            try:
                index = int(path.stem.rsplit("_", 1)[-1])
            except ValueError:
                continue
            rows.append({"index": index, "file": path.name, "page": None, "score": None})
    rows.sort(key=lambda row: int(row.get("index") or 0))
    return rows


def _frame_path(session: Path, row: dict) -> Path:
    """优先用 meta 里的 file，其次按 index 找 frame_00001.png / .jpg，最后返回 .png 让报错带出名字。"""
    name = row.get("file")
    if isinstance(name, str) and name:
        path = session / name
        if path.exists():
            return path
    index = int(row.get("index") or 0)
    if index > 0:
        for suffix in (".png", ".jpg"):
            path = session / f"frame_{index:05d}{suffix}"
            if path.exists():
                return path
        matches = sorted(session.glob(f"frame_{index:05d}.*"))
        if matches:
            return matches[0]
    return session / f"frame_{index:05d}.png"


def _session_main(session: Path, argv: list[str], json_out: str | None) -> int:
    rows = _read_meta(session)
    if not rows:
        print(f"会话里没有帧: {session}")
        return 1

    detector = PageDetector()
    regions = _load_regions(Config())
    use_ocr = "--ocr" in argv
    box = _opt(argv, "--box")
    ocr_engine = None
    if use_ocr:
        from ..core.ocr import OcrEngine

        ocr_engine = OcrEngine.instance(2)

    writer = None
    if json_out:
        out_path = Path(json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        writer = out_path.open("w", encoding="utf-8")

    counts: dict[str, int] = {}
    written = 0
    print(f"会话 {session}  共 {len(rows)} 帧")
    try:
        for row in rows:
            index = int(row.get("index") or 0)
            frame_path = _frame_path(session, row)
            record: dict = {
                "index": index,
                "frame": frame_path.name,
                "page": None,
                "score": None,
                "ts": row.get("ts"),
            }
            try:
                frame = _load(str(frame_path))
            except SystemExit:
                record["error"] = f"读不到图片: {frame_path.name}"
                print(f"  [{index:05d}] 读不到 {frame_path.name}")
            else:
                t0 = time.perf_counter()
                det = detector.detect(frame, None)
                dt = (time.perf_counter() - t0) * 1000
                record.update(
                    {
                        "page": det.kind.value,
                        "score": round(det.score, 4),
                        "evidence": det.evidence,
                        "w": frame.width,
                        "h": frame.height,
                        "ms": round(dt, 1),
                    }
                )
                counts[det.kind.value] = counts.get(det.kind.value, 0) + 1
                print(
                    f"  [{index:05d}] {frame.width}x{frame.height} {det.kind.value} "
                    f"score={det.score:.3f} ({dt:.0f}ms) {det.evidence}"
                )
                if ocr_engine is not None:
                    names = [box] if box else _rule_regions(detector, det)
                    texts: dict[str, list[str]] = {}
                    for name in names:
                        px = _pixel_box(regions.get(name), frame.width, frame.height)
                        if px is None:
                            continue
                        roi = frame.image[px[1] : px[3], px[0] : px[2]]
                        if roi.size == 0:
                            continue
                        items = ocr_engine.read(roi, use_cache=False)
                        texts[name] = [item.text for item in items]
                        if items:
                            joined = " | ".join(item.text for item in items[:6])
                            print(f"      [{name}] {len(items)} 条 {joined}")
                    if texts:
                        record["ocr"] = texts
            if writer is not None:
                writer.write(json.dumps(record, ensure_ascii=False) + "\n")
                written += 1
    finally:
        if writer is not None:
            writer.close()

    dist = "，".join(f"{name}×{count}" for name, count in sorted(counts.items(), key=lambda kv: -kv[1]))
    print(f"共 {len(rows)} 帧" + (f"  页面分布: {dist}" if dist else ""))
    if json_out:
        print(f"JSONL: {json_out}（{written} 行）")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    session = _opt(argv, "--session")
    json_out = _opt(argv, "--json")
    if session:
        return _session_main(Path(session), argv, json_out)
    if json_out:
        print("--json 只配合 --session 使用（单图模式没有逐帧结论）")
        return 2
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

    regions = _load_regions(cfg)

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
