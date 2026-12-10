"""把倒计时换算成"下次什么时候醒"（纯函数：不等待、不抓帧、不点鼠标）。

规则见 `00-conventions.md` §7.4：

    建筑  延迟 = clamp(剩余 - 15, 20, 900) 秒
    扩建  延迟 = clamp(剩余 - 60, 60, 1800) 秒
    两者都有取更早的那个；一个都读不到才退回 60 秒轮询。

clamp 不是业务规则，是防止 OCR 把"1 分钟"读成"10 小时"把机器人挂死。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

BUILD_MARGIN_S = 15
BUILD_MIN_S = 20
BUILD_MAX_S = 900
EXPAND_MARGIN_S = 60
EXPAND_MIN_S = 60
EXPAND_MAX_S = 1800

# 一个计时都读不到时的兜底轮询间隔
FALLBACK_S = 60
# 抖动幅度：防止每次都在整秒醒来，看起来像脚本
JITTER = 0.05
# 抖动之后仍然不许小于这个值，避免忙循环
MIN_DELAY_S = 1.0

# 同一时刻到期时的先后：建筑先，扩建后
_PRIORITY = {"build": 0, "expand": 1}


class TimerLike(Protocol):
    """只要求这两个字段。

    故意不 import `core.uimap.Timer`：那个模块会把 cv2 / 模板匹配拖进决策层，
    而决策层必须能在没有画面、没有 OpenCV 的环境里跑单测。
    """

    kind: str
    seconds: int | None


@dataclass(frozen=True)
class WakePlan:
    """下次醒来：`at` 是绝对单调时钟，`delay_s` 是相对秒数（便于打日志）。"""

    at: float
    delay_s: float
    reason: str
    detail: str


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _describe(timer: TimerLike, delay: float) -> str:
    owner = getattr(timer, "owner", None)
    raw = getattr(timer, "raw", "") or ""
    if owner:
        who = str(owner)
    elif timer.kind == "expand":
        who = "扩建"
    else:
        who = "建筑"
    if raw:
        return f"{who} 剩 {raw}，{delay:.0f} 秒后查"
    return f"{who}，{delay:.0f} 秒后查"


def plan_wake(timers: Sequence[TimerLike], now: float, *, rng: random.Random | None = None) -> WakePlan:
    """算出下一次观测的时间点。

    `timers` 里 `seconds is None` 的条目是"读到了但解析失败"，直接跳过——
    它们不能参与最早期望，否则会把一次 OCR 失败当成"马上到点"。
    """
    generator = rng if rng is not None else random.Random()
    best: tuple[float, int, str, str] | None = None

    for timer in timers:
        kind = getattr(timer, "kind", "")
        seconds = getattr(timer, "seconds", None)
        if seconds is None or seconds < 0:
            continue
        if kind == "build":
            delay = _clamp(float(seconds) - BUILD_MARGIN_S, BUILD_MIN_S, BUILD_MAX_S)
        elif kind == "expand":
            delay = _clamp(float(seconds) - EXPAND_MARGIN_S, EXPAND_MIN_S, EXPAND_MAX_S)
        else:
            continue
        candidate = (delay, _PRIORITY[kind], kind, _describe(timer, delay))
        if best is None or candidate[:2] < best[:2]:
            best = candidate

    if best is None:
        return WakePlan(
            at=now + FALLBACK_S,
            delay_s=float(FALLBACK_S),
            reason="fallback",
            detail="没有可读的倒计时，60 秒后重看",
        )

    delay, _, reason, detail = best
    delay = max(MIN_DELAY_S, delay * (1.0 + generator.uniform(-JITTER, JITTER)))
    return WakePlan(at=now + delay, delay_s=delay, reason=reason, detail=detail)
