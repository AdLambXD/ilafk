"""区域矿点扫描（只读）。

流程：抓当前视野 → 找矿点图标 → （能读到就读）等级 → 出清单 + 标注图。
全程不点击游戏。

识别依据（真机标定，见 core/markers.py）：矿点在星图上画成一个亮绿色小图标，
缩得远时没有等级数字，放大到一定档位才在图标旁边画出数字。
所以等级是「尽力而为」：读不到就是 None，位置照常给。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime

import cv2
import numpy as np

from ..core import markers, vision
from ..core.pages import PageKind
from ..core.paths import REPORT_DIR
from .base import Module


@dataclass
class Mine:
    x: int
    y: int
    w: int
    h: int
    level: int | None = None
    score: float = 0.0
    level_score: float = 0.0


@dataclass
class _SheetGeometry:
    """拼图网格的坐标换算：OCR 出来的点 → 第几个窗口。"""

    cell_w: int
    cell_h: int
    cols: int
    scale: int

    def slot_at(self, cx: int, cy: int) -> int | None:
        col = (cx / self.scale) // self.cell_w
        row = (cy / self.scale) // self.cell_h
        if col < 0 or row < 0 or col >= self.cols:
            return None
        return int(row * self.cols + col)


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
        self._summary = "热键扫描当前视野"
        self._last: list[Mine] = []

    # ---------------- 入口 ----------------
    def trigger(self) -> None:
        """热键触发：扫当前视野并出清单。"""
        window = self.ctx.window()
        if window is None:
            self._summary = "找不到游戏窗口"
            self.log.warning("找不到游戏窗口")
            return
        frame = self.ctx.capturer.grab(window)
        if frame is None:
            self._summary = "抓帧失败"
            self.log.warning("抓帧失败")
            return
        page = self.ctx.pages.detect(frame)
        if page.kind is PageKind.GALAXY_LIST:
            self._summary = "停在选服界面，需要人工登录"
            self.log.warning("客户端在选服界面，先人工登录再扫")
            return
        self.log.info("开始扫描当前视野（页面: %s）", page.kind.value)
        mines = self.detect(frame.image)
        self._last = mines
        self.write_report(mines, frame.image, "view")
        if not mines:
            self._summary = "视野内没有矿点"
        else:
            best = mines[0]
            top = f"最高 Lv.{best.level}" if best.level else "等级未显示（放大点才有）"
            self._summary = f"视野内 {len(mines)} 个矿点，{top}"

    def tick(self) -> None:
        return

    # ---------------- 识别 ----------------
    def detect(self, image: np.ndarray) -> list[Mine]:
        if image is None or image.size == 0:
            return []
        height, width = image.shape[:2]
        ui_boxes = self._ui_boxes(width, height)
        icons = markers.find_icons(image, ui_boxes, scale=width / markers.REF_WIDTH)
        sites = markers.group_sites(icons)
        if not sites:
            return []

        max_sites = int(self.scan_cfg.get("max_sites", 200))
        sites = sites[:max_sites]

        weights = self.filter_cfg.get("weights", {})
        default_weight = float(self.filter_cfg.get("default_weight", 1.0))
        min_level = self.filter_cfg.get("min_level", 1)
        read_level = bool(self.scan_cfg.get("read_level", True))

        levels: list[tuple[int | None, float]] = [(None, 0.0)] * len(sites)
        if read_level:
            levels = self._read_levels(image, sites)

        mines: list[Mine] = []
        for site, (level, level_score) in zip(sites, levels, strict=True):
            if level is not None and level < int(min_level):
                continue
            weight = float(weights.get(str(level), default_weight)) if level is not None else default_weight
            mines.append(
                Mine(
                    x=site.x,
                    y=site.y,
                    w=site.w,
                    h=site.h,
                    level=level,
                    score=(level or 0) * weight,
                    level_score=level_score,
                )
            )
        mines.sort(key=lambda m: (-(m.level or 0), m.score, m.y, m.x))
        return mines

    def _ui_boxes(self, width: int, height: int) -> list[tuple[int, int, int, int]]:
        """界面元素占用的区域，扫描时跳过。

        配置里可以写归一化坐标覆盖默认值：[scan] ui_boxes = [[0,0,1,0.05], ...]
        """
        raw = self.scan_cfg.get("ui_boxes")
        if raw:
            boxes = []
            for item in raw:
                fx0, fy0, fx1, fy1 = (float(v) for v in item)
                boxes.append(
                    (int(fx0 * width), int(fy0 * height), int(fx1 * width), int(fy1 * height))
                )
            return boxes
        return markers.default_ui_boxes(width, height)

    def _read_levels(
        self, image: np.ndarray, sites: list[markers.MineSite]
    ) -> list[tuple[int | None, float]]:
        """尽力读等级：只有窗口里确实有亮字时才 OCR，而且一次 OCR 读完所有窗口。

        远缩放时矿点根本没画数字，这一步几乎不花时间；
        近缩放时每个矿点旁边有数字，才把候选窗口拼成一张网格图一次识别
        （逐窗口调用 OCR 每次要 1.5s 上下，拼图后整屏一次就够）。
        """
        results: list[tuple[int | None, float]] = [(None, 0.0)] * len(sites)
        candidates: list[tuple[int, np.ndarray]] = []
        for index, site in enumerate(sites):
            window = self._level_window(image, site)
            if window is None:
                continue
            roi = window[2]
            if not self._has_text(roi):
                continue
            candidates.append((index, roi))
        if not candidates:
            return results

        sheet, geometry = self._compose_sheet([roi for _, roi in candidates])
        if sheet is None:
            return results
        for item in self.ctx.ocr.read(sheet, min_score=0.4):
            digits = "".join(ch for ch in item.text if ch.isdigit())
            if not digits or len(digits) > 2:
                continue
            value = int(digits)
            if not 1 <= value <= 10:
                continue
            slot = geometry.slot_at(item.cx, item.cy)
            if slot is None or slot >= len(candidates):
                continue
            target = candidates[slot][0]
            current = results[target]
            if current[0] is None or item.score > current[1]:
                results[target] = (value, item.score)
        return results

    # 拼图参数：每格尺寸、列数、整体放大倍数
    SHEET_CELL = (170, 130)
    SHEET_COLS = 4
    SHEET_SCALE = 4

    def _compose_sheet(self, rois: list[np.ndarray]) -> tuple[np.ndarray | None, _SheetGeometry]:
        cell_w, cell_h = self.SHEET_CELL
        cols = self.SHEET_COLS
        rows = (len(rois) + cols - 1) // cols
        sheet = np.zeros((rows * cell_h, cols * cell_w, 3), np.uint8)
        for slot, roi in enumerate(rois):
            if roi.size == 0:
                continue
            scale = min(cell_w / roi.shape[1], cell_h / roi.shape[0])
            new_w = max(1, int(roi.shape[1] * scale))
            new_h = max(1, int(roi.shape[0] * scale))
            resized = cv2.resize(roi, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
            row, col = divmod(slot, cols)
            off_x = col * cell_w + (cell_w - new_w) // 2
            off_y = row * cell_h + (cell_h - new_h) // 2
            sheet[off_y : off_y + new_h, off_x : off_x + new_w] = resized
        upscaled = cv2.resize(
            sheet, None, fx=self.SHEET_SCALE, fy=self.SHEET_SCALE, interpolation=cv2.INTER_CUBIC
        )
        return upscaled, _SheetGeometry(cell_w, cell_h, cols, self.SHEET_SCALE)

    @staticmethod
    def _level_window(
        image: np.ndarray, site: markers.MineSite
    ) -> tuple[int, int, np.ndarray] | None:
        """等级数字通常画在图标正下方/右下，取一个略往下的窗口。"""
        size = max(site.w, site.h, 8)
        pad_x = int(size * 2.2)
        pad_top = int(size * 1.2)
        pad_bottom = int(size * 3.2)
        x0 = max(0, site.x - pad_x)
        y0 = max(0, site.y - pad_top)
        x1 = min(image.shape[1], site.x + site.w + pad_x)
        y1 = min(image.shape[0], site.y + site.h + pad_bottom)
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        return x0, y0, image[y0:y1, x0:x1]

    @staticmethod
    def _has_text(roi: np.ndarray) -> bool:
        """粗筛：窗口里有没有一小撮亮而中性（不偏色）的像素（数字）。

        矿点图标本身是高饱和绿色，背景是深色；等级数字是接近灰白的高亮文字
        （实测亮度 130 左右、RGB 三通道差 < 30），所以用亮度 + 低色偏来筛。
        """
        if roi.size == 0:
            return False
        lum = roi.mean(axis=2)
        spread = roi.max(axis=2).astype(np.int16) - roi.min(axis=2).astype(np.int16)
        bright = (lum >= 115) & (spread <= 55)
        count = int(bright.sum())
        return 20 <= count <= roi.shape[0] * roi.shape[1] * 0.35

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
            for index, mine in enumerate(mines, start=1):
                label = f"#{index}" + (f" Lv.{mine.level}" if mine.level else "")
                cv2.rectangle(
                    canvas,
                    (mine.x - 4, mine.y - 4),
                    (mine.x + mine.w + 4, mine.y + mine.h + 4),
                    (0, 255, 255),
                    1,
                )
                cv2.putText(
                    canvas,
                    label,
                    (mine.x - 2, max(12, mine.y - 7)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (0, 255, 255),
                    1,
                    cv2.LINE_AA,
                )
            vision.save_png(out_dir / f"mines_{stamp}_{tag}.png", canvas)
        self.log.info("扫描完成：%d 个矿点，清单 %s", len(mines), json_path.name)
        for index, mine in enumerate(mines[:12], start=1):
            level = f"Lv.{mine.level}" if mine.level else "Lv.?"
            self.log.info("  #%02d %s @(%d,%d)", index, level, mine.x, mine.y)

    def status(self) -> str:
        return f"找高矿: {self._summary}"
