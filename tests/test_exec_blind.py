"""执行器的唯一例外：恢复时按固定坐标盲点左下角「基地」。

正常动作一律先核对页面、再查元素；只有 `exec.recover.click_box()` 这条路径
既不认页面也不查元素。这个例外必须验到"只点一下、点在我给的那个框中心"。
"""

from __future__ import annotations

from ilafk.exec.actions import click, click_box
from ilafk.exec.executor import Executor
from ilafk.exec.recover import HOME_BOX
from ilafk.ui.observation import PAGE_BASE_BUILD, PAGE_UNKNOWN, Observation
from test_exec_executor import FakeClock, FakeController, FakeGrab, FakeObserver, make_uimap

WIDTH, HEIGHT = 1000, 500


def make(tmp_path, observations):
    controller = FakeController()
    observer = FakeObserver(*observations)
    grab = FakeGrab()
    clock = FakeClock()
    executor = Executor(
        controller,
        observer,
        make_uimap(tmp_path),
        grab,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    return executor, controller, observer, grab


def test_blind_click_hits_the_box_center(tmp_path) -> None:
    executor, controller, _observer, _grab = make(tmp_path, [Observation(page=PAGE_UNKNOWN)])

    result = executor.run(click_box(HOME_BOX))

    assert result.ok is True
    x0, y0, x1, y1 = HOME_BOX
    assert controller.clicks == [
        ("click", int((x0 + x1) * 0.5 * WIDTH), int((y0 + y1) * 0.5 * HEIGHT))
    ]


def test_blind_click_needs_no_element_in_ui_toml(tmp_path) -> None:
    """恢复时页面上没有任何可查的元素，也不能因此失败。"""
    executor, controller, _observer, _grab = make(tmp_path, [Observation(page=PAGE_UNKNOWN)])

    result = executor.run(click_box((0.0, 0.9, 0.05, 0.95)))

    assert result.ok is True
    assert len(controller.clicks) == 1


def test_blind_click_skips_page_gate_only_when_flagged(tmp_path) -> None:
    """没有 allow_unknown_page 的动作在认不出的页面上仍然一次都不点。"""
    executor, controller, _observer, _grab = make(tmp_path, [Observation(page=PAGE_UNKNOWN)])

    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"))

    assert result.ok is False
    assert controller.clicks == []
    assert "页面不对" in result.reason


def test_blind_click_still_respects_human_interrupt(tmp_path) -> None:
    """盲点不是"绕过安全闸门"：真人正在操作时照样让行。"""
    controller = FakeController(block_on="click")
    observer = FakeObserver(Observation(page=PAGE_UNKNOWN))
    clock = FakeClock()
    executor = Executor(
        controller,
        observer,
        make_uimap(tmp_path),
        FakeGrab(),
        sleep=clock.sleep,
        clock=clock.clock,
    )

    result = executor.run(click_box(HOME_BOX))

    assert result.ok is False
    assert "让行" in result.reason
    assert controller.clicks == []
