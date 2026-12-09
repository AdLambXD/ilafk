"""扩建状态机的纯决策测试（不碰游戏窗口）。"""

from __future__ import annotations

import pytest

from ilafk.modules.expand import (
    Condition,
    ExpandAction,
    ExpandSnapshot,
    ExpandState,
    decide,
    format_seconds,
    parse_cost,
    parse_countdown,
)


@pytest.mark.parametrize(
    "text,seconds",
    [
        ("05:30:00", 19800),
        ("00:00:00", 0),
        ("12:00:00", 43200),
        ("剩余 03:07:41", 11261),
        ("05：30：00", 19800),  # 全角冒号也得认
    ],
)
def test_parse_countdown_ok(text, seconds):
    assert parse_countdown(text) == seconds


@pytest.mark.parametrize("text", ["", "0/4", "12万/28.89万", "05:99:00", "扩建", None])
def test_parse_countdown_rejects(text):
    assert parse_countdown(text or "") is None


def test_format_seconds():
    assert format_seconds(19800) == "05:30:00"
    assert format_seconds(0) == "00:00:00"
    assert format_seconds(None) == "未知"


@pytest.mark.parametrize(
    "text,expected",
    [
        # 扩建面板是「需要 / 现有」
        ("12万/28.89万", (120000.0, 288900.0)),
        ("12万/20.1万", (120000.0, 201000.0)),
        ("100万/100万", (1000000.0, 1000000.0)),
        # 现有不足 1 万时游戏不写单位：需要 12万、现有 4885
        ("12万/4885", (120000.0, 4885.0)),
        ("12万/3.739万", (120000.0, 37390.0)),
        ("资源不足", None),
        ("", None),
    ],
)
def test_parse_cost(text, expected):
    assert parse_cost(text) == expected


def cond(name: str, cur: int | None, need: int | None) -> Condition:
    return Condition(name, cur, need)


def snap(state: ExpandState, level: int | None = 5, **kwargs) -> ExpandSnapshot:
    return ExpandSnapshot(state=state, level=level, **kwargs)


def test_condition_satisfied():
    assert cond("通用港口3", 4, 4).satisfied
    assert cond("通用港口3", 5, 4).satisfied
    assert not cond("通用港口3", 0, 4).satisfied
    # 读不到等级 = 不能当作满足
    assert not cond("通用港口3", None, 4).satisfied
    assert not cond("通用港口3", 0, None).satisfied


def test_snapshot_missing_and_conditions_ok():
    needs = [cond("通用港口3", 0, 4), cond("主力舰生产线", 5, 5)]
    snapshot = ExpandSnapshot(conditions=needs)
    assert snapshot.missing == ["通用港口3"]
    assert not snapshot.conditions_ok
    assert ExpandSnapshot(conditions=[cond("通用港口3", 4, 4)]).conditions_ok
    # 一条条件都没读到，绝不能当成"条件已满足"
    assert not ExpandSnapshot().conditions_ok


def test_red_level_text_is_a_gap_signal():
    # 条件里"当前等级不够"是红字：数字能指出具体缺哪栋就只补那栋
    snapshot = ExpandSnapshot(
        state=ExpandState.MODAL_UNMET,
        conditions_red=0.0037,
        conditions=[cond("通用港口3", 3, 4), cond("主力舰生产线", 2, 5)],
    )
    assert snapshot.unmet_signal
    assert snapshot.missing == ["通用港口3", "主力舰生产线"]
    assert not snapshot.conditions_ok

    # 红字说有缺口，数字却读成全部满足 → 数字不可信，清单里的都算缺口
    snapshot = ExpandSnapshot(
        state=ExpandState.MODAL_UNMET,
        conditions_red=0.0037,
        conditions=[cond("通用港口3", 4, 4), cond("主力舰生产线", 5, 5)],
    )
    assert snapshot.missing == ["通用港口3", "主力舰生产线"]


def test_red_signal_with_one_clear_gap_only_lists_that_one():
    # 真机：通用港口3 4/4 已到位、主力舰生产线 0/5 没到位，面板整体红字
    snapshot = ExpandSnapshot(
        state=ExpandState.MODAL_UNMET,
        conditions_red=0.0037,
        conditions=[cond("通用港口3", 4, 4), cond("主力舰生产线", 0, 5)],
    )
    assert snapshot.missing == ["主力舰生产线"]


def test_all_satisfied_without_red_is_ready():
    snapshot = ExpandSnapshot(conditions=[cond("通用港口3", 4, 4)])
    snapshot.conditions_red = 0.0
    assert not snapshot.unmet_signal
    assert snapshot.conditions_ok


def test_warn_banner_means_every_listed_building_is_a_gap():
    # 「条件未全部满足」横条是权威信号；数字能区分时，只补真正没到位的那栋。
    snapshot = ExpandSnapshot(
        state=ExpandState.MODAL_UNMET,
        warn=True,
        conditions=[cond("通用港口3", 4, 4), cond("主力舰生产线", 0, 5)],
    )
    assert snapshot.missing == ["主力舰生产线"]
    assert not snapshot.conditions_ok

    # 数字全读成"满足"时不能信，清单里的都补
    snapshot = ExpandSnapshot(
        state=ExpandState.MODAL_UNMET,
        warn=True,
        conditions=[cond("通用港口3", 4, 4), cond("主力舰生产线", 5, 5)],
    )
    assert snapshot.missing == ["通用港口3", "主力舰生产线"]
    assert not snapshot.conditions_ok


def test_snapshot_cost_ok():
    assert ExpandSnapshot(cost_have=30, cost_need=28.89).cost_ok is True
    assert ExpandSnapshot(cost_have=12, cost_need=28.89).cost_ok is False
    assert ExpandSnapshot().cost_ok is None


def test_cost_red_overrides_numbers():
    # 数字读成"够"也不能信：资源行「现有」变红 = 不够（真机 4.1% 红）
    snapshot = ExpandSnapshot(cost_have=999999, cost_need=1, cost_red=0.041)
    assert snapshot.cost_ok is False
    # 红字占比极低（只是噪声）不影响
    assert ExpandSnapshot(cost_have=30, cost_need=20, cost_red=0.0).cost_ok is True


def test_unmet_modal_closes_so_buildings_get_upgraded():
    snapshot = snap(ExpandState.MODAL_UNMET, conditions=[cond("通用港口3", 0, 4)])
    assert decide(snapshot, armed=True) is ExpandAction.CLOSE_MODAL
    assert decide(snapshot, armed=False) is ExpandAction.CLOSE_MODAL


def test_ready_modal_submits_only_when_armed():
    snapshot = snap(
        ExpandState.MODAL_READY,
        conditions=[cond("通用港口3", 4, 4)],
        cost_have=50,
        cost_need=28.89,
    )
    assert decide(snapshot, armed=True) is ExpandAction.SUBMIT
    # 别人打开的面板，不替人按扩建
    assert decide(snapshot, armed=False) is ExpandAction.CLOSE_MODAL


def test_ready_modal_without_resources_does_not_submit():
    snapshot = snap(
        ExpandState.MODAL_READY,
        conditions=[cond("通用港口3", 4, 4)],
        cost_have=12,
        cost_need=28.89,
    )
    assert decide(snapshot, armed=True) is ExpandAction.CLOSE_MODAL


def test_ready_modal_without_cost_reading_does_not_submit():
    # 资源没读出来时也不点：点了资源不够会弹「资源不足」，整局卡住
    snapshot = snap(ExpandState.MODAL_READY, conditions=[cond("通用港口3", 4, 4)])
    assert snapshot.cost_ok is None
    assert decide(snapshot, armed=True) is ExpandAction.CLOSE_MODAL


def test_unreadable_modal_never_submits():
    snapshot = snap(ExpandState.MODAL_READING)
    assert decide(snapshot, armed=True) is ExpandAction.CLOSE_MODAL


def test_building_modal_only_closes_never_accelerates():
    # 已经点过扩建：面板变成倒计时 + 「加速」，只准关面板，绝不点加速
    snapshot = snap(ExpandState.MODAL_BUILDING, duration_s=19800)
    assert decide(snapshot, armed=True) is ExpandAction.CLOSE_MODAL
    assert decide(snapshot, armed=False) is ExpandAction.CLOSE_MODAL
    assert "扩建进行中" in snapshot.label
    assert "05:30:00" in snapshot.label


def test_normal_drags_up_when_below_max():
    assert decide(snap(ExpandState.NORMAL, 5), armed=False) is ExpandAction.DRAG_UP


def test_normal_stops_at_max_level():
    assert decide(snap(ExpandState.NORMAL, 8), armed=False, max_level=8) is ExpandAction.WAIT
    assert decide(snap(ExpandState.NORMAL, 9), armed=False, max_level=8) is ExpandAction.WAIT


def test_max_level_zero_means_unlimited():
    assert decide(snap(ExpandState.NORMAL, 12), armed=False, max_level=0) is ExpandAction.DRAG_UP


def test_ready_badge_opens_modal():
    assert decide(snap(ExpandState.READY, None), armed=False) is ExpandAction.OPEN_MODAL


def test_disabled_never_expands_and_resets_leftover_drag():
    assert decide(snap(ExpandState.NORMAL, 3), armed=False, allow=False) is ExpandAction.WAIT
    assert decide(snap(ExpandState.READY, None), armed=False, allow=False) is ExpandAction.CANCEL


def test_unknown_state_waits():
    assert decide(snap(ExpandState.UNKNOWN, None), armed=False) is ExpandAction.WAIT


def test_unreadable_level_still_tries_to_expand():
    # 缺数字模板时按"还没到 8 本"处理，否则一个模板缺失就把流程卡死
    assert decide(snap(ExpandState.NORMAL, None), armed=False) is ExpandAction.DRAG_UP


def test_snapshot_label():
    assert "5 本" in snap(ExpandState.NORMAL, 5).label
    assert "本数未知" in snap(ExpandState.NORMAL, None).label
    label = snap(ExpandState.MODAL_UNMET, 5, conditions=[cond("通用港口3", 0, 4)]).label
    assert "通用港口3 0/4" in label
