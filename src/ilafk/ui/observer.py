"""一帧画面 → 一个 `Observation`。

两步：先认页面（`UiMap.detect`，模板匹配），再把这一页交给对应的读数函数。
观测必须是纯函数：同一帧 + 同一份 `ui.toml` 得到同样的 `Observation`，
否则影子模式（`tools/shadow.py`）逐帧 diff 就没有意义了。

浮层与页面分开记：
- 「基地建设」页上开着扩建面板 → `page="base_build"`、`modal="expand"`
- 「建筑详情」页上误开了加速弹窗 → `page="building_detail"`、`modal="accel"`

浮层会把页面锚点挡住：扩建面板铺满屏幕、加速弹窗盖住详情页右侧，这时候
`UiMap.detect` 一页都认不出来（实测 `live_modal_now.png` → 0.00 分）。所以认出
`unknown` 之后还要再探一次浮层锚点，否则引擎会把"面板开着"当成"页面丢了"，
跑去恢复页面而不是读面板。

黑帧不认页面：灰度标准差过小就是纯黑/纯色（实测 81 张失败图里 71 张是全黑），
直接返回 `blank=True`，让上层去恢复，而不是拿一张黑图去匹配模板。

「建筑详情」有两种布局：一种是带「i」锚点的标准页；另一种是详情面板直接盖在
「基地建设」页上、左上角没有「i」，`detect` 会把它认成 `base_build`。所以 `detect`
给出 `base_build` 之后再用详情页升级按钮的橙色占比复核一次（`ORANGE_DETAIL_MIN`），
是详情就把页面换成 `building_detail`，读数也必须换成 `read_building_detail`。
"""

from __future__ import annotations

import logging

import cv2

from ..core.uimap import UiMap
from .buttons import orange_ratio
from .observation import (
    MODAL_ACCEL,
    MODAL_EXPAND,
    MODAL_ONEKEY,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_NAMES,
    PAGE_ONEKEY_PANEL,
    PAGE_UNKNOWN,
    Observation,
    blank_observation,
    page_id,
)
from .read_base import read_base_build, read_base_main
from .read_detail import read_building_detail, read_onekey_panel

log = logging.getLogger(__name__)

# 灰度标准差低于它：整帧几乎是同一个颜色（纯黑、纯白、纯灰加载中）。
BLANK_STD = 2.0

# 认页面时低于这个分数就当 unknown，宁可不认识也不要认错。
MIN_PAGE_SCORE = 0.55

# 「详情面板盖在建设页上」这一种详情布局的复核阈值：在 `建筑详情.btn_level`
# 标定框（`assets/ui.toml` 归一化 0.15, 0.60, 0.30, 0.66）里量橙色占比
# （`buttons.orange_ratio`，真机实测报告见下）。
#
# 实测依据（`reports/` 里 2560×1600、文件名不以 `calib_` 开头的帧）：
# 真建设页 77 张占比全是 0.000；另有 7 张 0.639~0.640，逐张看图确认都是
# 详情面板盖在建设页上的帧（`before_x.png`、`uimap_verify_基地建设.png`、
# `card_maintain_0of3.png`、`dbg_now.png`、`manual_20261212_161548.png`、
# `mines_20261208_194826_view.png`、`mines_20261208_194828_view.png`）。
# 空档 0.022 → 0.639，取 0.30。
ORANGE_DETAIL_MIN = 0.30

READERS = {
    PAGE_BASE_MAIN: read_base_main,
    PAGE_BASE_BUILD: read_base_build,
    PAGE_BUILDING_DETAIL: read_building_detail,
    PAGE_ONEKEY_PANEL: read_onekey_panel,
}

# 浮层锚点：页面认不出来时按这张表补探一次（slug, modal, 锚点元素名）。
# 页面中文名从 `PAGE_NAMES` 反查，避免同一个文案在两处出现。
MODAL_PROBES: tuple[tuple[str, str, str], ...] = (
    (PAGE_BASE_BUILD, MODAL_EXPAND, "expand_modal"),
    (PAGE_BUILDING_DETAIL, MODAL_ACCEL, "anchor_accel_dialog"),
    (PAGE_ONEKEY_PANEL, MODAL_ONEKEY, "anchor_base_first"),
)


def is_blank(image) -> bool:
    """整帧是不是纯黑/纯色（加载中、窗口最小化、抓帧失败）。"""
    if image is None or getattr(image, "size", 0) == 0:
        return True
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return float(gray.std()) < BLANK_STD


def detail_panel_orange(uimap: UiMap, image) -> float:
    """`建筑详情.btn_level` 标定框里的橙色占比；没这一页/没这个框就是 0.0。

    纯图像、纯函数：同一帧 + 同一份 `ui.toml` 永远得到同一个数，影子模式才能逐帧 diff。
    """
    page = uimap.page(PAGE_NAMES[PAGE_BUILDING_DETAIL])
    element = page.find("btn_level") if page else None
    if element is None:
        return 0.0
    height, width = image.shape[:2]
    return orange_ratio(image, element.px(width, height))


class Observer:
    """把一帧读成 `Observation`。

    `uimap` 与 `ocr` 都延迟创建：单测可以塞假的进来，真机跑一次只初始化一次。
    """

    def __init__(self, uimap: UiMap | None = None, ocr=None) -> None:
        self._uimap = uimap
        self._ocr = ocr

    @property
    def uimap(self) -> UiMap:
        if self._uimap is None:
            self._uimap = UiMap()
            self._uimap.load()
        return self._uimap

    @property
    def ocr(self):
        if self._ocr is None:
            from ..core.ocr import OcrEngine

            self._ocr = OcrEngine.instance(2)
        return self._ocr

    def probe_modal(self, image) -> tuple[str, str] | None:
        """页面认不出来时，看是不是有浮层盖着锚点。返回 (slug, modal)。"""
        for slug, modal, element_name in MODAL_PROBES:
            page = self.uimap.page(PAGE_NAMES[slug])
            element = page.find(element_name) if page else None
            if element is None or not element.template:
                continue
            try:
                score = float(self.uimap.match_element(image, element))
            except Exception as exc:  # 探浮层失败不该让整帧读不了
                log.debug("探浮层「%s」失败：%s", element_name, exc)
                continue
            if score >= MIN_PAGE_SCORE:
                return slug, modal
        return None

    def observe(self, frame) -> Observation:
        """读一帧。任何读数失败都只记 note，不抛异常。"""
        image = frame.image
        ts = float(getattr(frame, "ts", 0.0))
        if is_blank(image):
            return blank_observation(ts)

        page_map, score = self.uimap.detect(image)
        slug = page_id(page_map.name if page_map else None)
        if page_map is None or score < MIN_PAGE_SCORE:
            slug = PAGE_UNKNOWN

        # 「详情面板盖在建设页上」的详情布局没有「i」锚点，会落到 `base_build`。
        # 详情页的橙色「升级/建造」按钮正好在 `btn_level` 标定框里，用它复核：
        # 是详情就换页面，读数也必须跟着换成 `read_building_detail`，否则上层
        # 拿到的仍是一份建设页读数（没有等级、没有按钮），会以为"点了没反应"。
        detail_by_orange = False
        if slug == PAGE_BASE_BUILD and detail_panel_orange(self.uimap, image) >= ORANGE_DETAIL_MIN:
            slug = PAGE_BUILDING_DETAIL
            detail_by_orange = True

        # 浮层每帧都探：面板可以盖在认得出来的页面上（「一键升级面板」就盖在
        # 基地建设页上，页面分数还并列），只在"认不出"时探会漏掉它。
        probe = self.probe_modal(image)
        modal = None
        if probe is not None:
            if slug == PAGE_UNKNOWN:
                slug, modal = probe
                score = 0.0  # 页面本身没认出来，分数不冒充
            else:
                modal = probe[1]

        reader = READERS.get(slug)
        if reader is None:
            result = Observation()
            if slug == PAGE_UNKNOWN:
                best = page_map.name if page_map else "-"
                result.note(f"认不出页面（最像「{best}」{score:.2f}）")
        else:
            try:
                result = reader(self.uimap, frame, self.ocr)
            except Exception as exc:  # 一页读崩了不能拖垮整轮
                log.warning("读页面「%s」失败：%s", PAGE_NAMES.get(slug, slug), exc)
                result = Observation()
                result.note(f"读页面「{PAGE_NAMES.get(slug, slug)}」失败：{exc}")

        result.page = slug
        result.score = float(score)
        result.ts = ts
        if detail_by_orange:
            result.note("详情面板开着，按建筑详情读")
        if modal is not None:
            if result.modal is None:
                result.modal = modal
            result.note(f"页面被浮层盖住，按「{modal}」处理")
        return result
