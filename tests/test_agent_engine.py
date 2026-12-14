"""决策引擎的主干：优先级输入算得对、队列会过期、扩建不空转、待机按倒计时。

详情页那一堆规矩在 `test_agent_detail.py`；这里管的是"这一轮该干哪一类事"。
"""

from __future__ import annotations

import random

import pytest

from _agent_helpers import NOW, base_build, base_main, card, known_must, profile, step_of
from ilafk.agent.engine import (
    BACKOFF_MIN_S,
    EXPAND_MAX_MISSES,
    EXPAND_RECHECK_S,
    QUEUE_MISS_LIMIT,
    WorldState,
    apply_step,
    merge,
    next_step,
    parse_conditions,
)
from ilafk.ui.observation import (
    MODAL_EXPAND,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_STAR_MAP,
    PAGE_UNKNOWN,
    Observation,
)

# ---------------------------------------------------------------- 条件清单


def test_parse_conditions_reads_name_and_required() -> None:
    items = parse_conditions("主力舰生产线 0/5 | 通用港口3 2/4")

    assert [item.name for item in items] == ["主力舰生产线", "通用港口3"]
    assert [(item.cur, item.required) for item in items] == [(0, 5), (2, 4)]


def test_parse_conditions_skips_lines_it_cannot_read() -> None:
    """读不懂的行整行跳过：猜一个 0/1 出来就会升错楼。"""
    items = parse_conditions("需要 5 级 | 通用港口 3/4 | 乱七八糟")

    assert [item.name for item in items] == ["通用港口"]


def test_parse_conditions_accepts_full_width_separator_and_empty() -> None:
    assert len(parse_conditions("通用港口 1/4｜仓库扩展 1/3")) == 2
    assert parse_conditions("") == ()


# ---------------------------------------------------------------- 优先级输入


def test_own_expand_panel_does_not_count_as_popup() -> None:
    """自己打开的扩建面板不能被当成"该关掉的浮层"，否则开了就关、关了又开。"""
    obs = base_build(cards=(card("通用港口"),), modal=MODAL_EXPAND)
    state = merge(WorldState(expand_attempt=True), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal == "expand_base"
    assert step.action is not None and step.action.target == "expand_modal_close"


def test_foreign_panel_is_settled_first() -> None:
    obs = base_build(cards=(card("通用港口"),), modal=MODAL_EXPAND)

    step = step_of(obs, profile("通用港口"))

    assert step.goal == "settle_panel"
    assert step.action is not None and step.action.target == "expand_modal_close"


def test_full_queue_never_triggers_must_build() -> None:
    """队列满的时候点卡片毫无意义：进详情、建不了、再点一次。"""
    state = merge(WorldState(), base_build(modal=MODAL_EXPAND, expand_conditions="主力舰生产线 0/5"), now=NOW)
    state = merge(state, base_main(queue=(2, 2)), now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal != "must_build"


def test_free_slot_with_pending_must_build_picks_must_build() -> None:
    state = merge(WorldState(), base_build(modal=MODAL_EXPAND, expand_conditions="主力舰生产线 0/5"), now=NOW)
    state = merge(state, base_main(queue=(1, 2)), now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal == "must_build"


def test_expand_due_after_queue_full_and_interval() -> None:
    state = merge(WorldState(), base_main(queue=(2, 2)), now=NOW)

    due = next_step(state.copy(expand_checked_at=None), profile("通用港口"), now=NOW)
    not_due = next_step(state.copy(expand_checked_at=NOW), profile("通用港口"), now=NOW)

    assert due.goal == "expand_base"
    assert not_due.goal != "expand_base"


def test_expand_not_due_when_a_slot_is_free() -> None:
    """必升清单已经读过、队列还有空位：这一轮该填队列，不是又去看扩建面板。"""
    state = merge(known_must(), base_main(queue=(0, 2)), now=NOW)

    assert next_step(state, profile("通用港口"), now=NOW).goal == "fill_queue"


def test_cold_start_reads_expand_panel_before_filling_queue() -> None:
    """冷启动：必升清单从没读到过，队列可信但还没读面板 → 先去看一次。

    否则 tier 0 永远空着，只能等队列满；真机上队列很难满，等于这条规则不生效。
    """
    state = merge(WorldState(), base_main(queue=(0, 2)), now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal == "expand_base"
    assert step.action is not None and step.action.target == "btn_base_build"


def test_cold_start_probe_does_not_loop() -> None:
    """读过一次还是没读到条件：按 `EXPAND_RECHECK_S` 隔一小时再看，不许每轮都去拖徽章。"""
    state = merge(WorldState(expand_checked_at=NOW), base_main(queue=(0, 2)), now=NOW)

    assert next_step(state, profile("通用港口"), now=NOW).goal == "fill_queue"
    later = merge(WorldState(expand_checked_at=NOW), base_main(queue=(0, 2)), now=NOW + EXPAND_RECHECK_S + 1)
    assert next_step(later, profile("通用港口"), now=NOW + EXPAND_RECHECK_S + 1).goal == "expand_base"


def test_enhance_sweep_runs_once_then_idle_becomes_reachable() -> None:
    """队列满 → 巡检一次 → 之后是待机，不是每轮都说"还没巡检"。"""
    state = merge(WorldState(expand_checked_at=NOW), base_main(queue=(2, 2)), now=NOW)

    sweep = next_step(state, profile("通用港口"), now=NOW)
    after = apply_step(state, sweep, now=NOW)
    idle = next_step(after, profile("通用港口"), now=NOW)

    assert sweep.goal == "enhance_sweep"
    assert sweep.swept is True
    assert after.enhance_swept is True
    assert idle.goal == "idle_wait"


# ---------------------------------------------------------------- 动作


def test_base_main_goes_to_build_page() -> None:
    step = step_of(base_main(queue=(0, 2)), profile("通用港口"))

    assert step.action is not None
    assert step.action.target == "btn_base_build"
    assert step.action.page == PAGE_BASE_MAIN
    assert step.expect is not None and step.expect.page == PAGE_BASE_BUILD


def test_card_click_uses_pixel_coordinates_and_page_gate() -> None:
    # 队列先在基地主界面读到空位，才允许去建设页点卡片
    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW)
    state = merge(state, base_build(cards=(card("通用港口", cx=333, cy=777),)), now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.action is not None
    assert step.action.page == PAGE_BASE_BUILD
    assert step.action.point == (333, 777)
    assert step.action.allow_unknown_page is False
    assert step.expect is not None and step.expect.page == PAGE_BUILDING_DETAIL
    assert step.visit is not None and step.visit.card.name == "通用港口"


def test_unknown_card_is_never_clicked() -> None:
    """名单外的卡片一律不点（横幅/按钮文字误读成建筑的历史踩点）。"""
    obs = base_build(cards=(card("参与寻宝加速基地升级"),))

    step = step_of(obs, profile("通用港口"), known_must())

    assert step.action is not None
    assert step.action.point is None
    assert step.action.target == "back"


def test_lost_page_taps_home_corner_only() -> None:
    step = step_of(Observation(page=PAGE_UNKNOWN), profile("通用港口"))

    assert step.goal == "recover_unknown"
    assert step.action is not None
    assert step.action.allow_unknown_page is True
    assert step.action.target == ""


def test_star_map_goes_home_from_the_same_corner() -> None:
    step = step_of(Observation(page=PAGE_STAR_MAP), profile("通用港口"))

    assert step.action is not None and step.action.allow_unknown_page is True


def test_expand_drags_the_badge_then_clicks_the_number_area() -> None:
    """徽章要先拖起来，再点原来那块数字区，面板才开（真机实测：只拖不开）。"""
    prof = profile("通用港口")

    drag_step = next_step(merge(WorldState(), base_build(), now=NOW), prof, now=NOW)
    click_step = next_step(
        merge(WorldState(expand_attempt=True), base_build(), now=NOW), prof, now=NOW
    )
    ready = next_step(
        merge(
            WorldState(expand_attempt=True, queue=(2, 2)),
            base_build(modal=MODAL_EXPAND, expand_conditions="通用港口 4/4", expand_submit=_on()),
            now=NOW,
        ),
        prof,
        now=NOW,
    )

    assert drag_step.action is not None and drag_step.action.kind == "drag"
    assert drag_step.action.target == "expand_drag"
    assert click_step.action is not None and click_step.action.kind == "click"
    assert click_step.action.target == "expand_badge"
    assert ready.action is not None and ready.action.target == "expand_submit"
    assert ready.dirty_queue is True


def test_failed_badge_click_counts_a_miss_and_drags_again() -> None:
    """拖完点了还是没开：记一次失败、消掉"拖过了"，下一轮重新拖一遍。"""
    prof = profile("通用港口")
    dragged = merge(WorldState(), base_build(), now=NOW)
    clicked = apply_step(dragged, next_step(dragged, prof, now=NOW), now=NOW)
    assert clicked.expand_attempt is True

    after = apply_step(clicked, next_step(clicked, prof, now=NOW), now=NOW)
    seen = merge(after, base_build(), now=NOW)

    assert seen.expand_misses == 1
    assert seen.expand_attempt is False
    step = next_step(seen, prof, now=NOW)
    assert step.action is not None and step.action.target == "expand_drag"


def test_expand_closes_panel_when_conditions_are_not_met() -> None:
    prof = profile("通用港口")
    obs = base_build(modal=MODAL_EXPAND, expand_conditions="通用港口 1/4", expand_submit=_off())
    state = merge(WorldState(expand_attempt=True, queue=(2, 2)), obs, now=NOW)

    step = next_step(state, prof, now=NOW)

    assert step.action is not None and step.action.target == "expand_modal_close"
    assert step.expand_attempt is False
    assert step.expand_checked is True
    assert "通用港口 1/4" in step.reason


def test_expand_gives_up_after_repeated_misses() -> None:
    prof = profile("通用港口")
    state = WorldState(expand_attempt=True, expand_misses=EXPAND_MAX_MISSES, queue=(2, 2))

    step = next_step(merge(state, base_build(), now=NOW), prof, now=NOW)

    assert step.action is not None and step.action.target == "back"
    assert step.error == "扩建面板打不开"
    assert step.expand_attempt is False


def test_idle_on_build_page_goes_home_instead_of_loitering() -> None:
    """队列满、刚巡检过、刚看过扩建：回基地主界面待机，不在建设页乱点。"""
    obs = base_build(cards=(card("通用港口"),))
    state = merge(WorldState(queue=(2, 2), enhance_swept=True, expand_checked_at=NOW), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal == "idle_wait"
    assert step.action is not None and step.action.target == "back"
    assert step.action.point is None


def test_idle_at_home_waits_by_timer_not_by_sleep() -> None:
    from types import SimpleNamespace

    timers = (SimpleNamespace(kind="build", seconds=1800, owner="通用港口", raw="00:30:00"),)
    obs = base_main(queue=(2, 2), timers=timers)
    state = merge(WorldState(enhance_swept=True, expand_checked_at=NOW), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW, rng=random.Random(1))

    assert step.goal == "idle_wait"
    assert step.action is None
    # 剩余 30 分钟 → 想睡 1785 秒，但被 BUILD_MAX_S=900 压住（防 OCR 读错把机器人挂死），
    # 再叠 ±5% 抖动
    assert step.wait_s is not None and 800 <= step.wait_s <= 950


def test_queue_unreadable_twice_waits_then_backs_off() -> None:
    state = WorldState(page=PAGE_BASE_MAIN, queue=None, queue_misses=QUEUE_MISS_LIMIT - 1)
    state = merge(state, base_main(queue=None), now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.action is None
    assert step.wait_s == pytest.approx(BACKOFF_MIN_S)
    assert "读不出" in step.reason


# ---------------------------------------------------------------- 记账


def test_apply_step_records_the_picked_card_as_the_visit() -> None:
    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW)
    state = merge(state, base_build(cards=(card("通用港口"),)), now=NOW)
    step = next_step(state, profile("通用港口"), now=NOW)

    after = apply_step(state, step, now=NOW)

    assert after.visit is not None and after.visit.card.name == "通用港口"
    assert after.last_error is None


def test_apply_step_records_dirty_queue_and_sweep() -> None:
    from ilafk.agent.step import Step

    after = apply_step(WorldState(), Step(goal="fill_queue", dirty_queue=True, swept=True), now=NOW)

    assert after.queue_stale is True
    assert after.enhance_swept is True


def test_expand_is_rechecked_only_after_the_interval() -> None:
    """隔一个小时才再去看扩建面板：否则队列满时每轮都在开面板、关面板。"""
    state = merge(WorldState(), base_main(queue=(2, 2)), now=NOW)
    just_checked = state.copy(expand_checked_at=NOW - EXPAND_RECHECK_S + 1)
    long_ago = state.copy(expand_checked_at=NOW - EXPAND_RECHECK_S - 1)

    assert next_step(just_checked, profile("通用港口"), now=NOW).goal != "expand_base"
    assert next_step(long_ago, profile("通用港口"), now=NOW).goal == "expand_base"


def _on():
    from ilafk.ui.observation import ButtonState

    return ButtonState(present=True, enabled=True, text="扩建")


def _off():
    from ilafk.ui.observation import ButtonState

    return ButtonState(present=False, enabled=False)


def test_fill_queue_skips_card_that_is_upgrading() -> None:
    """整链路：卡片行读到的倒计时（CardRow → Card）必须真的影响选卡结果。

    只改数据结构、忘了 `engine._as_card` 透传，这条会失败——真机上那才是
    "测试全绿、功能没接上"的地方。
    """
    from ilafk.core.uimap import CardRow

    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW)
    obs = base_build(
        cards=(
            CardRow(name="通用港口4", cx=980, cy=1280, cur=2, total=4, remaining_s=3599),
            CardRow(name="仓库扩展", cx=1600, cy=1365, cur=2, total=4),
        )
    )

    step = step_of(obs, profile("通用港口4", "仓库扩展"), state)

    assert step.goal == "fill_queue"
    assert step.action is not None
    assert step.action.point == (1600, 1365)


def test_fill_queue_goes_back_when_every_card_is_upgrading() -> None:
    """全在升级：回基地主界面待机，一张都不点。"""
    from ilafk.core.uimap import CardRow

    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW)
    obs = base_build(
        cards=(CardRow(name="通用港口4", cx=980, cy=1280, cur=2, total=4, remaining_s=3599),)
    )

    step = step_of(obs, profile("通用港口4"), state)

    assert step.action is not None
    assert step.action.target == "back"
    assert step.action.point is None
