"""`exec/actions.py` 契约：动作构造与等待上限（不碰真机）。"""

from __future__ import annotations

import pytest

from ilafk.exec.actions import (
    KIND_CLICK,
    KIND_KEY,
    KIND_WAIT,
    MAX_WAIT_S,
    Action,
    Expect,
    blocked,
    click,
    done,
    drag,
    press,
    wait,
)


def test_click_carries_page_and_target() -> None:
    action = click("base_build", "expand_submit")
    assert action.kind == KIND_CLICK
    assert action.page == "base_build"
    assert action.target == "expand_submit"
    assert action.payload == {}


def test_drag_and_press_constructs() -> None:
    assert drag("base_build", "expand_drag").kind == "drag"
    key = press("esc")
    assert key.kind == KIND_KEY
    assert key.target == "esc"
    assert key.page == "unknown"


def test_wait_is_clamped_to_max() -> None:
    assert wait(999).seconds == MAX_WAIT_S
    assert wait(0.4).seconds == pytest.approx(0.4)
    assert wait(-3).seconds == 0.0
    assert wait(2.0).kind == KIND_WAIT


def test_unknown_kind_is_rejected() -> None:
    with pytest.raises(ValueError):
        Action(kind="teleport", target="x")


def test_expect_defaults_are_permissive() -> None:
    expect = Expect()
    assert expect.page is None and expect.text is None and expect.gone is None
    assert expect.timeout_s > 0


def test_result_helpers() -> None:
    ok = done(reason="页面变了")
    assert ok.ok is True and ok.failed is False and ok.reason == "页面变了"

    bad = blocked("真人操作，让行")
    assert bad.ok is False and bad.failed is True
    assert bad.observed is None
