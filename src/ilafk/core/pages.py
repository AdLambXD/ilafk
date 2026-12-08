"""界面识别。

规则放在 assets/pages.toml：
  [pages.基地全景]
  templates = ["anchor_base"]        # 必须全部命中
  keywords  = ["基地建设", "返回地图"] # 至少命中一个
  boxes     = { 队列条 = "queue_bar" } # 该界面上要额外 OCR 的区域（引用 regions.toml）
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .capture import Frame
from .vision import Match, Template, TemplateCache, find_best

log = logging.getLogger(__name__)


class PageKind(StrEnum):
    UNKNOWN = "unknown"
    GALAXY_LIST = "星系列表"      # 客户端重启/掉线后的选服界面，必须人工处理
    STAR_MAP = "星图"
    BASE_MAIN = "基地主界面"      # 3D 基地，各功能区热点 + 底部页签
    BASE_BUILD = "基地建设"       # 底部页签进的那个页面，右上有一键升级
    UPGRADE_PANEL = "一键升级面板"
    BUILDING_DETAIL = "建筑详情"
    POPUP = "弹窗"
    EXIT_CONFIRM = "退出确认"


@dataclass
class PageRule:
    kind: PageKind
    templates: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    threshold: float = 0.8
    regions: dict[str, str] = field(default_factory=dict)
    box: tuple[float, float, float, float] | None = None


@dataclass
class Detection:
    kind: PageKind
    score: float
    evidence: list[str] = field(default_factory=list)
    before: dict[str, Match | None] = field(default_factory=dict)

    @property
    def known(self) -> bool:
        return self.kind is not PageKind.UNKNOWN


class PageDetector:
    def __init__(self, rules_path: Path | None = None) -> None:
        from .paths import ASSETS

        self.rules_path = rules_path or (ASSETS / "pages.toml")
        self.cache = TemplateCache()
        self.rules: list[PageRule] = []
        self._mtime = 0.0
        self.reload()

    def reload(self) -> None:
        if not self.rules_path.exists():
            self.rules = []
            return
        try:
            mtime = self.rules_path.stat().st_mtime
            if mtime == self._mtime:
                return
            with self.rules_path.open("rb") as fh:
                data = tomllib.load(fh)
            self._mtime = mtime
        except Exception as exc:
            log.warning("页面规则读取失败: %s", exc)
            return
        rules: list[PageRule] = []
        for name, entry in (data.get("pages") or {}).items():
            try:
                kind = PageKind(name)
            except ValueError:
                log.warning("未知页面名: %s", name)
                continue
            box_raw = entry.get("box")
            box: tuple[float, float, float, float] | None = None
            if isinstance(box_raw, list) and len(box_raw) == 4:
                box = (float(box_raw[0]), float(box_raw[1]), float(box_raw[2]), float(box_raw[3]))
            rules.append(
                PageRule(
                    kind=kind,
                    templates=list(entry.get("templates", [])),
                    keywords=list(entry.get("keywords", [])),
                    threshold=float(entry.get("threshold", 0.8)),
                    regions=dict(entry.get("regions", {})),
                    box=box,
                )
            )
        self.rules = rules

    @staticmethod
    def _search_region(
        rule: PageRule, width: int, height: int
    ) -> tuple[int, int, int, int] | None:
        """把规则里的归一化 box 放大 12% 转成像素搜索区。

        模板都是从固定位置裁的，只在附近搜就够了：全屏搜一个模板要 200~300ms。
        放大一点是为了容忍 HUD / 分辨率带来的轻微偏移。
        """
        if not rule.box:
            return None
        x0, y0, x1, y1 = rule.box
        pad_x = (x1 - x0) * 0.12
        pad_y = (y1 - y0) * 0.12
        return (
            int(max(0.0, x0 - pad_x) * width),
            int(max(0.0, y0 - pad_y) * height),
            int(min(1.0, x1 + pad_x) * width),
            int(min(1.0, y1 + pad_y) * height),
        )

    def detect(self, frame: Frame, ocr_items=None) -> Detection:
        image = frame.image
        best = Detection(PageKind.UNKNOWN, 0.0)
        for rule in self.rules:
            evidence: list[str] = []
            before: dict[str, Match | None] = {}
            region = self._search_region(rule, frame.width, frame.height)
            ok = True
            total = 0.0
            for name in rule.templates:
                tmpl: Template | None = self.cache.get(name, rule.threshold)
                if tmpl is None:
                    ok = False
                    evidence.append(f"缺模板 {name}")
                    break
                match = find_best(image, tmpl.image, rule.threshold, region=region)
                before[name] = match
                if match is None:
                    ok = False
                    evidence.append(f"未命中 {name}")
                    break
                evidence.append(f"{name}={match.score:.2f}")
                total += match.score
            if ok and rule.keywords:
                if ocr_items is None:
                    ok = False
                    evidence.append("缺少 OCR")
                else:
                    hits = [item for item in ocr_items if any(k in item.text for k in rule.keywords)]
                    if not hits:
                        ok = False
                        evidence.append("关键词未命中")
                    else:
                        evidence.extend(f"'{h.text}'" for h in hits[:2])
                        total += len(hits)
            if ok:
                score = total / max(1, len(rule.templates) + len(rule.keywords))
                if score >= best.score:
                    best = Detection(rule.kind, score, evidence, before)
        return best
