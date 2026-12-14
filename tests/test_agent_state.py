"""状态合并的规矩：队列只在基地主界面读、会过期、刚建过就不可信。

这些用例只关心 `agent/state.py` 和"队列不可信时引擎怎么走"，
详情页与优先级在 `test_agent_detail.py` / `test_agent_engine.py`。
"""

from __future__ import annotations

from _agent_helpers import NOW, base_build, base_main, card, known_must, profile
from ilafk.agent.cards import MustBuild
from ilafk.agent.engine import QUEUE_TTL_S, apply_step, merge, next_step
from ilafk.agent.state import WorldState, queue_now
from ilafk.ui.observation import PAGE_UNKNOWN, Observation

# ---------------------------------------------------------------- merge


def test_merge_counts_unknown_frames_and_resets_on_known_page() -> None:
    state = WorldState()
    for _ in range(2):
        state = merge(state, Observation(page=PAGE_UNKNOWN), now=NOW)

    assert state.unknown_frames == 2
    assert merge(state, base_main(), now=NOW).unknown_frames == 0


def test_merge_only_takes_queue_from_base_main() -> None:
    """建设页同位置是港区计数（1/4），混用会让机器人以为队列空了。"""
    state = merge(WorldState(), base_main(queue=(2, 2)), now=NOW)
    state = merge(state, base_build(), now=NOW)

    assert state.queue == (2, 2)


def test_merge_parses_conditions_into_must_build() -> None:
    obs = base_build(expand_conditions="主力舰生产线 0/5")
    state = merge(WorldState(), obs, now=NOW)

    assert state.must_build == (MustBuild(name="主力舰生产线", required=5, cur=0),)


def test_merge_drops_visit_when_page_changes() -> None:
    # 先回基地主界面读队列（空位才允许选卡），再进建设页点卡片
    state = merge(known_must(), base_main(queue=(0, 2)), now=NOW)
    state = merge(state, base_build(cards=(card("通用港口"),)), now=NOW)
    step = next_step(state, profile("通用港口"), now=NOW)
    assert step.visit is not None
    state = apply_step(state, step, now=NOW)
    assert state.visit is not None

    state = merge(state, base_main(), now=NOW)

    assert state.visit is None


def test_merge_counts_queue_misses() -> None:
    state = merge(WorldState(), base_main(queue=None), now=NOW)
    state = merge(state, base_main(queue=None), now=NOW)

    assert state.queue_misses == 2
    assert merge(state, base_main(queue=(0, 2)), now=NOW).queue_misses == 0


def test_free_slot_resets_the_enhance_sweep_flag() -> None:
    """空位一出现，这次的空位就是新情况：强化巡检重新算一次。"""
    state = merge(WorldState(enhance_swept=True), base_main(queue=(0, 2)), now=NOW)

    assert state.enhance_swept is False


# ---------------------------------------------------------------- 队列会不会过期


def test_queue_expires_after_ttl() -> None:
    state = merge(WorldState(), base_main(queue=(1, 2)), now=NOW)

    assert queue_now(state, NOW) == (1, 2)
    assert queue_now(state, NOW + QUEUE_TTL_S - 1) == (1, 2)
    assert queue_now(state, NOW + QUEUE_TTL_S + 1) is None


def test_queue_is_untrusted_right_after_we_start_a_build() -> None:
    state = merge(WorldState(), base_main(queue=(1, 2)), now=NOW).copy(queue_stale=True)

    assert queue_now(state, NOW) is None


def test_stale_queue_on_build_page_goes_back_instead_of_picking_a_card() -> None:
    """规则 2 的核心：队列不可信时，一张卡片都不许点。"""
    obs = base_build(cards=(card("通用港口", cx=333, cy=777),))
    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW).copy(queue_stale=True)

    step = next_step(merge(state, obs, now=NOW), profile("通用港口"), now=NOW)

    assert step.action is not None
    assert step.action.point is None  # 没点卡片
    assert step.action.target == "back"


def test_expired_queue_on_build_page_also_goes_back() -> None:
    obs = base_build(cards=(card("通用港口", cx=333, cy=777),))
    state = merge(known_must(), base_main(queue=(1, 2)), now=NOW)

    step = next_step(merge(state, obs, now=NOW), profile("通用港口"), now=NOW + QUEUE_TTL_S + 1)

    assert step.action is not None and step.action.point is None
    assert step.action.target == "back"


def test_full_queue_on_build_page_never_picks_a_card() -> None:
    """队列满在建设页：直接回基地主界面，不选卡、不进详情。"""
    obs = base_build(cards=(card("通用港口", cx=333, cy=777),))
    state = merge(
        known_must().copy(enhance_swept=True, expand_checked_at=NOW),
        base_main(queue=(2, 2)),
        now=NOW,
    )

    step = next_step(merge(state, obs, now=NOW), profile("通用港口"), now=NOW)

    assert step.action is not None
    assert step.action.point is None
    assert step.action.target == "back"

def test_cold_start_on_build_page_reads_conditions_instead_of_bouncing() -> None:
    """真机试跑的来回跑：基地主界面判定该看面板 → 进建设页 → 队列读数过期 →
    判定还不该看 → 回基地重读 → 又该看。冷启动站在建设页上就该顺手把条件读了。"""
    obs = base_build(cards=(card("通用港口", cx=333, cy=777),))
    state = merge(WorldState(), base_main(queue=(1, 2)), now=NOW)
    later = NOW + QUEUE_TTL_S + 1

    step = next_step(merge(state, obs, now=later), profile("通用港口"), now=later)

    assert step.goal == "expand_base"
    assert step.action is not None
    assert step.action.target == "expand_drag"