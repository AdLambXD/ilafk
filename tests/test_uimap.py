"""界面地图（ui_map.toml）的读写与识别测试。"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from ilafk.core.uimap import Element, UiMap, UiMapError
from ilafk.core.vision import TemplateCache


def make_map(tmp_path):
    uimap = UiMap(tmp_path / "ui_map.toml")
    uimap.cache = TemplateCache(tmp_path / "templates")
    (tmp_path / "templates").mkdir()
    return uimap


def test_roundtrip_keeps_chinese_page_names_and_fields(tmp_path):
    uimap = make_map(tmp_path)
    page = uimap.page("基地建设", create=True)
    page.elements.append(
        Element(name="anchor_title", type="anchor", box=(0.1, 0.1, 0.2, 0.15), template="t1")
    )
    page.elements.append(
        Element(
            name="btn_level",
            type="button",
            box=(0.15, 0.6, 0.3, 0.66),
            to="建筑详情",
        )
    )
    page.elements.append(
        Element(name="cards", type="list", box=(0.0, 0.77, 1.0, 0.88), rows=4, cols=3)
    )
    uimap.save()

    loaded = UiMap(tmp_path / "ui_map.toml")
    loaded.load(force=True)
    assert list(loaded.pages) == ["基地建设"]
    elements = loaded.pages["基地建设"].elements
    assert [e.name for e in elements] == ["anchor_title", "btn_level", "cards"]
    assert elements[0].template == "t1"
    assert elements[1].to == "建筑详情"
    assert (elements[2].rows, elements[2].cols) == (4, 3)
    # 头注释写进去了，方便手改
    assert "界面地图" in (tmp_path / "ui_map.toml").read_text(encoding="utf-8")


def test_invalid_box_is_rejected(tmp_path):
    path = tmp_path / "ui_map.toml"
    path.write_text(
        '[[pages."坏页面".elements]]\nname = "x"\ntype = "anchor"\nbox = [0.5, 0.5, 0.2, 0.6]\n',
        encoding="utf-8",
    )
    uimap = UiMap(path)
    with pytest.raises(UiMapError):
        uimap.load(force=True)


def test_unknown_type_is_rejected(tmp_path):
    path = tmp_path / "ui_map.toml"
    path.write_text(
        '[[pages."坏页面".elements]]\nname = "x"\ntype = "whatever"\nbox = [0.1, 0.1, 0.2, 0.2]\n',
        encoding="utf-8",
    )
    uimap = UiMap(path)
    with pytest.raises(UiMapError):
        uimap.load(force=True)


def test_unique_element_name(tmp_path):
    uimap = make_map(tmp_path)
    page = uimap.page("p", create=True)
    page.elements.append(Element(name="btn", type="button", box=(0, 0, 0.1, 0.1)))
    assert uimap.unique_element_name("p", "btn") == "btn_2"
    page.elements.append(Element(name="btn_2", type="button", box=(0, 0, 0.1, 0.1)))
    assert uimap.unique_element_name("p", "btn") == "btn_3"


def test_rename_and_delete_page(tmp_path):
    uimap = make_map(tmp_path)
    uimap.page("旧", create=True)
    uimap.rename_page("旧", "新")
    assert list(uimap.pages) == ["新"]
    uimap.delete_page("新")
    assert uimap.pages == {}


def test_anchor_matching_picks_the_right_page(tmp_path):
    uimap = make_map(tmp_path)
    templates = tmp_path / "templates"

    # 造两个醒目模板，贴在两张不同的合成画面上
    tmpl_a = np.zeros((60, 80, 3), np.uint8)
    cv2.circle(tmpl_a, (40, 30), 22, (30, 200, 255), -1)
    cv2.putText(tmpl_a, "A", (20, 45), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)

    tmpl_b = np.zeros((60, 80, 3), np.uint8)
    cv2.rectangle(tmpl_b, (10, 10), (70, 50), (200, 80, 30), -1)
    cv2.putText(tmpl_b, "B", (26, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3)

    for name, image in (("a", tmpl_a), ("b", tmpl_b)):
        ok, buf = cv2.imencode(".png", image)
        assert ok
        (templates / f"{name}.png").write_bytes(buf.tobytes())

    page_a = uimap.page("页面A", create=True)
    page_a.elements.append(Element("anchor", "anchor", (0.10, 0.15, 0.2333, 0.30), template="a"))
    page_b = uimap.page("页面B", create=True)
    page_b.elements.append(Element("anchor", "anchor", (0.10, 0.15, 0.2333, 0.30), template="b"))

    scene = np.zeros((400, 600, 3), np.uint8)
    scene[60:120, 60:140] = tmpl_a

    scores = dict((page.name, score) for page, score in uimap.match_pages(scene))
    assert scores["页面A"] > 0.95
    assert scores["页面B"] < 0.5
    page, score = uimap.detect(scene)
    assert page is not None and page.name == "页面A" and score > 0.95


def test_read_text_uses_expect_regex(tmp_path):
    uimap = make_map(tmp_path)
    page = uimap.page("p", create=True)
    element = Element("queue", "text", (0.0, 0.0, 1.0, 1.0), expect=r"\d/\d")
    page.elements.append(element)

    class FakeOcr:
        def __init__(self, texts):
            self.texts = texts

        def read(self, image, min_score=0.45):
            import types

            return [
                types.SimpleNamespace(text=text, score=0.99, cx=0, cy=0, box=(0, 0, 1, 1))
                for text in self.texts
            ]

    class FakeFrame:
        image = np.zeros((100, 100, 3), np.uint8)

    texts, ok = uimap.read_text(FakeFrame(), element, FakeOcr(["队列 1/2"]))
    assert texts == ["队列 1/2"] and ok is True

    texts, ok = uimap.read_text(FakeFrame(), element, FakeOcr(["没有数字"]))
    assert ok is False

def test_optional_and_priority_roundtrip(tmp_path):
    uimap = make_map(tmp_path)
    page = uimap.page("建筑详情", create=True)
    page.priority = 10
    page.elements.append(
        Element("text_next", "text", (0.1, 0.1, 0.2, 0.2), expect="等级", optional=True)
    )
    uimap.save()

    loaded = UiMap(tmp_path / "ui_map.toml")
    loaded.load(force=True)
    loaded_page = loaded.pages["建筑详情"]
    assert loaded_page.priority == 10
    assert loaded_page.elements[0].optional is True


def test_detect_prefers_priority_when_both_qualify(tmp_path):
    """两个页面同分时，priority 大的赢（建筑详情要压过基地建设）。"""
    uimap = make_map(tmp_path)
    templates = tmp_path / "templates"
    image = np.zeros((60, 80, 3), np.uint8)
    cv2.circle(image, (40, 30), 22, (30, 200, 255), -1)
    ok, buf = cv2.imencode(".png", image)
    assert ok
    (templates / "same.png").write_bytes(buf.tobytes())

    low = uimap.page("基地建设", create=True)
    low.elements.append(Element("a", "anchor", (0.10, 0.15, 0.2333, 0.30), template="same"))
    high = uimap.page("建筑详情", create=True)
    high.priority = 10
    high.elements.append(Element("a", "anchor", (0.10, 0.15, 0.2333, 0.30), template="same"))

    scene = np.zeros((400, 600, 3), np.uint8)
    scene[60:120, 60:140] = image
    page, score = uimap.detect(scene)
    assert page is not None and page.name == "建筑详情" and score > 0.95
