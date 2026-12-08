"""视觉识别：模板匹配、颜色探针、帧差。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class Match:
    name: str
    score: float
    x: int
    y: int
    w: int
    h: int
    scale: float = 1.0

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.w, self.y + self.h


class Template:
    def __init__(self, name: str, image: np.ndarray, threshold: float = 0.8) -> None:
        self.name = name
        self.image = image
        self.threshold = threshold
        self.h, self.w = image.shape[:2]

    @classmethod
    def load(cls, path: Path, threshold: float = 0.8) -> Template:
        image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise FileNotFoundError(f"模板读取失败: {path}")
        return cls(path.stem, image, threshold)


class TemplateCache:
    def __init__(self, directory: Path | None = None) -> None:
        from .paths import TEMPLATES

        self.directory = directory or TEMPLATES
        self._cache: dict[str, tuple[float, Template]] = {}

    def get(self, name: str, threshold: float = 0.8) -> Template | None:
        path = self.directory / (name if name.endswith(".png") else f"{name}.png")
        if not path.exists():
            return None
        mtime = path.stat().st_mtime
        cached = self._cache.get(name)
        if cached and cached[0] == mtime:
            return cached[1]
        tmpl = Template.load(path, threshold)
        tmpl.name = name.removesuffix(".png")
        self._cache[name] = (mtime, tmpl)
        return tmpl

    def names(self) -> list[str]:
        if not self.directory.exists():
            return []
        return sorted(p.stem for p in self.directory.glob("*.png"))


def find_all(
    image: np.ndarray,
    template: np.ndarray,
    threshold: float = 0.8,
    scales: tuple[float, ...] = (1.0,),
    region: tuple[int, int, int, int] | None = None,
    max_results: int = 50,
    min_distance: int = 8,
) -> list[Match]:
    """多尺度模板匹配，返回去重后的命中点。"""
    if region is not None:
        x1, y1, x2, y2 = region
        roi = image[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        offset = (max(0, x1), max(0, y1))
    else:
        roi = image
        offset = (0, 0)
    if roi.size == 0 or template.size == 0:
        return []

    results: list[Match] = []
    for scale in scales:
        if scale == 1.0:
            tmpl = template
        else:
            nw = max(4, int(round(template.shape[1] * scale)))
            nh = max(4, int(round(template.shape[0] * scale)))
            tmpl = cv2.resize(template, (nw, nh), interpolation=cv2.INTER_AREA)
        if tmpl.shape[0] > roi.shape[0] or tmpl.shape[1] > roi.shape[1]:
            continue
        scores = cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(scores >= threshold)
        for y, x in zip(ys.tolist(), xs.tolist(), strict=True):
            results.append(
                Match(
                    name="",
                    score=float(scores[y, x]),
                    x=x + offset[0],
                    y=y + offset[1],
                    w=tmpl.shape[1],
                    h=tmpl.shape[0],
                    scale=scale,
                )
            )
    results.sort(key=lambda m: m.score, reverse=True)
    picked: list[Match] = []
    for match in results:
        cx, cy = match.center
        if any(abs(cx - p.center[0]) < min_distance and abs(cy - p.center[1]) < min_distance for p in picked):
            continue
        picked.append(match)
        if len(picked) >= max_results:
            break
    return picked


def find_best(
    image: np.ndarray,
    template: np.ndarray,
    threshold: float = 0.8,
    region: tuple[int, int, int, int] | None = None,
    scales: tuple[float, ...] = (1.0,),
) -> Match | None:
    matches = find_all(image, template, threshold, scales, region, max_results=1)
    return matches[0] if matches else None


def color_ratio(
    image: np.ndarray,
    hsv_lo: tuple[int, int, int],
    hsv_hi: tuple[int, int, int],
    region: tuple[int, int, int, int] | None = None,
) -> float:
    """区域内满足 HSV 区间的像素占比，用于判断按钮是否可点（亮绿/灰）。"""
    if region is not None:
        x1, y1, x2, y2 = region
        roi = image[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
    else:
        roi = image
    if roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_lo, np.uint8), np.array(hsv_hi, np.uint8))
    return float(np.count_nonzero(mask)) / float(mask.size)


def frame_diff(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 1.0
    gray_a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    return float(np.mean(cv2.absdiff(gray_a, gray_b))) / 255.0


def save_png(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", image)
    if ok:
        buf.tofile(str(path))


def draw_matches(image: np.ndarray, matches: list[Match], color=(0, 255, 0)) -> np.ndarray:
    canvas = image.copy()
    for m in matches:
        cv2.rectangle(canvas, (m.x, m.y), (m.x + m.w, m.y + m.h), color, 2)
        cv2.putText(
            canvas,
            f"{m.name or 'match'} {m.score:.2f}",
            (m.x, max(12, m.y - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            1,
            cv2.LINE_AA,
        )
    return canvas
