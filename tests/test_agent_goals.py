"""目标优先级的离线测试。

对着 00-conventions §4 的 tier 表写：tier 越小越先，一次只出一个目标。
"""

from __future__ import annotations

from ilafk.agent.goals import (
    GOAL_ENHANCE,
    GOAL_ENHANCE_SWEEP,
    GOAL_ERROR_BACKOFF,
    GOAL_EXPAND_BASE,
    GOAL_FILL_QUEUE,
    GOAL_IDLE_WAIT,
    GOAL_MUST_BUILD,
    GOAL_RECOVER_UNKNOWN,
    GOAL_SETTLE_PANEL,
    UNKNOWN_FRAMES_LIMIT,
    WorldView,
    pick_goal,
)


def test_unknown_page_recovers() -> None:
    goal = pick_goal(WorldView(page="unknown"))
    assert goal.name == GOAL_RECOVER_UNKNOWN
    assert goal.tier == 0


def test_many_unknown_frames_recovers() -> None:
    goal = pick_goal(WorldView(page="base_main", unknown_frames=UNKNOWN_FRAMES_LIMIT))
    assert goal.name == GOAL_RECOVER_UNKNOWN


def test_modal_beats_everything_else() -> None:
    goal = pick_goal(WorldView(page="base_main", modal_open=True, must_build_pending=True, expand_ready=True))
    assert goal.name == GOAL_SETTLE_PANEL
    assert goal.tier == 1


def test_must_build_beats_expand() -> None:
    goal = pick_goal(WorldView(page="base_build", must_build_pending=True, expand_ready=True))
    assert goal.name == GOAL_MUST_BUILD
    assert goal.tier == 2


def test_expand_after_must_build() -> None:
    goal = pick_goal(WorldView(page="base_build", expand_ready=True))
    assert goal.name == GOAL_EXPAND_BASE
    assert goal.tier == 3


def test_enhance_before_filling_queue() -> None:
    goal = pick_goal(WorldView(page="building_detail", enhance_available=True, queue=(0, 2)))
    assert goal.name == GOAL_ENHANCE
    assert goal.tier == 4


def test_queue_with_free_slot_fills_queue() -> None:
    goal = pick_goal(WorldView(page="base_build", queue=(1, 2)))
    assert goal.name == GOAL_FILL_QUEUE
    assert "(1, 2)" in goal.reason or "1/2" in goal.reason


def test_unknown_queue_fills_queue() -> None:
    goal = pick_goal(WorldView(page="base_main", queue=None))
    assert goal.name == GOAL_FILL_QUEUE
    assert "未知" in goal.reason


def test_full_queue_sweeps_enhance_once() -> None:
    goal = pick_goal(WorldView(page="base_main", queue=(2, 2), enhance_swept=False))
    assert goal.name == GOAL_ENHANCE_SWEEP
    assert goal.tier == 6


def test_full_queue_after_sweep_idles() -> None:
    goal = pick_goal(WorldView(page="base_main", queue=(2, 2), enhance_swept=True))
    assert goal.name == GOAL_IDLE_WAIT
    assert goal.tier == 8


def test_error_backs_off_instead_of_idling() -> None:
    goal = pick_goal(WorldView(page="base_main", queue=(2, 2), enhance_swept=True, last_error="点不到按钮"))
    assert goal.name == GOAL_ERROR_BACKOFF
    assert goal.tier == 7
    assert "点不到按钮" in goal.reason
