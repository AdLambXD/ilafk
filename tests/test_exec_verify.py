"""`exec/verify.py`：一次快照的判定 + 多看一眼的等待（全是假时钟，不真睡）。

`grab` 在这里只是"再要一帧"的钩子：假观察者自带观测序列，不需要真帧。
"""

from __future__ import annotations

from ilafk.exec.actions import Expect
from ilafk.exec.verify import matches, wait_for
from ilafk.ui.observation import ButtonState, Observation


class FakeClock:
    """假时间：`sleep` 只把表往前推，`clock` 读它，所以毫秒内跑完。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


class FakeObserver:
    """依次吐出预设观测；序列用完后一直重复最后一帧。"""

    def __init__(self, *observations: Observation) -> None:
        self.queued = list(observations)
        self.calls = 0

    def observe(self, frame) -> Observation:
        self.calls += 1
        if len(self.queued) > 1:
            return self.queued.pop(0)
        return self.queued[0]


def grab():
    return "frame"


def make_obs(**kwargs) -> Observation:
    return Observation(**kwargs)


# ---------------------------------------------------------------- matches


def test_matches_page_hit_and_miss() -> None:
    obs = make_obs(page="base_build")
    ok, reason = matches(obs, Expect(page="base_build"))
    assert ok is True and "base_build" in reason

    ok, reason = matches(obs, Expect(page="star_map"))
    assert ok is False and "star_map" in reason


def test_matches_text_from_texts_and_notes() -> None:
    obs = make_obs(texts={"queue": "队列 1/2"}, notes=["倒计时读了 0:05"])
    ok, reason = matches(obs, Expect(text="1/2"))
    assert ok is True and "1/2" in reason
    # notes 里的解释也算"看到了"，journal 靠它解释为什么这一轮没动
    ok, _ = matches(obs, Expect(text="0:05"))
    assert ok is True
    ok, reason = matches(obs, Expect(text="3/3"))
    assert ok is False and "3/3" in reason


def test_matches_gone_requires_present_false() -> None:
    gone = make_obs(buttons={"expand_modal": ButtonState(present=False)})  # 显式读到"没有"
    absent = make_obs()  # 压根没出现在 buttons 里，同样算消失
    there = make_obs(buttons={"expand_modal": ButtonState(present=True, enabled=True)})

    assert matches(gone, Expect(gone="expand_modal"))[0] is True
    assert matches(absent, Expect(gone="expand_modal"))[0] is True
    ok, reason = matches(there, Expect(gone="expand_modal"))
    assert ok is False and "还在" in reason


def test_matches_all_three_items_must_hold() -> None:
    obs = make_obs(
        page="onekey_panel",
        texts={"title": "一键升级"},
        buttons={"anchor_base_first": ButtonState(present=False)},
    )
    expect = Expect(page="onekey_panel", text="一键", gone="anchor_base_first")
    ok, reason = matches(obs, expect)
    assert ok is True
    assert "页面=onekey_panel" in reason and "文字=一键" in reason and "消失=" in reason


def test_matches_empty_expect_is_satisfied() -> None:
    ok, reason = matches(Observation(), Expect())
    assert ok is True and reason == "没有期望"


# ---------------------------------------------------------------- wait_for


def test_wait_for_returns_on_first_match_without_sleeping() -> None:
    clock = FakeClock()
    observer = FakeObserver(Observation(page="base_build"))
    seen, reason = wait_for(
        observer, grab, Expect(page="base_build"), sleep=clock.sleep, clock=clock.clock
    )
    assert seen is not None and seen.page == "base_build"
    assert "base_build" in reason
    assert clock.sleeps == [] and observer.calls == 1


def test_wait_for_polls_until_expect_appears() -> None:
    clock = FakeClock()
    observer = FakeObserver(
        Observation(page="base_build"),
        Observation(page="base_build"),
        Observation(page="base_build", texts={"panel": "扩建"}),
    )
    seen, reason = wait_for(
        observer,
        grab,
        Expect(text="扩建", timeout_s=2.0),
        sleep=clock.sleep,
        clock=clock.clock,
        poll_s=0.25,
    )
    assert seen is not None and seen.texts["panel"] == "扩建"
    assert "扩建" in reason
    # 先失败两次再成功：正好等了两次 0.25 秒，没有真睡
    assert clock.sleeps == [0.25, 0.25]
    assert observer.calls == 3


def test_wait_for_times_out_with_none_and_bounded_time() -> None:
    clock = FakeClock()
    observer = FakeObserver(Observation(page="base_build"))
    seen, reason = wait_for(
        observer,
        grab,
        Expect(page="star_map", timeout_s=1.0),
        sleep=clock.sleep,
        clock=clock.clock,
        poll_s=0.25,
    )
    assert seen is None
    assert reason.startswith("超时") and "star_map" in reason
    # 假时间只走到超时那一刻，没有超睡
    assert clock.now == 1.0
    assert observer.calls == 5  # t=0 / .25 / .5 / .75 / 1.0 各看一次


def test_wait_for_zero_timeout_still_looks_once() -> None:
    clock = FakeClock()
    observer = FakeObserver(Observation(page="base_build"))
    seen, reason = wait_for(
        observer, grab, Expect(page="base_build", timeout_s=0.0), sleep=clock.sleep, clock=clock.clock
    )
    assert seen is not None and observer.calls == 1
    assert clock.sleeps == []

    clock = FakeClock()
    observer = FakeObserver(Observation(page="base_build"))
    seen, reason = wait_for(
        observer, grab, Expect(page="star_map", timeout_s=0.0), sleep=clock.sleep, clock=clock.clock
    )
    assert seen is None and "超时" in reason


def test_modal_expectation_sees_the_panel():
    """浮层期望：点开扩建面板后 `modal` 就是 `expand`（真机上靠它确认点开没有）。"""
    obs = Observation(page="基地建设", modal="expand")

    ok, reason = matches(obs, Expect(modal="expand"))

    assert ok is True and "expand" in reason


def test_modal_expectation_waits_for_a_slow_panel():
    """面板有开启动画：第一帧还没出来时不能当失败，要再看几眼。"""
    clock = FakeClock()
    observer = FakeObserver(
        Observation(page="基地建设"),
        Observation(page="基地建设"),
        Observation(page="基地建设", modal="expand"),
    )

    seen, reason = wait_for(
        observer,
        grab,
        Expect(modal="expand", timeout_s=3.0),
        sleep=clock.sleep,
        clock=clock.clock,
        poll_s=0.25,
    )

    assert seen is not None and seen.modal == "expand"
    assert observer.calls == 3
    assert "expand" in reason
