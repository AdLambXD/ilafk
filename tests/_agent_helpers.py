"""决策层测试共用的造数小工具（不是测试，不收集）。

放在单独模块里是为了让 `test_agent_engine.py`（主循环/优先级）和
`test_agent_detail.py`（详情页规矩）都能用，又不必互相 import 测试文件。
"""

from __future__ import annotations

import random

from ilafk.agent.cards import Card, MustBuild, Profile, Target, select_card
from ilafk.agent.engine import WorldState, merge, next_step
from ilafk.core.uimap import CardRow
from ilafk.ui.observation import (
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    ButtonState,
    Observation,
)

NOW = 1000.0

# 造观测时只有真正的按钮名进 buttons，其余进 texts（`expand_conditions` 是文字！）
BUTTON_NAMES = frozenset(
    {"btn_enhance", "btn_level", "expand_submit", "expand_drag", "expand_modal_close"}
)


def profile(*names: str, allow_unknown: bool = False, enhance: bool = True) -> Profile:
    return Profile(
        order=tuple(Target(name=name, target_level=5, enhance=enhance) for name in names),
        allow_unknown=allow_unknown,
    )


def card(name: str, cur: int | None = 2, total: int | None = 8, cx: int = 400, cy: int = 900) -> CardRow:
    return CardRow(name=name, cx=cx, cy=cy, cur=cur, total=total)


def known_must(
    name: str = "通用港口",
    required: int = 5,
    cur: int | None = 5,
    now: float = NOW,
) -> WorldState:
    """「扩建条件已经读过、而且都到位」的起始状态。

    冷启动规则：必升清单从没读到过时，第一轮会先去看一次扩建面板
    （`goal == "expand_base"`）。想测后面的事（选卡、待机、恢复）的用例用这个
    把"读过面板"这一步补上，别让每个用例都被那一轮带偏。
    """
    return WorldState(
        must_build=(MustBuild(name=name, required=required, cur=cur),),
        must_seen_at=now,
    )


def base_main(queue: tuple[int, int] | None = (1, 2), timers: tuple = ()) -> Observation:
    return Observation(page=PAGE_BASE_MAIN, queue=queue, timers=timers, score=0.9)


def base_build(cards: tuple = (), modal: str | None = None, **body) -> Observation:
    obs = Observation(page=PAGE_BASE_BUILD, cards=cards, modal=modal, score=0.9)
    _fill(obs, body)
    return obs


def detail(
    level: str | None = "等级2",
    maxed: bool = False,
    modal: str | None = None,
    cost_red: float | None = 0.0,
    **body,
) -> Observation:
    """造假详情页。默认：资源够（`cost_red=0.0`）、两颗按钮都写着对的字。"""
    obs = Observation(page=PAGE_BUILDING_DETAIL, modal=modal, score=0.9)
    if level is not None:
        obs.texts["level"] = level
    if maxed:
        obs.texts["level_max"] = "max"
    if cost_red is not None:
        obs.colors["cost_red"] = cost_red
    _fill(obs, body)
    return obs


def on(label: str = "升级") -> ButtonState:
    return ButtonState(present=True, enabled=True, text=label)


def off() -> ButtonState:
    return ButtonState(present=False, enabled=False)


def enhance_on() -> ButtonState:
    return on("强化")


def step_of(obs: Observation, prof: Profile, state: WorldState | None = None, now: float = NOW):
    base = state if state is not None else WorldState()
    return next_step(merge(base, obs, now=now), prof, now=now, rng=random.Random(0))


def decision_for(name: str, target: int = 5):
    """按 `select_card` 的真实逻辑造一个 Decision，别手搓字段。"""
    prof = Profile(order=(Target(name=name, target_level=target),))
    found = select_card(prof, [Card(name=name, cur=2, total=8, cx=400, cy=900)], (), frozenset(), {}, 0.0)
    assert found is not None
    return found


def _fill(obs: Observation, body: dict) -> None:
    for key, value in body.items():
        if key in BUTTON_NAMES:
            obs.buttons[key] = value
        else:
            obs.texts[key] = value
