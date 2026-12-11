"""建筑详情 / 一键升级面板的读数：假 OCR + 合成帧，不连真机、不读 reports/。

合成帧是 numpy 画的 1280x800 BGR 图：
- 底色灰 (60,60,60)，HSV 里 S=0，橙色占比 0 —— 就是"灰按钮（点不动）"；
- 可点按钮在 `ui.toml` 的标定框里填纯橙 HSV(20,255,255)，落在
  `buttons.ORANGE_LO~ORANGE_HI` 里，`orange_ratio` 量出来接近 1.0。

页面元素（名字、框、expect）全部来自真 `assets/ui.toml`：这里只换掉模板匹配分
和 OCR 文字，接口一个都不猜。
"""

from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from ilafk.core.capture import Frame
from ilafk.core.paths import UI_MAP_FILE
from ilafk.core.uimap import PageMap, UiMap
from ilafk.ui import buttons
from ilafk.ui.observation import MODAL_ACCEL
from ilafk.ui.read_detail import read_building_detail, read_onekey_panel

WIDTH, HEIGHT = 1280, 800
GREY = (60, 60, 60)  # BGR，S=0：橙色占比 0 = 灰按钮
ORANGE = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[20, 255, 255]]]), cv2.COLOR_HSV2BGR)[0, 0])

DETAIL = "建筑详情"
ONEKEY = "一键升级面板"


# ---------------------------------------------------------------- 合成帧


def _canvas() -> np.ndarray:
    """整帧底色灰：没有任何橙色，所有按钮都"点不动"。"""
    return np.full((HEIGHT, WIDTH, 3), GREY, np.uint8)


def _px(box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    return (
        int(box[0] * WIDTH),
        int(box[1] * HEIGHT),
        int(box[2] * WIDTH),
        int(box[3] * HEIGHT),
    )


def _fill(image: np.ndarray, box: tuple[float, float, float, float], color=ORANGE) -> None:
    """按归一化框（和 ui.toml 同一套坐标）填色。"""
    x0, y0, x1, y1 = _px(box)
    image[y0:y1, x0:x1] = color


def _frame(image: np.ndarray) -> Frame:
    return Frame(image=image, ts=0.0, rect=(0, 0, WIDTH, HEIGHT), backend="file")


# ---------------------------------------------------------------- 假 OCR / 假 UiMap


class FakeOcr:
    """假 OCR：不管图里是什么，一律返回给定的 (文字, 框) 列表。"""

    def __init__(self, items=()):
        self.items = list(items)

    def read(self, image, min_score=0.0, **kw):
        return [SimpleNamespace(text=text, box=box, score=0.9) for text, box in self.items]


class _ScriptedMatchUiMap(UiMap):
    """真 ui.toml，只有模板匹配分是脚本给的（真模板要真帧，测试里没有）。"""

    def __init__(self, scores=None):
        super().__init__(UI_MAP_FILE)
        self.load(force=True)
        self.scores = dict(scores or {})

    def match_element(self, image, element):
        return float(self.scores.get(element.name, 0.0))


class FakeUiMap(_ScriptedMatchUiMap):
    """再加上：假的 OCR 文字、可以"弄丢"任意元素。"""

    def __init__(self, scores=None, texts=None, drop=()):
        super().__init__(scores)
        self.texts = dict(texts or {})
        self.drop = set(drop)

    def page(self, name, create=False):
        page = super().page(name, create)
        if page is None or not self.drop:
            return page
        return PageMap(
            name=page.name,
            priority=page.priority,
            elements=[element for element in page.elements if element.name not in self.drop],
        )

    def read_text(self, frame, element, ocr, min_score=0.45):
        return self.texts.get(element.name, ([], False))


class _NoPageUiMap(_ScriptedMatchUiMap):
    def page(self, name, create=False):
        return None


class _EmptyPageUiMap(_ScriptedMatchUiMap):
    def page(self, name, create=False):
        return PageMap(name=name, elements=[])


# ---------------------------------------------------------------- 页面与元素


@pytest.fixture(scope="module")
def detail_page() -> PageMap:
    uimap = UiMap(UI_MAP_FILE)
    uimap.load(force=True)
    page = uimap.page(DETAIL)
    assert page is not None, f"ui.toml 里没有「{DETAIL}」页"
    return page


@pytest.fixture(scope="module")
def onekey_page() -> PageMap:
    uimap = UiMap(UI_MAP_FILE)
    uimap.load(force=True)
    page = uimap.page(ONEKEY)
    assert page is not None, f"ui.toml 里没有「{ONEKEY}」页"
    return page


def _box(page: PageMap, name: str) -> tuple[float, float, float, float]:
    element = page.find(name)
    assert element is not None, f"ui.toml 里没标定「{name}」"
    return element.box


# ---------------------------------------------------------------- 合成帧自检


def test_synthetic_orange_patch_reads_as_orange(detail_page):
    """先证明这帧里的橙色确实落在 buttons 的橙色区间里，否则后面全是假绿灯。"""
    image = _canvas()
    box = _box(detail_page, "btn_level")
    _fill(image, box)
    assert buttons.orange_ratio(image, _px(box)) > 0.5


# ---------------------------------------------------------------- 建筑详情：按钮


def test_detail_clickable_buttons_are_enabled(detail_page):
    image = _canvas()
    _fill(image, _box(detail_page, "btn_level"))
    _fill(image, _box(detail_page, "btn_enhance"))

    obs = read_building_detail(FakeUiMap(), _frame(image), FakeOcr())

    assert obs.button("btn_level").present is True
    assert obs.button("btn_level").enabled is True
    assert obs.button("btn_level").box is not None
    assert obs.button("btn_enhance").enabled is True
    assert obs.colors["level_ratio"] > 0.5
    assert obs.colors["enhance_ratio"] > 0.5


def test_detail_grey_buttons_are_disabled():
    """灰按钮：橙色占比 0 → enabled=False（不是 None，也不是 True）。"""
    obs = read_building_detail(FakeUiMap(), _frame(_canvas()), FakeOcr())

    for name in ("btn_level", "btn_enhance"):
        assert obs.button(name).present is False
        assert obs.button(name).enabled is False
    assert obs.colors["level_ratio"] < 0.05
    assert obs.colors["enhance_ratio"] < 0.05
    assert obs.modal is None
    # 只报读数：page / score / ts / blank 归 observer 填
    assert obs.page == "unknown"
    assert obs.score == 0.0
    assert obs.ts == 0.0
    assert obs.blank is False


def test_detail_missing_buttons_are_unknown_not_clickable():
    """元素没标定 → enabled=None（看不出灰亮），绝不默认能点。"""
    uimap = FakeUiMap(drop=("btn_level", "btn_enhance"))
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert obs.button("btn_level").enabled is None
    assert obs.button("btn_enhance").enabled is None
    assert "level_ratio" not in obs.colors
    assert "enhance_ratio" not in obs.colors
    assert any("btn_level" in note for note in obs.notes)
    assert any("btn_enhance" in note for note in obs.notes)


# ---------------------------------------------------------------- 建筑详情：文字


def test_detail_texts_are_joined():
    uimap = FakeUiMap(
        texts={
            "text_level": ([" 等级 ", "5 "], True),
            "text_level_next": (["等级 ", "6"], True),
            "detail_cost": (["75万", "/70.2万"], True),
        }
    )
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert obs.texts["level"] == "等级5"
    assert obs.texts["level_next"] == "等级6"
    assert obs.texts["cost"] == "75万/70.2万"


def test_detail_texts_go_through_real_read_text():
    """不绕开 uimap.read_text：OCR 原文拼接、expect 正则都由真实现决定。"""
    ocr = FakeOcr([("等级 5", (10, 10, 40, 20))])
    obs = read_building_detail(_ScriptedMatchUiMap(), _frame(_canvas()), ocr)

    assert obs.texts["level"] == "等级 5"
    assert obs.texts["level_next"] == "等级 5"
    assert obs.texts["cost"] == "等级 5"
    assert "level_max" not in obs.texts  # 没读到「上限」两字


def test_detail_level_max_only_when_matched():
    uimap = FakeUiMap(texts={"text_level_max": (["等级达到上限"], True)})
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert obs.texts["level_max"] == "max"


def test_detail_level_max_absent_when_not_matched():
    uimap = FakeUiMap(texts={"text_level_max": (["等级"], False)})
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert "level_max" not in obs.texts


# ---------------------------------------------------------------- 建筑详情：加速弹窗


def test_detail_accel_dialog_sets_modal():
    uimap = FakeUiMap(scores={"anchor_accel_dialog": 1.0, "btn_accel_close": 0.95})
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert obs.modal == MODAL_ACCEL
    assert obs.button("btn_accel_close").present is True
    assert obs.button("btn_accel_close").enabled is None  # 只判在不在
    assert obs.button("btn_accel_confirm").present is False


def test_detail_accel_dialog_absent_leaves_modal_none():
    uimap = FakeUiMap(scores={"anchor_accel_dialog": 0.36})
    obs = read_building_detail(uimap, _frame(_canvas()), FakeOcr())

    assert obs.modal is None


# ---------------------------------------------------------------- 建筑详情：缺失


def test_detail_empty_page_notes_and_never_raises():
    obs = read_building_detail(_EmptyPageUiMap(), _frame(_canvas()), FakeOcr())

    assert obs.texts == {}
    assert obs.buttons == {}
    assert obs.colors == {}
    assert obs.modal is None
    assert any("btn_level" in note for note in obs.notes)


def test_detail_missing_page_notes_and_never_raises():
    obs = read_building_detail(_NoPageUiMap(), _frame(_canvas()), FakeOcr())

    assert obs.buttons == {}
    assert any(DETAIL in note for note in obs.notes)


# ---------------------------------------------------------------- 一键升级面板


def test_onekey_grey_upgrade_is_disabled(onekey_page):
    image = _canvas()
    obs = read_onekey_panel(FakeUiMap(), _frame(image), FakeOcr())

    assert obs.button("btn_upgrade").present is False
    assert obs.button("btn_upgrade").enabled is False


def test_onekey_clickable_upgrade_is_enabled(onekey_page):
    image = _canvas()
    _fill(image, _box(onekey_page, "btn_upgrade"))
    obs = read_onekey_panel(FakeUiMap(), _frame(image), FakeOcr())

    assert obs.button("btn_upgrade").present is True
    assert obs.button("btn_upgrade").enabled is True


def test_onekey_base_first_checkbox(onekey_page):
    image = _canvas()
    _fill(image, _box(onekey_page, "chk_base_first"))
    uimap = FakeUiMap(scores={"anchor_base_first": 1.0, "chk_base_first": 0.92, "btn_panel_close": 0.9})
    obs = read_onekey_panel(uimap, _frame(image), FakeOcr())

    assert obs.colors["base_first"] > 0.5
    assert obs.button("chk_base_first").present is True
    assert obs.button("chk_base_first").enabled is None
    assert obs.button("btn_panel_close").present is True


def test_onekey_unchecked_checkbox_is_not_orange():
    obs = read_onekey_panel(FakeUiMap(), _frame(_canvas()), FakeOcr())

    assert obs.colors["base_first"] < 0.05


def test_onekey_panel_marker_records_score():
    uimap = FakeUiMap(scores={"anchor_base_first": 0.97})
    obs = read_onekey_panel(uimap, _frame(_canvas()), FakeOcr())

    assert obs.texts["panel_marker"] == "0.970"
    assert float(obs.texts["panel_marker"]) >= 0.9


def test_onekey_missing_page_notes_and_never_raises():
    obs = read_onekey_panel(_NoPageUiMap(), _frame(_canvas()), FakeOcr())

    assert obs.buttons == {}
    assert any(ONEKEY in note for note in obs.notes)
