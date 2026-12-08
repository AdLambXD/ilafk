import math

from ilafk.core.humanize import HumanProfile, Humanizer, min_jerk


def test_min_jerk_endpoints():
    assert min_jerk(0) == 0
    assert min_jerk(1) == 1


def test_min_jerk_symmetric_speed():
    # 最小 jerk 速度曲线对称：前半程和后半程位移相等
    assert abs(min_jerk(0.5) - 0.5) < 1e-9
    assert min_jerk(0.25) + min_jerk(0.75) - 1.0 < 1e-9


def test_plan_lands_on_target():
    humanizer = Humanizer(HumanProfile(overshoot_prob=0.0))
    plan = humanizer.plan_move((10, 10), (400, 260))
    x, y, _ = plan.points[-1]
    assert abs(x - 400) < 0.5 and abs(y - 260) < 0.5


def test_plan_duration_reasonable():
    humanizer = Humanizer(HumanProfile())
    plan = humanizer.plan_move((0, 0), (1200, 800))
    assert 0.1 <= plan.duration <= 1.6
    assert len(plan.points) >= 10


def test_plan_is_not_straight():
    """默认参数下大多数轨迹应有弧度（不是直线）。"""
    humanizer = Humanizer(HumanProfile(bezier_bow=(0.15, 0.35), tremor_px=0.0, overshoot_prob=0.0))
    deviations = []
    for _ in range(20):
        plan = humanizer.plan_move((0, 0), (800, 0))
        deviations.append(max(abs(y) for _, y, _ in plan.points))
    assert sum(1 for d in deviations if d > 5) >= 10


def test_click_hold_within_range():
    humanizer = Humanizer(HumanProfile(click_hold_ms=(60, 140)))
    for _ in range(50):
        hold = humanizer.click_hold()
        assert 0.04 <= hold <= 0.2


def test_reaction_within_range():
    humanizer = Humanizer(HumanProfile(reaction_ms=(180, 420)))
    for _ in range(50):
        assert 0.1 <= humanizer.reaction() <= 0.7


def test_fatigue_decreases():
    humanizer = Humanizer(HumanProfile(fatigue_per_hour=0.5))
    base = humanizer.fatigue()
    humanizer._session_start -= 3600  # 模拟会话已过 1 小时
    assert humanizer.fatigue() < base


def test_zero_distance():
    humanizer = Humanizer(HumanProfile())
    plan = humanizer.plan_move((100, 100), (100, 100))
    assert plan.duration == 0.0
    assert plan.points[0][:2] == (100.0, 100.0)
