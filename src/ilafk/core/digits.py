"""基地等级数字识别（模板匹配）。

为什么不用 OCR：左下角那个「几本」是美术字，RapidOCR 无论怎么预处理都读不出来
（2/3/5/6 都试过）。所以改成：把每个等级的数字从游戏里截一张当模板，
用模板匹配认。

新增等级时：在校准中心选 `base_level`（类型 digit），按 F5 抓图，
点「抓当前数字」→ 输入数字 → 存成 assets/templates/digits/digit_N.png。

分数参考（真机 141x176 模板）：同一数字 1.000；5 vs 6 只有 0.85；
其他数字之间 ≤0.62。所以 0.90 的阈值 + 0.03 的二名差距判定够用。
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

from .paths import TEMPLATES
from .vision import find_best

log = logging.getLogger(__name__)

DIGIT_DIR = TEMPLATES / "digits"
MATCH_MIN = 0.90
MARGIN_MIN = 0.03


class DigitReader:
    """把徽章区域裁出来，和 digit_*.png 逐个匹配。"""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or DIGIT_DIR
        self._templates: dict[int, np.ndarray] = {}
        self._mtime = -1.0

    # ---------------- 模板 ----------------
    def reload(self) -> None:
        if not self.directory.exists():
            self._templates = {}
            return
        newest = max((path.stat().st_mtime for path in self.directory.glob("digit_*.png")), default=0.0)
        if newest == self._mtime:
            return
        templates: dict[int, np.ndarray] = {}
        for path in sorted(self.directory.glob("digit_*.png")):
            try:
                number = int(path.stem.split("_")[-1])
            except ValueError:
                continue
            image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is not None:
                templates[number] = image
        self._templates = templates
        self._mtime = newest

    @property
    def numbers(self) -> list[int]:
        self.reload()
        return sorted(self._templates)

    def save_digit(self, image: np.ndarray, number: int) -> Path:
        """把一张裁剪图存成某个数字的模板。"""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"digit_{number}.png"
        ok, buf = cv2.imencode(".png", image)
        if not ok:  # pragma: no cover
            raise RuntimeError("数字模板编码失败")
        buf.tofile(str(path))
        self._mtime = -1.0
        self.reload()
        return path

    # ---------------- 识别 ----------------
    def read(self, image: np.ndarray, box: tuple[int, int, int, int]) -> tuple[int | None, float]:
        """box = 徽章像素框；返回 (数字 or None, 分数)。"""
        self.reload()
        if not self._templates or image is None or image.size == 0:
            return None, 0.0
        x0, y0, x1, y1 = box
        height, width = image.shape[:2]
        pad_x = max(4, (x1 - x0) // 10)
        pad_y = max(4, (y1 - y0) // 10)
        sx0 = max(0, x0 - pad_x)
        sy0 = max(0, y0 - pad_y)
        sx1 = min(width, x1 + pad_x)
        sy1 = min(height, y1 + pad_y)
        scene = image[sy0:sy1, sx0:sx1]
        if scene.size == 0:
            return None, 0.0

        scored: list[tuple[float, int]] = []
        for number, template in self._templates.items():
            match = find_best(scene, template, 0.0)
            if match is not None:
                scored.append((match.score, number))
        if not scored:
            return None, 0.0
        scored.sort(reverse=True)
        best_score, best_number = scored[0]
        if best_score < MATCH_MIN:
            return None, best_score
        if len(scored) > 1 and best_score - scored[1][0] < MARGIN_MIN:
            # 两个数字分数太接近，宁可不认
            return None, best_score
        return best_number, best_score
