"""锚点单独阈值：有的锚点天生分数低（星图页签 0.62），全局 0.85 会把它挡在门外。

规则只有一条：**阈值跟着评分最高的那个锚点走**。一个页面只要它的最高分锚点
达到了自己的阈值，这个页面就认出来了；没有单独设阈值的锚点仍用全局值。
"""

from __future__ import annotations

import numpy as np
import pytest

from ilafk.core.uimap import PAGE_THRESHOLD, Element, UiMap
from ilafk.core.vision import TemplateCache


def make_map(tmp_path):
    uimap = UiMap(tmp_path / "ui.toml")
    uimap.cache = TemplateCache(tmp_path / "templates")
    (tmp_path / "templates").mkdir()
    return uimap


def scene() -> np.ndarray:
    return np.zeros((100, 100, 3), np.uint8)


def fake_scores(monkeypatch, uimap, scores: dict[str, float]) -> None:
    """按锚点名字返回固定分，避开模板匹配（阈值逻辑与图像无关）。"""

    def match(image, element):
        return scores.get(element.name, 0.0)

    monkeypatch.setattr(uimap, "match_element", match)


def page_with(uimap, name: str, *elements: Element, priority: int = 0):
    page = uimap.page(name, create=True)
    page.priority = priority
    page.elements.extend(elements)
    return page


def anchor(name: str, threshold: float | None = None) -> Element:
    return Element(
        name=name,
        type="anchor",
        box=(0.1, 0.1, 0.3, 0.3),
        template=name,
        threshold=threshold,
    )


def test_default_threshold_is_global(tmp_path, monkeypatch):
    uimap = make_map(tmp_path)
    page_with(uimap, "星图", anchor("anchor_map_tabs"))
    fake_scores(monkeypatch, uimap, {"anchor_map_tabs": 0.62})

    assert uimap.detect(scene())[0] is None


def test_lowered_threshold_recognises_low_score_anchor(tmp_path, monkeypatch):
    uimap = make_map(tmp_path)
    page_with(uimap, "星图", anchor("anchor_map_tabs", threshold=0.60))
    fake_scores(monkeypatch, uimap, {"anchor_map_tabs": 0.62})

    page, score = uimap.detect(scene())

    assert page is not None and page.name == "星图"
    assert score == pytest.approx(0.62)


def test_raised_threshold_keeps_borderline_out(tmp_path, monkeypatch):
    uimap = make_map(tmp_path)
    page_with(uimap, "建筑详情", anchor("anchor_detail_info", threshold=0.80), priority=10)
    fake_scores(monkeypatch, uimap, {"anchor_detail_info": 0.66})

    assert uimap.detect(scene())[0] is None


def test_threshold_follows_the_best_anchor(tmp_path, monkeypatch):
    """两个锚点：弱锚点分高但要求也高，强锚点分低但要求也低 —— 用评分最高的那个。"""
    uimap = make_map(tmp_path)
    page_with(
        uimap,
        "页面A",
        anchor("strict", threshold=0.90),
        anchor("loose", threshold=0.50),
    )
    fake_scores(monkeypatch, uimap, {"strict": 0.95, "loose": 0.55})

    page, score = uimap.detect(scene())

    assert page is not None and page.name == "页面A"
    assert score == pytest.approx(0.95)


def test_low_score_with_own_high_threshold_is_not_enough(tmp_path, monkeypatch):
    """分数低的那个锚点自己的阈值更低，但它不是最高分，不该拿它的阈值来放行。"""
    uimap = make_map(tmp_path)
    page_with(
        uimap,
        "页面A",
        anchor("strict", threshold=0.90),
        anchor("loose", threshold=0.50),
    )
    fake_scores(monkeypatch, uimap, {"strict": 0.85, "loose": 0.60})

    # 最高分是 strict（0.85），它要求 0.90 → 不达标；loose 的 0.60 分数更低，
    # 不能用它的 0.50 阈值把页面救回来。
    assert uimap.detect(scene())[0] is None


def test_priority_still_wins_over_a_perfect_parent_page(tmp_path, monkeypatch):
    uimap = make_map(tmp_path)
    page_with(uimap, "基地建设", anchor("anchor_title", threshold=0.75))
    page_with(uimap, "建筑详情", anchor("anchor_detail_info", threshold=0.80), priority=10)
    fake_scores(monkeypatch, uimap, {"anchor_title": 1.0, "anchor_detail_info": 0.85})

    page, _score = uimap.detect(scene())

    assert page is not None and page.name == "建筑详情"


def test_match_pages_keeps_its_two_tuple_shape(tmp_path, monkeypatch):
    """`match_pages` 是公开接口，返回形状不能变（HUD 与旧调用方都在用）。"""
    uimap = make_map(tmp_path)
    page_with(uimap, "页面A", anchor("a", threshold=0.60))
    fake_scores(monkeypatch, uimap, {"a": 0.70})

    rows = uimap.match_pages(scene())

    assert len(rows) == 1
    page, score = rows[0]
    assert page.name == "页面A"
    assert score == pytest.approx(0.70)


def test_threshold_roundtrips_through_ui_toml(tmp_path):
    uimap = make_map(tmp_path)
    page_with(uimap, "星图", anchor("anchor_map_tabs", threshold=0.75))
    page_with(uimap, "基地主界面", anchor("anchor_base_tab"))
    uimap.save()

    loaded = UiMap(tmp_path / "ui.toml")
    loaded.load(force=True)

    star = loaded.page("星图").find("anchor_map_tabs")
    main = loaded.page("基地主界面").find("anchor_base_tab")
    assert star.threshold == pytest.approx(0.75)
    assert main.threshold is None


def test_threshold_is_parsed_from_dict(tmp_path):
    uimap = make_map(tmp_path)
    element = uimap._element_from_dict(
        {"name": "a", "type": "anchor", "box": [0.1, 0.1, 0.2, 0.2], "template": "a", "threshold": 0.62}
    )
    assert element.threshold == pytest.approx(0.62)


def test_global_constant_is_unchanged():
    """全局阈值保持 0.85：只有显式写了的锚点才例外。"""
    assert pytest.approx(0.85) == PAGE_THRESHOLD
