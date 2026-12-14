"""`Observer` 的页面识别、浮层补探与容错（不碰真 OCR、不碰真 ui.toml）。"""

from __future__ import annotations

import numpy as np
import pytest

from ilafk.core.capture import Frame
from ilafk.core.uimap import Element, PageMap
from ilafk.ui import observer as observer_mod
from ilafk.ui.observation import (
    MODAL_ACCEL,
    MODAL_EXPAND,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_UNKNOWN,
    Observation,
)
from ilafk.ui.observer import Observer


class FakeUiMap:
    """只有 observer 会用到的那三个能力：detect / page / match_element。"""

    def __init__(self, page_name: str | None, score: float, probe_scores: dict[str, float] | None = None):
        self.page_name = page_name
        self.score = score
        self.probe_scores = probe_scores or {}
        self.pages: dict[str, PageMap] = {}

    def detect(self, image):
        if self.page_name is None:
            return None, 0.0
        return PageMap(name=self.page_name), self.score

    def page(self, name: str):
        return self.pages.get(name)

    def match_element(self, image, element: Element) -> float:
        return self.probe_scores.get(element.name, 0.0)


def make_probe_pages():
    """三张浮层锚点，元素名与 `assets/ui.toml` 一致。"""
    def element(name: str) -> Element:
        return Element(name=name, type="image", box=(0.1, 0.1, 0.5, 0.5), template=name)

    return {
        "基地建设": PageMap(name="基地建设", elements=[element("expand_modal")]),
        "建筑详情": PageMap(name="建筑详情", elements=[element("anchor_accel_dialog")]),
        "一键升级面板": PageMap(name="一键升级面板", elements=[element("anchor_base_first")]),
    }


def make_frame(width: int = 320, height: int = 200, fill: int = 120) -> Frame:
    """有纹理的帧：纯色帧会被 `is_blank` 判成黑帧，测不到页面识别。"""
    image = np.full((height, width, 3), fill, np.uint8)
    image[::8, :, :] = 40
    return Frame(image=image, ts=1.5, rect=(0, 0, width, height), backend="file")


def patch_reader(monkeypatch, slug: str, result: Observation):
    monkeypatch.setitem(observer_mod.READERS, slug, lambda uimap, frame, ocr: result)


def test_blank_frame_short_circuits() -> None:
    uimap = FakeUiMap(PAGE_BASE_MAIN, 1.0)
    observer = Observer(uimap=uimap, ocr=object())
    frame = Frame(image=np.zeros((200, 320, 3), np.uint8), ts=0.0, rect=(0, 0, 320, 200), backend="file")

    obs = observer.observe(frame)

    assert obs.blank is True
    assert obs.page == PAGE_UNKNOWN
    assert obs.notes


def test_known_page_uses_reader_and_fills_header(monkeypatch) -> None:
    patched = Observation(queue=(1, 2))
    patch_reader(monkeypatch, PAGE_BASE_MAIN, patched)
    uimap = FakeUiMap("基地主界面", 0.93)
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BASE_MAIN
    assert obs.queue == (1, 2)
    assert obs.score == pytest.approx(0.93)
    assert obs.ts == pytest.approx(1.5)
    assert obs.blank is False


def test_low_score_becomes_unknown(monkeypatch) -> None:
    uimap = FakeUiMap("基地主界面", 0.20)
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_UNKNOWN
    assert any("认不出页面" in note for note in obs.notes)


def test_modal_over_page_is_probed(monkeypatch) -> None:
    """扩建面板铺满屏幕时页面锚点全被挡住：detect 0 分，但必须认出 base_build。"""
    patched = Observation()
    patch_reader(monkeypatch, PAGE_BASE_BUILD, patched)
    uimap = FakeUiMap(None, 0.0, probe_scores={"expand_modal": 0.97})
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BASE_BUILD
    assert obs.modal == MODAL_EXPAND
    assert any("浮层" in note for note in obs.notes)


def test_accel_dialog_is_probed(monkeypatch) -> None:
    patch_reader(monkeypatch, PAGE_BUILDING_DETAIL, Observation())
    uimap = FakeUiMap(None, 0.0, probe_scores={"anchor_accel_dialog": 1.0})
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BUILDING_DETAIL
    assert obs.modal == MODAL_ACCEL


def test_overlay_on_detected_page_is_still_probed(monkeypatch) -> None:
    """「一键升级面板」盖在基地建设页上：页面认得出 base_build，但浮层必须一起记。"""
    patch_reader(monkeypatch, PAGE_BASE_BUILD, Observation())
    uimap = FakeUiMap("基地建设", 1.0, probe_scores={"anchor_base_first": 0.92})
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BASE_BUILD
    assert obs.modal == "onekey"
    assert any("浮层" in note for note in obs.notes)


def test_reader_result_modal_wins_over_probe(monkeypatch) -> None:
    """读数函数自己认出了浮层时不要被补探覆盖成别的。"""
    patch_reader(monkeypatch, PAGE_BASE_BUILD, Observation(modal=MODAL_EXPAND))
    uimap = FakeUiMap(None, 0.0, probe_scores={"expand_modal": 0.9, "anchor_base_first": 0.95})
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BASE_BUILD
    assert obs.modal == MODAL_EXPAND


def test_probe_without_template_is_skipped() -> None:
    """没有模板图的锚点不能当"匹配 0 分"用，更不能误判。"""
    pages = make_probe_pages()
    pages["基地建设"].elements = [
        Element(name="expand_modal", type="image", box=(0.1, 0.1, 0.5, 0.5), template=None)
    ]
    uimap = FakeUiMap(None, 0.0, probe_scores={"expand_modal": 1.0})
    uimap.pages = pages
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_UNKNOWN
    assert obs.modal is None


def test_reader_exception_is_contained(monkeypatch) -> None:
    def boom(uimap, frame, ocr):
        raise RuntimeError("OCR 崩了")

    monkeypatch.setitem(observer_mod.READERS, PAGE_BASE_MAIN, boom)
    uimap = FakeUiMap("基地主界面", 0.95)
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_BASE_MAIN
    assert any("OCR 崩了" in note for note in obs.notes)


def test_unknown_page_without_probe_notes_reason() -> None:
    uimap = FakeUiMap(None, 0.0)
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == PAGE_UNKNOWN
    assert obs.modal is None
    assert any("认不出页面" in note for note in obs.notes)


def make_detail_page(name: str = "建筑详情") -> PageMap:
    """只带 `btn_level` 的「建筑详情」页：框与 `assets/ui.toml` 一致。"""
    return PageMap(
        name=name,
        elements=[
            Element(name="btn_level", type="button", box=(0.15, 0.60, 0.30, 0.66), to="建筑详情"),
        ],
        priority=10,
    )


def make_canvas(with_orange: bool) -> Frame:
    """灰底 + 斜纹（不成黑帧）；`with_orange` 时在 btn_level 框里画一块橙色按钮。"""
    image = np.full((200, 320, 3), 120, np.uint8)
    image[::8, :, :] = 40
    if with_orange:
        # BGR 橙（H≈16、S=255、V=255）：详情页「升级/建造」的颜色
        image[122:131, 50:94] = (0, 140, 255)
    return Frame(image=image, ts=1.5, rect=(0, 0, 320, 200), backend="file")


def make_build_detected_uimap() -> FakeUiMap:
    """`detect` 认成「基地建设」——没有「i」的那种详情布局就是这样。"""
    uimap = FakeUiMap("基地建设", 0.93)
    uimap.pages = make_probe_pages()
    uimap.pages["建筑详情"] = make_detail_page()
    return uimap


def patch_marking_reader(monkeypatch, slug: str, marker: str) -> None:
    """把读数函数换成只留一个标记的假函数。"""

    def reader(uimap, frame, ocr):
        obs = Observation()
        obs.note(marker)
        return obs

    monkeypatch.setitem(observer_mod.READERS, slug, reader)


def test_detail_panel_over_build_uses_detail_reader(monkeypatch) -> None:
    """详情面板盖在建设页上：页面换成 building_detail，读数也必须换。"""
    patch_marking_reader(monkeypatch, PAGE_BUILDING_DETAIL, "FAKE_DETAIL_READER")
    patch_marking_reader(monkeypatch, PAGE_BASE_BUILD, "FAKE_BUILD_READER")
    observer = Observer(uimap=make_build_detected_uimap(), ocr=object())

    obs = observer.observe(make_canvas(with_orange=True))

    assert obs.page == PAGE_BUILDING_DETAIL
    assert "FAKE_DETAIL_READER" in obs.notes
    assert "FAKE_BUILD_READER" not in obs.notes
    assert any("详情面板开着" in note for note in obs.notes)


def test_build_page_without_orange_keeps_build_reader(monkeypatch) -> None:
    """同一张底图去掉橙色块：真建设页还是 base_build，用建设页的读数函数。"""
    patch_marking_reader(monkeypatch, PAGE_BUILDING_DETAIL, "FAKE_DETAIL_READER")
    patch_marking_reader(monkeypatch, PAGE_BASE_BUILD, "FAKE_BUILD_READER")
    observer = Observer(uimap=make_build_detected_uimap(), ocr=object())

    obs = observer.observe(make_canvas(with_orange=False))

    assert obs.page == PAGE_BASE_BUILD
    assert "FAKE_BUILD_READER" in obs.notes
    assert "FAKE_DETAIL_READER" not in obs.notes
    assert not any("详情面板开着" in note for note in obs.notes)


def test_pages_without_reader_are_reported() -> None:
    """星图这类还没写读数函数的页面：认得出来，但没有 reader。"""
    uimap = FakeUiMap("星图", 0.99)
    uimap.pages = make_probe_pages()
    observer = Observer(uimap=uimap, ocr=object())

    obs = observer.observe(make_frame())

    assert obs.page == "star_map"
    assert obs.modal is None
