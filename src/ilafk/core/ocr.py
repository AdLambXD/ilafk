"""OCR：只对 ROI 跑 RapidOCR，带结果缓存与线程限制。"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class OcrItem:
    text: str
    score: float
    box: tuple[int, int, int, int]  # x1, y1, x2, y2（相对传入图像）
    cx: int
    cy: int


_NUMBER_RE = re.compile(r"[-+]?\d[\d,，.]*")
_UNIT = {"万": 1e4, "亿": 1e8, "k": 1e3, "K": 1e3, "M": 1e6, "w": 1e4, "W": 1e4}

# 倒计时上最容易读花的字符：O/0、I/l/|/1 混认
_CLOCK_CONFUSABLE = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})
# 只清洗"像时钟"的片段（数字/冒号连成的一串），免得把建筑名里的 l、O 改成数字
_CLOCK_RUN_RE = re.compile(r"[0-9OoIl|:]{4,}")
# 每段放宽到 1~3 位：OCR 丢前导零时 1:4:6 也是 01:04:06
_HMS_RE = re.compile(r"(\d{1,3})\s*:\s*(\d{1,2})\s*:\s*(\d{1,2})")
_MS_RE = re.compile(r"(\d{1,3})\s*:\s*(\d{1,2})")


def _clean_clock(text: str) -> str:
    """把读花的倒计时还原成 01:23:45：全角→半角、中文冒号→英文、O/I/l→0/1。"""
    fixed = unicodedata.normalize("NFKC", text or "")
    return _CLOCK_RUN_RE.sub(lambda m: m.group(0).translate(_CLOCK_CONFUSABLE), fixed)


def parse_number(text: str) -> float | None:
    """把 OCR 文本里的数字抠出来：支持 1.2万 / 34,500 / 1.2亿。"""
    if not text:
        return None
    cleaned = text.replace(" ", "")
    match = _NUMBER_RE.search(cleaned)
    if not match:
        return None
    raw = match.group(0).replace(",", "").replace("，", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    tail = cleaned[match.end(): match.end() + 1]
    if tail in _UNIT:
        value *= _UNIT[tail]
    return value


def parse_seconds(text: str) -> int | None:
    """解析倒计时：01:23:45 / 12:34 / 3天2小时 / 4小时12分。"""
    if not text:
        return None
    cleaned = _clean_clock(text)
    # 时钟正则只在冒号两侧宽容空格：OCR 把「通用港口4 01:14:06」读成一行时，
    # 去掉空格会变成「通用港口401:14:06」，段位凭空多一位
    m = _HMS_RE.search(cleaned)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    # 兜底：只剩两段，按「分:秒」解释
    m = _MS_RE.search(cleaned)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    compact = cleaned.replace(" ", "")
    total = 0
    found = False
    for pattern, factor in (
        (r"(\d+)天", 86400),
        (r"(\d+)小时", 3600),
        (r"(\d+)时", 3600),
        (r"(\d+)分", 60),
        (r"(\d+)秒", 1),
    ):
        m = re.search(pattern, compact)
        if m:
            total += int(m.group(1)) * factor
            found = True
    return total if found else None


class OcrEngine:
    """懒加载 RapidOCR；引擎单例，线程安全。"""

    _instance: OcrEngine | None = None
    _lock = threading.Lock()

    def __init__(self, threads: int = 2) -> None:
        self.threads = threads
        self._engine = None
        self._engine_lock = threading.Lock()
        self._cache: dict[str, list[OcrItem]] = {}
        self.enabled = True

    @classmethod
    def instance(cls, threads: int = 2) -> OcrEngine:
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(threads)
            return cls._instance

    # ---------------- 引擎 ----------------
    def _ensure_engine(self):
        if self._engine is not None:
            return self._engine
        with self._engine_lock:
            if self._engine is not None:
                return self._engine
            os.environ.setdefault("OMP_THREAD_NUM", str(self.threads))
            os.environ.setdefault("OMP_NUM_THREADS", str(self.threads))
            os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError:  # pragma: no cover
                log.error("未安装 OCR 依赖，请执行: uv sync --extra ocr")
                self.enabled = False
                return None
            self._engine = RapidOCR()
            return self._engine

    # ---------------- 识别 ----------------
    def read(
        self,
        image: np.ndarray,
        min_score: float = 0.45,
        use_cache: bool = True,
    ) -> list[OcrItem]:
        if image is None or image.size == 0 or not self.enabled:
            return []
        key = ""
        if use_cache:
            key = hashlib.blake2b(image.tobytes(), digest_size=12).hexdigest()
            cached = self._cache.get(key)
            if cached is not None:
                return cached
        engine = self._ensure_engine()
        if engine is None:
            return []
        try:
            result, _ = engine(image)
        except Exception as exc:  # pragma: no cover
            log.warning("OCR 失败: %s", exc)
            return []
        items: list[OcrItem] = []
        for entry in result or []:
            box, text, score = entry[0], str(entry[1]), float(entry[2])
            if score < min_score or not text.strip():
                continue
            xs = [int(p[0]) for p in box]
            ys = [int(p[1]) for p in box]
            x1, x2 = min(xs), max(xs)
            y1, y2 = min(ys), max(ys)
            items.append(
                OcrItem(
                    text=text.strip(),
                    score=score,
                    box=(x1, y1, x2, y2),
                    cx=(x1 + x2) // 2,
                    cy=(y1 + y2) // 2,
                )
            )
        if use_cache:
            if len(self._cache) > 256:
                self._cache.clear()
            self._cache[key] = items
        return items

    def find(self, items: Sequence[OcrItem], keywords: Sequence[str], min_score: float = 0.5) -> OcrItem | None:
        for item in items:
            if item.score < min_score:
                continue
            if any(k in item.text for k in keywords):
                return item
        return None

    def find_all(self, items: Sequence[OcrItem], keywords: Sequence[str], min_score: float = 0.5) -> list[OcrItem]:
        return [i for i in items if i.score >= min_score and any(k in i.text for k in keywords)]
