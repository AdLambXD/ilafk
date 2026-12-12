"""恢复策略：一次只出一小步，且永远不点付费/加速入口（不碰真机）。"""

from __future__ import annotations

import pytest

from ilafk.exec.actions import KIND_CLICK, KIND_WAIT
from ilafk.exec.recover import BLANK_WAIT_S, HOME_BOX, is_home, recover_action
from ilafk.ui.observation import (
    MODAL_ACCEL,
    MODAL_EXPAND,
    MODAL_ONEKEY,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_ONEKEY_PANEL,
    PAGE_RECOVER,
    PAGE_STAR_MAP,
    PAGE_UNKNOWN,
    Observation,
)


def test_expand_modal_closes_itself() -> None:
    action = recover_action(Observation(page=PAGE_BASE_BUILD, modal=MODAL_EXPAND))
    assert action is not None
    assert action.kind == KIND_CLICK
    assert action.page == PAGE_BASE_BUILD
    assert action.target == "expand_modal_close"


def test_accel_dialog_closes_never_confirms() -> None:
    action = recover_action(Observation(page=PAGE_BUILDING_DETAIL, modal=MODAL_ACCEL))
    assert action is not None
    assert action.target == "btn_accel_close"
    assert action.target != "btn_accel_confirm"
    assert action.allow_unknown_page is False


def test_onekey_panel_closes() -> None:
    """面板盖在基地建设页上：X 必须按「当前页」去找，否则执行器的页面闸门会拦下。"""
    on_build = recover_action(Observation(page=PAGE_BASE_BUILD, modal=MODAL_ONEKEY))
    on_panel = recover_action(Observation(page=PAGE_ONEKEY_PANEL, modal=MODAL_ONEKEY))

    assert on_build is not None
    assert on_build.page == PAGE_BASE_BUILD
    assert on_build.target == "btn_panel_close"
    assert on_panel is not None
    assert on_panel.page == PAGE_ONEKEY_PANEL
    assert on_panel.target == "btn_panel_close"


def test_blank_frame_only_waits() -> None:
    action = recover_action(Observation(page=PAGE_UNKNOWN, blank=True))
    assert action is not None
    assert action.kind == KIND_WAIT
    assert action.seconds == pytest.approx(BLANK_WAIT_S)


def test_detail_goes_back_to_cards() -> None:
    action = recover_action(Observation(page=PAGE_BUILDING_DETAIL))
    assert action is not None
    assert action.target == "back_to_cards"


def test_build_page_goes_back_to_map() -> None:
    action = recover_action(Observation(page=PAGE_BASE_BUILD))
    assert action is not None
    assert action.target == "back"


@pytest.mark.parametrize("page", [PAGE_STAR_MAP, PAGE_RECOVER, PAGE_UNKNOWN])
def test_lost_pages_click_the_same_corner_blindly(page: str) -> None:
    action = recover_action(Observation(page=page))
    assert action is not None
    assert action.kind == KIND_CLICK
    assert action.allow_unknown_page is True
    assert action.box == HOME_BOX
    assert action.target == ""


def test_home_needs_no_recovery() -> None:
    obs = Observation(page=PAGE_BASE_MAIN)
    assert recover_action(obs) is None
    assert is_home(obs) is True


def test_home_with_modal_is_not_home() -> None:
    obs = Observation(page=PAGE_BASE_MAIN, modal=MODAL_EXPAND)
    assert is_home(obs) is False
    assert recover_action(obs) is not None


def test_modal_wins_over_page_recovery() -> None:
    """浮层开着时先关浮层，别去点背后的返回。"""
    obs = Observation(page=PAGE_BUILDING_DETAIL, modal=MODAL_ACCEL)
    action = recover_action(obs)
    assert action is not None
    assert action.target == "btn_accel_close"


def test_accel_close_follows_the_page_it_was_read_on() -> None:
    """加速弹窗盖住详情页时整帧会被认成「基地建设」，X 必须从那一页找得到。

    2026-12-12 真机：弹窗打开时 `building_detail` 的锚点被盖住、页面掉到 0.333，
    而「基地建设」标题漏到 0.769 被认下。若 X 只登记在详情页，执行器的页面闸门
    会永远拦下这一步 —— 弹窗关不掉，就是"活着但卡死"。
    """
    action = recover_action(Observation(page=PAGE_BASE_BUILD, modal=MODAL_ACCEL))
    assert action is not None
    assert action.target == "btn_accel_close"
    assert action.page == PAGE_BASE_BUILD

    action = recover_action(Observation(page=PAGE_BUILDING_DETAIL, modal=MODAL_ACCEL))
    assert action is not None
    assert action.page == PAGE_BUILDING_DETAIL

    # 页面掉到基地主界面也一样：X 在那一页也登记了
    action = recover_action(Observation(page=PAGE_BASE_MAIN, modal=MODAL_ACCEL))
    assert action is not None
    assert action.page == PAGE_BASE_MAIN
    assert action.target == "btn_accel_close"


def test_recovery_never_targets_paid_entries() -> None:
    """所有恢复动作的目标名里都不许出现加速/确认类入口。"""
    pages = [
        Observation(page=PAGE_BASE_BUILD, modal=MODAL_EXPAND),
        Observation(page=PAGE_BUILDING_DETAIL, modal=MODAL_ACCEL),
        Observation(page=PAGE_BUILDING_DETAIL),
        Observation(page=PAGE_BASE_BUILD),
        Observation(page=PAGE_STAR_MAP),
    ]
    for obs in pages:
        action = recover_action(obs)
        assert action is not None
        assert "confirm" not in action.target
        assert "accel" not in action.target or action.target.endswith("_close")
