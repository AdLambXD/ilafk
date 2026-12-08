"""区域矿点扫描（只读）。

流程：
  1. 抓当前视野 → 模板找矿点图标 → 读等级 → 打分
  2. 可选：按网格拖动地图逐格扫描，拼接成大图去重
  3. 输出 reports/mines_*.json + 标注图，不点击游戏任何东西
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime

import cv2
import numpy as np

from ..core import vision
from ..core.paths import REPORT_DIR
from ..core.vision import find_all
from .base import Module

TYPE_TEMPLATES = {
    "金属": "mine_metal",
    "晶体": "mine_crystal",
    "重氢": "mine_deuterium",
}


@dataclass
class Mine:
    type: str
    level: int
    score: float
    x: int
    y: int
    w: int
    h: int
    tile: int = 0


class MineScanModule(Module):
    id = "minescan"
    name = "找高矿"
    hotkey_action = "minescan"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        cfg = ctx.config.mines or {}
        self.scan_cfg = cfg.get("scan", {})
        self.filter_cfg = cfg.get("filter", {})
        self.output_cfg = cfg.get("output", {})

    # ---------------- 入口 ----------------
    def trigger(self) -> None:
        """热键触发：扫当前视野并出清单。"""
        self.log.info("开始扫描当前视野")
        window = self.ctx.window()
        if window is None:
            self.log.warning("找不到游戏窗口")
            return
        frame = self.ctx.capturer.grab(window)
        if frame is None:
            self.log.warning("抓帧失败")
            return
        mines = self.detect_mines(frame.image)
        self.write_report(mines, frame.image, "view")

    def tick(self) -> None:
        return

    # ---------------- 识别 ----------------
    def detect_mines(self, image: np.ndarray, tile: int = 0) -> list[Mine]:
        weights = self.filter_cfg.get("weights", {})
        min_level = int(self.filter_cfg.get("min_level", 1))
        results: list[Mine] = []
        for type_name, tmpl_name in TYPE_TEMPLATES.items():
            tmpl = self.ctx.pages.cache.get(tmpl_name, 0.75)
            if tmpl is None:
                continue
            for match in find_all(image, tmpl.image, threshold=0.72, scales=(0.9, 1.0, 1.1)):
                level = self._read_level(image, match)
                if level is None:
                    level = int(self.filter_cfg.get("default_level", 1))
                if level < min_level:
                    continue
                weight = float(weights.get(type_name, 1.0))
                results.append(
                    Mine(
                        type=type_name,
                        level=level,
                        score=level * weight,
                        x=match.x,
                        y=match.y,
                        w=match.w,
                        h=match.h,
                        tile=tile,
                    )
                )
        results = self._dedupe(results)
        results.sort(key=lambda m: m.score, reverse=True)
        return results

    def _read_level(self, image: np.ndarray, match) -> int | None:
        # 等级数字通常在图标的右下角，框大一点给 OCR 留余量
        pad = max(6, match.w // 4)
        x1 = max(0, match.x - pad)
        y1 = max(0, match.y - pad)
        x2 = min(image.shape[1], match.x + match.w + pad * 2)
        y2 = min(image.shape[0], match.y + match.h + pad * 2)
        roi = image[y1:y2, x1:x2]
        if roi.size == 0:
            return None
        items = self.ctx.ocr.read(roi, min_score=0.35)
        for item in items:
            digits = "".join(ch for ch in item.text if ch.isdigit())
            if digits:
                value = int(digits)
                if 1 <= value <= 10:
                    return value
        return None

    @staticmethod
    def _dedupe(mines: list[Mine], radius: int = 14) -> list[Mine]:
        picked: list[Mine] = []
        for mine in sorted(mines, key=lambda m: m.score, reverse=True):
            cx, cy = mine.x + mine.w // 2, mine.y + mine.h // 2
            if any(
                abs(cx - (p.x + p.w // 2)) < radius and abs(cy - (p.y + p.h // 2)) < radius
                for p in picked
            ):
                continue
            picked.append(mine)
        return picked

    # ---------------- 输出 ----------------
    def write_report(self, mines: list[Mine], image: np.ndarray, tag: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = REPORT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / f"mines_{stamp}_{tag}.json"
        json_path.write_text(
            json.dumps([asdict(m) for m in mines], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if self.output_cfg.get("save_annotated", True):
            canvas = image.copy()
            for idx, mine in enumerate(mines, start=1):
                color = {"金属": (200, 200, 200), "晶体": (255, 170, 60), "重氢": (80, 200, 255)}.get(
                    mine.type, (0, 255, 0)
                )
                cv2.rectangle(canvas, (mine.x, mine.y), (mine.x + mine.w, mine.y + mine.h), color, 2)
                cv2.putText(
                    canvas,
                    f"#{idx} {mine.type} L{mine.level}",
                    (mine.x, max(14, mine.y - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    color,
                    1,
                    cv2.LINE_AA,
                )
            vision.save_png(out_dir / f"mines_{stamp}_{tag}.png", canvas)
        self.log.info("扫描完成：%d 个矿点，清单 %s", len(mines), json_path.name)
        for idx, mine in enumerate(mines[:12], start=1):
            self.log.info("  #%02d %s Lv.%d 评分 %.1f @(%d,%d)", idx, mine.type, mine.level, mine.score, mine.x, mine.y)

    def status(self) -> str:
        return "找高矿: 热键扫描当前视野"
