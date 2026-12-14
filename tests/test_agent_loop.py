"""主循环的验收：一轮只出一步、失败不退场、卡住会退避、影子模式绝不点。

这些是"过夜无人值守"最要紧的几条，所以单独一个文件，用假时钟 + 假执行器
把时序钉死，不碰真窗口、真鼠标。
"""

from __future__ import annotations

import json
import random
import time
from types import SimpleNamespace

from ilafk.agent.cards import MustBuild, Profile, Target
from ilafk.agent.engine import WorldState
from ilafk.agent.loop import (
    REPEAT_LIMIT,
    STUCK_BACKOFF_S,
    JsonlJournal,
    Loop,
)
from ilafk.agent.profile import profile_from_config
from ilafk.agent.state import queue_now
from ilafk.core.state import StateStore
from ilafk.exec.actions import blocked as blocked_result
from ilafk.exec.actions import done
from ilafk.ui.observation import PAGE_BASE_BUILD, PAGE_BASE_MAIN, PAGE_UNKNOWN, Observation

NOW = 500.0


class FakeClock:
    def __init__(self, start: float = NOW) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class FakeObserver:
    """按顺序吐出预设观测，吐完就一直重复最后一条。"""

    def __init__(self, *obs: Observation) -> None:
        self.queue = list(obs)
        self.last = obs[-1] if obs else Observation()

    def observe(self, frame) -> Observation:
        if self.queue:
            self.last = self.queue.pop(0)
        return self.last


class FakeExecutor:
    def __init__(self, *results) -> None:
        self.results = list(results) or [done()]
        self.calls: list = []

    def run(self, action, expect=None, current=None):
        self.calls.append(action)
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


def frame() -> SimpleNamespace:
    return SimpleNamespace(image=object())


def profile(*names: str, allow_unknown: bool = False) -> Profile:
    return Profile(
        order=tuple(Target(name=name, target_level=5) for name in names),
        allow_unknown=allow_unknown,
    )


def base_main(queue=(1, 2)) -> Observation:
    return Observation(page=PAGE_BASE_MAIN, queue=queue, score=0.9)


def make_loop(*obs: Observation, results=(), dry_run: bool = False, journal=None, store=None) -> Loop:
    return Loop(
        grab=frame,
        observer=FakeObserver(*obs),
        executor=FakeExecutor(*results),
        profile=profile("通用港口"),
        journal=journal,
        clock=FakeClock(),
        rng=random.Random(0),
        dry_run=dry_run,
        store=store,
        initial=checked_state(),
    )


def checked_state() -> WorldState:
    """「扩建条件读过、而且都到位」的起始状态。

    冷启动规则：必升清单从没读到过时，第一轮会先去看扩建面板（goal=expand_base）。
    这个文件测的是"一轮一步 / 卡住退避 / 影子不点"，用这个把那一步补上。
    """
    return WorldState(
        must_build=(MustBuild("通用港口", required=5, cur=5),),
        must_seen_at=NOW,
    )


# ---------------------------------------------------------------- 一轮一步


def test_first_tick_observes_and_takes_exactly_one_action() -> None:
    loop = make_loop(base_main(queue=(0, 2)))

    step = loop.tick(NOW)

    assert step is not None and step.goal == "fill_queue"
    assert len(loop.executor.calls) == 1
    assert loop.executor.calls[0].target == "btn_base_build"
    assert loop.rounds == 1


def test_tick_before_due_does_nothing() -> None:
    loop = make_loop(base_main())
    loop.tick(NOW)

    assert loop.tick(NOW + 0.1) is None
    assert len(loop.executor.calls) == 1


def test_after_an_action_the_next_tick_reobserves_instead_of_assuming() -> None:
    """动作之后必须重新观测：不给执行器传"我刚点过所以现在应该在别处"。"""
    seen: list = []

    class Spy(FakeExecutor):
        def run(self, action, expect=None, current=None):
            seen.append(current)
            return done()

    loop = Loop(
        grab=frame,
        observer=FakeObserver(base_main(queue=(0, 2)), base_main(queue=(0, 2))),
        executor=Spy(),
        profile=profile("通用港口"),
        clock=FakeClock(),
        rng=random.Random(0),
    )
    loop.tick(NOW)
    loop.tick(NOW + 1.0)

    assert all(isinstance(item, Observation) for item in seen)
    assert len(seen) == 2


# ---------------------------------------------------------------- 失败


def test_failed_action_records_error_and_keeps_the_loop_alive() -> None:
    loop = make_loop(base_main(queue=(0, 2)), results=(blocked_result("页面不对"),))

    step = loop.tick(NOW)

    assert step is not None and step.error is not None
    assert "页面不对" in step.error
    assert loop.state.last_error == step.error
    assert loop.failures == 1
    # 仍在跑：下一次 tick 会重新观测
    assert loop.tick(NOW + 10.0) is not None


def test_grab_failure_backs_off_without_crashing() -> None:
    loop = Loop(
        grab=lambda: None,
        observer=FakeObserver(base_main()),
        executor=FakeExecutor(),
        profile=profile("通用港口"),
        clock=FakeClock(),
        rng=random.Random(0),
    )

    assert loop.tick(NOW) is None
    assert loop.executor.calls == []
    assert loop.next_at == NOW + 5.0


def test_failure_hook_saves_evidence_and_never_breaks_the_loop() -> None:
    saved: list = []

    def hook(frame_, obs, reason):
        saved.append(reason)
        raise RuntimeError("磁盘满了")

    loop = Loop(
        grab=frame,
        observer=FakeObserver(base_main(queue=(0, 2))),
        executor=FakeExecutor(blocked_result("点不动")),
        profile=profile("通用港口"),
        clock=FakeClock(),
        rng=random.Random(0),
        on_failure=hook,
    )

    loop.tick(NOW)

    assert saved and "点不动" in saved[0]


# ---------------------------------------------------------------- 卡住


def test_same_action_repeating_forever_triggers_backoff() -> None:
    """模板改版导致坐标永远点不中时，不能 5 次/秒地一直点下去。"""
    loop = make_loop(*[base_main(queue=(0, 2))] * (REPEAT_LIMIT + 2))

    for i in range(REPEAT_LIMIT):
        loop.tick(NOW + i * 10.0)
    step = loop.tick(NOW + REPEAT_LIMIT * 10.0)

    assert step is not None
    assert loop.state.last_error == "动作没有进展，卡住了"
    assert loop.next_at == NOW + REPEAT_LIMIT * 10.0 + STUCK_BACKOFF_S


def test_two_actions_alternating_also_counts_as_stuck() -> None:
    """「点卡片 → 详情 → 退回卡片」这种来回切，只看上一轮永远数不到 5 次。"""
    build = Observation(page=PAGE_BASE_BUILD, score=0.9)
    loop = make_loop(*[base_main(queue=(0, 2)), build] * (REPEAT_LIMIT + 2))

    # 第 1、3、5、7、9、11 轮是同一个动作；第 11 轮才数到 6 次
    for i in range(2 * REPEAT_LIMIT):
        loop.tick(NOW + i * 10.0)
    loop.tick(NOW + 2 * REPEAT_LIMIT * 10.0)

    assert loop.state.last_error == "动作没有进展，卡住了"
    assert loop.next_at == NOW + 2 * REPEAT_LIMIT * 10.0 + STUCK_BACKOFF_S


def test_backoff_resets_after_the_page_changes() -> None:
    """卡住退避之后，页面终于变了就恢复正常节奏（不是永久锁死）。"""
    loop = make_loop(
        *[base_main(queue=(0, 2))] * (REPEAT_LIMIT + 1),
        Observation(page=PAGE_UNKNOWN),
    )
    for i in range(REPEAT_LIMIT + 1):
        loop.tick(NOW + i * 10.0)
    assert loop.state.last_error == "动作没有进展，卡住了"

    loop.tick(NOW + 600.0)

    assert loop.state.last_error is None


# ---------------------------------------------------------------- 影子


def test_dry_run_never_calls_the_executor() -> None:
    loop = make_loop(base_main(queue=(0, 2)), dry_run=True)

    step = loop.tick(NOW)

    assert step is not None and step.action is not None
    assert loop.executor.calls == []


def test_dry_run_still_schedules_next_round() -> None:
    loop = make_loop(base_main(queue=(0, 2)), dry_run=True)

    loop.tick(NOW)

    assert loop.next_at > NOW


# ---------------------------------------------------------------- journal


def test_journal_line_answers_where_what_and_when(tmp_path) -> None:
    path = tmp_path / "journal.jsonl"
    loop = make_loop(base_main(queue=(2, 2)), journal=JsonlJournal(path))

    loop.tick(NOW)

    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record["page"] == PAGE_BASE_MAIN
    assert record["queue"] == "2/2"
    assert record["goal"]
    assert record["why"]
    assert record["next_check_s"] >= 0


def test_journal_write_failure_does_not_raise(tmp_path) -> None:
    class Boom:
        def write(self, record):
            raise OSError("只读磁盘")

    loop = make_loop(base_main(queue=(2, 2)), journal=Boom())

    assert loop.tick(NOW) is not None


def test_blank_frame_is_recorded_as_blank(tmp_path) -> None:
    path = tmp_path / "journal.jsonl"
    loop = make_loop(Observation(page=PAGE_UNKNOWN, blank=True), journal=JsonlJournal(path))

    loop.tick(NOW)

    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record["blank"] is True
    assert record["page"] == PAGE_UNKNOWN


# ---------------------------------------------------------------- 配置换算


def test_profile_from_config_maps_level_zero_to_none() -> None:
    data = {
        "active": "速本",
        "profiles": {
            "速本": {
                "allow_unknown": False,
                "build_order": [
                    {"name": "通用港口3", "target_level": 4},
                    {"name": "居住区", "target_level": 0, "enhance": False},
                ],
            }
        },
    }

    prof = profile_from_config(data)

    assert [item.name for item in prof.order] == ["通用港口3", "居住区"]
    assert prof.order[0].target_level == 4
    assert prof.order[1].target_level is None  # 0 = 到满级为止
    assert prof.order[1].enhance is False


def test_profile_from_config_with_broken_config_means_click_nothing() -> None:
    assert profile_from_config(None).order == ()
    assert profile_from_config({"active": "没有这个方案", "profiles": {}}).order == ()


def test_profile_from_config_reads_priority_level() -> None:
    """手写的 priority_level / must_level 进 `Target`；没写或 0 = 没有要求。"""
    data = {
        "active": "速本",
        "profiles": {
            "速本": {
                "build_order": [
                    {"name": "通用港口4", "target_level": 4, "must_level": 4},
                    {"name": "仓库扩展", "target_level": 4, "priority_level": 4},
                    {"name": "仓库扩展2", "target_level": 4, "must_level": 0, "priority_level": 0},
                    {"name": "仓库", "target_level": 3},
                ]
            }
        },
    }

    prof = profile_from_config(data)

    assert prof.order[0].must_level == 4 and prof.order[0].priority_level is None
    assert prof.order[1].priority_level == 4 and prof.order[1].must_level is None
    assert prof.order[2].must_level is None and prof.order[2].priority_level is None
    assert prof.order[3].must_level is None and prof.order[3].priority_level is None


# ---------------------------------------------------------------- 长期记忆：队列读数
# 进程重启后不该再跑一趟基地主界面才知道队列几格。存的是墙上时间，重启放了
# 半小时就自然过期（宁可重读，也不拿半小时前的空位去点卡片）。


def test_queue_is_remembered_across_restart(tmp_path) -> None:
    path = tmp_path / "state.json"
    first = make_loop(base_main(queue=(1, 2)), store=StateStore(path))
    first.tick(NOW)
    assert StateStore(path).get("queue_used") == 1
    assert StateStore(path).get("queue_total") == 2

    second = make_loop(Observation(), store=StateStore(path))

    assert second.state.queue == (1, 2)
    assert queue_now(second.state, second.clock()) == (1, 2)


def test_expired_queue_memory_is_ignored(tmp_path) -> None:
    path = tmp_path / "state.json"
    store = StateStore(path)
    store.update(
        {"queue_used": 0, "queue_total": 2, "queue_expire_wall": time.time() - 5},
        flush=True,
    )

    loop = make_loop(Observation(), store=StateStore(path))

    assert loop.state.queue is None
    assert queue_now(loop.state, loop.clock()) is None


def test_without_store_nothing_is_remembered(tmp_path) -> None:
    """不传 store：行为和以前完全一样（单测/影子跑不想写用户的 state.json）。"""
    loop = make_loop(base_main(queue=(1, 2)))
    loop.tick(NOW)

    assert loop.state.queue == (1, 2)
    assert loop.store is None
    assert make_loop(Observation()).state.queue is None


def test_store_write_failure_does_not_break_the_loop() -> None:
    class BrokenStore:
        def get(self, key, default=None):
            return default

        def update(self, values, flush: bool = False) -> None:
            raise OSError("disk full")

    loop = make_loop(base_main(queue=(1, 2)), store=BrokenStore())

    assert loop.tick(NOW) is not None
    assert loop.rounds == 1


# ---------------------------------------------------------------- 长期记忆：必升清单


def test_must_build_is_remembered_across_restart(tmp_path) -> None:
    """扩建条件读过一次就记住（名字 + 需要等级）：重启后 tier 0 立刻能用。"""
    path = tmp_path / "state.json"
    obs = Observation(page=PAGE_BASE_BUILD, score=0.9)
    obs.texts["expand_conditions"] = "主力舰生产线 1/3 | 通用港口3 2/4"

    first = make_loop(obs, store=StateStore(path))
    first.tick(NOW)

    saved = StateStore(path).get("must_build")
    assert [item["name"] for item in saved] == ["主力舰生产线", "通用港口3"]
    assert [item["required"] for item in saved] == [3, 4]

    second = make_loop(Observation(), store=StateStore(path))

    assert [item.name for item in second.state.must_build] == ["主力舰生产线", "通用港口3"]
    assert second.state.must_seen_at is not None


def test_broken_must_memory_is_ignored(tmp_path) -> None:
    """状态文件里那几行坏了就当没读过：不许带着半条清单去升楼。"""
    path = tmp_path / "state.json"
    store = StateStore(path)
    store.update(
        {"must_build": [{"name": "主力舰生产线"}, {"required": 3}], "must_seen_wall": time.time()},
        flush=True,
    )

    loop = Loop(
        grab=frame,
        observer=FakeObserver(Observation()),
        executor=FakeExecutor(),
        profile=profile("通用港口"),
        clock=FakeClock(),
        rng=random.Random(0),
        store=StateStore(path),
    )

    assert loop.state.must_build == ()
