"""拟人化鼠标轨迹与节奏生成。

目标不是"随机抖动"，而是复现真人运动学特征：
  - 三次贝塞尔弧度（不走直线）
  - 最小 jerk（五次多项式）速度曲线：慢起、快中、慢收
  - Fitts 定律决定总时长：距离越远越久
  - 生理性震颤叠加
  - 偶发过冲 + 回拉修正
  - 会话疲劳带来的整体变慢
"""

from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class HumanProfile:
    name: str = "normal"
    speed: float = 1.0
    bezier_bow: tuple[float, float] = (0.10, 0.40)
    tremor_px: float = 0.8
    tremor_hz: float = 9.0
    overshoot_prob: float = 0.12
    overshoot_px: tuple[int, int] = (2, 6)
    click_hold_ms: tuple[int, int] = (60, 140)
    reaction_ms: tuple[int, int] = (180, 420)
    pause_prob: float = 0.15
    micro_move_s: tuple[float, float] = (20.0, 90.0)
    fatigue_per_hour: float = 0.08

    @classmethod
    def from_dict(cls, name: str, data: dict) -> HumanProfile:
        def pair(key, default):
            value = data.get(key, default)
            return (float(value[0]), float(value[1]))

        return cls(
            name=name,
            speed=float(data.get("speed", 1.0)),
            bezier_bow=pair("bezier_bow", (0.10, 0.40)),
            tremor_px=float(data.get("tremor_px", 0.8)),
            tremor_hz=float(data.get("tremor_hz", 9.0)),
            overshoot_prob=float(data.get("overshoot_prob", 0.12)),
            overshoot_px=(
                int(data.get("overshoot_px", (2, 6))[0]),
                int(data.get("overshoot_px", (2, 6))[1]),
            ),
            click_hold_ms=(
                int(data.get("click_hold_ms", (60, 140))[0]),
                int(data.get("click_hold_ms", (60, 140))[1]),
            ),
            reaction_ms=(
                int(data.get("reaction_ms", (180, 420))[0]),
                int(data.get("reaction_ms", (180, 420))[1]),
            ),
            pause_prob=float(data.get("pause_prob", 0.15)),
            micro_move_s=pair("micro_move_s", (20.0, 90.0)),
            fatigue_per_hour=float(data.get("fatigue_per_hour", 0.08)),
        )


@dataclass
class MovePlan:
    points: list[tuple[float, float, float]] = field(default_factory=list)  # x, y, 停留秒
    duration: float = 0.0

    @property
    def distance(self) -> float:
        if len(self.points) < 2:
            return 0.0
        total = 0.0
        for (x1, y1, _), (x2, y2, _) in itertools.pairwise(self.points):
            total += math.hypot(x2 - x1, y2 - y1)
        return total


def min_jerk(t: float) -> float:
    """五次多项式：d/dt 两端加速度为 0，最像人手臂。"""
    t = max(0.0, min(1.0, t))
    return 10 * t**3 - 15 * t**4 + 6 * t**5


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _bezier(p0, p1, p2, p3, u: float) -> tuple[float, float]:
    v = 1.0 - u
    x = v**3 * p0[0] + 3 * v**2 * u * p1[0] + 3 * v * u**2 * p2[0] + u**3 * p3[0]
    y = v**3 * p0[1] + 3 * v**2 * u * p1[1] + 3 * v * u**2 * p2[1] + u**3 * p3[1]
    return x, y


class Humanizer:
    def __init__(self, profile: HumanProfile, rng: random.Random | None = None) -> None:
        self.profile = profile
        self.rng = rng or random.Random()
        self._session_start = time.monotonic()

    # ---------------- 节奏 ----------------
    def fatigue(self) -> float:
        hours = (time.monotonic() - self._session_start) / 3600.0
        return max(0.6, 1.0 - self.profile.fatigue_per_hour * hours)

    def reaction(self) -> float:
        lo, hi = self.profile.reaction_ms
        # 对数正态更接近真人分布
        mu = math.log(max(1.0, (lo + hi) / 2.0))
        sigma = 0.22
        value = self.rng.lognormvariate(mu, sigma) / 1000.0
        return _clamp(value, lo / 1000.0 * 0.7, hi / 1000.0 * 1.4)

    def click_hold(self) -> float:
        lo, hi = self.profile.click_hold_ms
        mu = math.log(max(1.0, (lo + hi) / 2.0))
        value = self.rng.lognormvariate(mu, 0.2) / 1000.0
        return _clamp(value, lo / 1000.0 * 0.8, hi / 1000.0 * 1.3)

    def should_pause(self) -> bool:
        return self.rng.random() < self.profile.pause_prob

    def pause_seconds(self) -> float:
        # 大部分是 1~4 秒，偶尔 10 秒左右
        if self.rng.random() < 0.12:
            return self.rng.uniform(6.0, 14.0)
        return self.rng.uniform(1.0, 4.0)

    def micro_move_interval(self) -> float:
        lo, hi = self.profile.micro_move_s
        return self.rng.uniform(lo, hi)

    def micro_offset(self, radius: float = 2.5) -> tuple[float, float]:
        angle = self.rng.uniform(0, math.tau)
        dist = self.rng.uniform(0.3, radius)
        return math.cos(angle) * dist, math.sin(angle) * dist

    # ---------------- 轨迹 ----------------
    def _duration(self, distance: float) -> float:
        """Fitts 定律：T = a + b * log2(D/W + 1)，W 取 20px。"""
        speed = max(0.2, self.profile.speed * self.fatigue())
        base = 0.08 + 0.12 * math.log2(distance / 20.0 + 1.0)
        return _clamp(base / speed, 0.12, 1.6)

    def plan_move(self, start: tuple[float, float], end: tuple[float, float]) -> MovePlan:
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        distance = math.hypot(dx, dy)
        if distance < 1.0:
            return MovePlan(points=[(float(end[0]), float(end[1]), 0.0)], duration=0.0)

        duration = self._duration(distance)
        plan = MovePlan(duration=duration)

        # 过冲：先冲过目标，再短距离回拉
        overshoot = None
        if self.rng.random() < self.profile.overshoot_prob and distance > 80:
            lo, hi = self.profile.overshoot_px
            amount = self.rng.uniform(lo, hi)
            ux, uy = dx / distance, dy / distance
            overshoot = (end[0] + ux * amount, end[1] + uy * amount)

        target = overshoot or end
        plan.points.extend(self._segment(start, target, duration / (2.0 if overshoot else 1.0)))
        if overshoot is not None:
            plan.points.extend(self._segment(overshoot, end, duration * 0.42))

        plan.points[-1] = (float(end[0]), float(end[1]), 0.0)
        return plan

    def _segment(self, start, end, duration: float) -> list[tuple[float, float, float]]:
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        distance = math.hypot(dx, dy)
        if distance < 0.5:
            return [(float(end[0]), float(end[1]), 0.0)]

        lo, hi = self.profile.bezier_bow
        # 垂直方向偏移，正负随机（S 形或 C 形）
        bow1 = self.rng.uniform(lo, hi) * self.rng.choice((-1, 1))
        bow2 = self.rng.uniform(lo, hi) * self.rng.choice((-1, 1))
        if self.rng.random() < 0.25:
            bow2 = -bow2  # 让轨迹出现轻微 S 弯

        px, py = -dy / distance, dx / distance
        c1 = (start[0] + dx * 0.33 + px * bow1 * distance, start[1] + dy * 0.33 + py * bow1 * distance)
        c2 = (start[0] + dx * 0.67 + px * bow2 * distance, start[1] + dy * 0.67 + py * bow2 * distance)

        n = int(_clamp(duration * 120, 14, 80))
        tremor_hz = self.profile.tremor_hz * self.rng.uniform(0.85, 1.15)
        phase = self.rng.uniform(0, math.tau)
        tremor = self.profile.tremor_px

        points: list[tuple[float, float, float]] = []
        prev_t = 0.0
        for i in range(1, n + 1):
            t = i / n
            u = min_jerk(t)
            x, y = _bezier(start, c1, c2, end, u)
            # 震颤：末端收敛到 0，保证落点精度
            decay = (1.0 - u) ** 0.6
            if tremor > 0:
                wobble = math.sin(math.tau * tremor_hz * t + phase) * math.sin(
                    math.tau * tremor_hz * 0.37 * t + phase * 1.7
                )
                x += px * wobble * tremor * decay
                y += py * wobble * tremor * decay
            # 每个采样点的时间片带 ±18% 抖动
            dt = (t - prev_t) * duration * self.rng.uniform(0.82, 1.18)
            prev_t = t
            points.append((x, y, max(0.0, dt)))
        # 修正时间片，使总时长贴合目标
        total = sum(p[2] for p in points)
        if total > 0:
            scale = duration / total
            points = [(x, y, dt * scale) for x, y, dt in points]
        return points


def profile_from_config(human_cfg: dict) -> HumanProfile:
    """从 human.toml 的内容构造 profile。"""
    active = human_cfg.get("active", {}).get("profile", "normal")
    profiles = human_cfg.get("profiles", {})
    fitted = human_cfg.get("fitted", {})
    if fitted.get("enabled") and fitted.get("profile"):
        return HumanProfile.from_dict("fitted", fitted["profile"])
    data = profiles.get(active) or profiles.get("normal") or {}
    return HumanProfile.from_dict(active, data)
