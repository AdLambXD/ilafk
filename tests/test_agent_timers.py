"""倒计时 → 醒来时间的离线测试。

这些数字决定"机器人会不会睡过头或空转"，所以对着 00-conventions §7.4 逐条测。
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from ilafk.agent.timers import (
    BUILD_MAX_S,
    BUILD_MIN_S,
    EXPAND_MAX_S,
    EXPAND_MIN_S,
    FALLBACK_S,
    JITTER,
    plan_wake,
)


@dataclass(frozen=True)
class FakeTimer:
    kind: str
    seconds: int | None
    owner: str | None = None
    raw: str = ""


class NoJitter:
    """把抖动固定成 0，方便断言精确秒数。"""

    def uniform(self, low: float, high: float) -> float:
        return 0.0


NO_JITTER = NoJitter()


def _delay(timers, now: float = 1000.0):
    return plan_wake(timers, now, rng=NO_JITTER)


def test_two_builds_take_earliest() -> None:
    # 4153 秒已经超过 15 分钟上限（会被夹到 900），所以这里用小一点的数字测"取最早"
    plan = _delay([FakeTimer("build", 444, "通用港口4"), FakeTimer("build", 415, "仓库扩展")])
    assert plan.delay_s == 415 - 15
    assert plan.reason == "build"
    assert "仓库扩展" in plan.detail


def test_long_build_rechecks_every_fifteen_minutes() -> None:
    plan = _delay([FakeTimer("build", 4446, "通用港口4"), FakeTimer("build", 4153, "仓库扩展")])
    assert plan.delay_s == BUILD_MAX_S


def test_expand_only() -> None:
    plan = _delay([FakeTimer("expand", 600)])
    assert plan.delay_s == 600 - 60
    assert plan.reason == "expand"


def test_build_lower_bound() -> None:
    assert _delay([FakeTimer("build", 5)]).delay_s == BUILD_MIN_S


def test_build_upper_bound() -> None:
    assert _delay([FakeTimer("build", 10 * 3600)]).delay_s == BUILD_MAX_S


def test_expand_bounds() -> None:
    assert _delay([FakeTimer("expand", 5)]).delay_s == EXPAND_MIN_S
    assert _delay([FakeTimer("expand", 5 * 3600)]).delay_s == EXPAND_MAX_S


def test_build_earlier_than_expand() -> None:
    plan = _delay([FakeTimer("build", 180), FakeTimer("expand", 2400)])
    assert plan.reason == "build"
    assert plan.delay_s == 180 - 15


def test_expand_earlier_than_build() -> None:
    plan = _delay([FakeTimer("build", 2400), FakeTimer("expand", 180)])
    assert plan.reason == "expand"
    assert plan.delay_s == 180 - 60


def test_no_timers_falls_back() -> None:
    plan = _delay([])
    assert plan.delay_s == FALLBACK_S
    assert plan.reason == "fallback"


def test_none_seconds_ignored() -> None:
    plan = _delay([FakeTimer("build", None, "通用港口4")])
    assert plan.reason == "fallback"
    assert plan.delay_s == FALLBACK_S


def test_expired_timer_uses_lower_bound() -> None:
    assert _delay([FakeTimer("build", 0)]).delay_s == BUILD_MIN_S


def test_jitter_stays_within_five_percent() -> None:
    timer = FakeTimer("build", 615)  # 名义 600
    nominal = 615 - 15
    for seed in range(20):
        plan = plan_wake([timer], 1000.0, rng=random.Random(seed))
        assert abs(plan.delay_s - nominal) <= nominal * JITTER + 1e-6


def test_at_is_now_plus_delay() -> None:
    now = 12345.0
    plan = plan_wake([FakeTimer("build", 300)], now, rng=NO_JITTER)
    assert plan.at - now == plan.delay_s


def test_unknown_kind_ignored() -> None:
    plan = _delay([FakeTimer("foo", 100)])
    assert plan.reason == "fallback"


def test_negative_seconds_ignored() -> None:
    plan = _delay([FakeTimer("build", -5)])
    assert plan.reason == "fallback"
