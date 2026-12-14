"""建筑详情页：一次一个动作，出错了绝不瞎点。

从 `engine.py` 拆出来的原因很实在：详情页的规矩最多，混在主循环里会超出行数上限，
也看不清"到底哪条规矩在管这里"。这里的规矩：

1. 写着「加速」的按钮永远不点。同一块橙色可能是「升级」，也可能是「加速」；
   点了「加速」会弹「动员令加速」，白耗动员令。
2. 资源行有红字（现有不够）就不点升级 —— 点了只会弹「资源不足」，然后卡在那儿。
3. 有强化就点强化（用户要求）；`enhance = false` 的楼只升级。
4. 到顶、读不出等级、按钮点不动 → 退出详情，宁可少升一级，也不瞎点一下。
5. 升级点下去就记 `dirty_queue`：队列刚变，必须回基地主界面重读，不许接着选下一张卡。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..exec.actions import Expect, click
from ..ui.observation import MODAL_ACCEL, PAGE_BASE_BUILD, PAGE_BUILDING_DETAIL, Observation
from .cards import AccelPolicy, Decision, Profile, names_match, target_for
from .state import clickable, must_for_decision
from .step import Step

if TYPE_CHECKING:  # 只为类型，运行时不 import：engine 会 import 本模块
    from .engine import WorldState
    from .goals import Goal

# 一次访问详情最多点几次强化（护栏，不是业务规则）
MAX_ENHANCE_CLICKS = 50

# 这一栋「先别碰」多久：资源不够、等级读不出、按钮不是升级。
# 不记冷却的话会出现"点卡片 → 详情 → 退出 → 又点同一张卡"，一秒来回切页面。
# 600 秒沿用旧 `modules/upgrade.py` 的 `level_wait_s` 默认值（它在真机上跑了很久）。
SKIP_COOLDOWN_S = 600.0

# 升级按钮上允许出现的字。别的（加速/强化/建造中/已满）一律不点。
_UPGRADE_WORDS = ("升级", "建造")
_DENY_WORDS = ("加速", "强化", "建造中", "在建造", "已满", "满级")

# 点完升级之后，给按钮几轮时间翻成「加速」（真机上很快，但偶尔卡一下）。
# 等的过程只等不点：多点的第二次「升级」就是多占一个队列格。
ACCEL_AFTER_ROUNDS = 3

_LEVEL_RE = re.compile(r"(\d+)")


def read_level(obs: Observation | None) -> int | None:
    """详情页大字等级（「等级4」→ 4）；读不出返回 None，不猜。"""
    if obs is None:
        return None
    match = _LEVEL_RE.search(obs.texts.get("level", "") or "")
    return int(match.group(1)) if match else None


def upgrade_allowed(obs: Observation) -> tuple[bool, str]:
    """升级按钮能不能点，以及为什么不能。

    先看字再看颜色：字读不出就不点（"不知道是不是加速"就是不点）。
    """
    state = obs.button("btn_level")
    if not state.present:
        return False, "没看到升级按钮（灰的或在画面外）"
    label = (state.text or "").strip()
    if not label:
        return False, "升级按钮上的字没读出来，不知道是不是「加速」，不点"
    if any(word in label for word in _DENY_WORDS):
        return False, f"按钮上写着「{label}」，不是升级"
    if not any(word in label for word in _UPGRADE_WORDS):
        return False, f"按钮上写着「{label}」，不是升级"
    return True, ""


def cost_sufficient(obs: Observation) -> tuple[bool | None, str]:
    """资源够不够：(True 够 / False 不够 / None 读不出)。

    读法是"红字优先"：现有不够时那一行会变红（真机 0.46% vs 0%），
    比数字 OCR 可靠。没量到红字占比就返回 None（不知道），由调用方保守处理。
    """
    red = obs.colors.get("cost_red")
    if red is None:
        return None, "资源行没读到"
    if red >= 0.002:
        return False, f"资源行是红字（{red:.3f}），现有不够"
    return True, ""


def detail_step(
    state: WorldState,
    profile: Profile,
    goal: Goal,
    now: float,
    accel: AccelPolicy | None = None,
) -> Step:
    """详情页一次一个动作：到顶就退、有强化点强化、刚升完级就加速、否则点升级。"""
    accel = accel or AccelPolicy()
    obs = state.obs
    decision = state.visit
    if decision is None:
        # 不知道为啥在这儿（恢复误入 / 上一轮丢了状态）：退回卡片，别乱点
        return Step(
            goal=goal.name,
            action=click(PAGE_BUILDING_DETAIL, "back_to_cards"),
            expect=Expect(page=PAGE_BASE_BUILD, timeout_s=8.0),
            reason="详情页没有对应的计划，退回卡片",
        )

    # 要不要点强化看路线图（`enhance = false` 的楼只升级），不看卡片当时的选择
    target = target_for(profile, decision.card.name)
    wants_enhance = target.enhance if target is not None else decision.enhance
    level = read_level(obs)

    done = _done_step(obs, decision, goal, level)
    if done is not None:
        return done
    if state.enhance_clicks >= MAX_ENHANCE_CLICKS:
        return _leave(
            goal,
            decision.card.name,
            f"强化点了 {state.enhance_clicks} 次还没到头，先退出（护栏）",
            now,
            error="强化次数超上限",
        )
    # 刚点完升级：按钮这时是「加速」，先处理它，别去点第二次升级
    accel_step = _accel_step(state, profile, obs, decision, goal, now, accel)
    if accel_step is not None:
        return accel_step
    if wants_enhance and _enhance_allowed(obs):
        return Step(
            goal=goal.name,
            action=click(PAGE_BUILDING_DETAIL, "btn_enhance"),
            reason=f"「{decision.card.name}」还有强化，点一下",
            enhance_clicks=state.enhance_clicks + 1,
        )
    return _upgrade_step(obs, decision, goal, level, now)


def _accel_step(
    state: WorldState,
    profile: Profile,
    obs: Observation,
    decision: Decision,
    goal: Goal,
    now: float,
    policy: AccelPolicy,
) -> Step | None:
    """刚点完升级的那几轮：按钮变成「加速」就点它（必升建筑才用动员令）。

    返回 None = 不在加速流程里，交给后面的强化/升级判定。
    """
    if not policy.enabled or state.accel_after <= 0:
        return None
    button = obs.button("btn_level")
    label = (button.text or "").strip()
    if "加速" not in label:
        if button.present and any(word in label for word in _UPGRADE_WORDS):
            # 按钮还没翻成「加速」：只等，绝不再点一次「升级」（会多占一格队列）
            return Step(
                goal=goal.name,
                reason="等按钮从「升级」翻成「加速」",
                wait_s=1.0,
                accel_after=state.accel_after - 1,
            )
        return None
    if not clickable(obs, "btn_level"):
        return None
    if policy.must_only and not _is_must(state, profile, decision.card.name, read_level(obs), now):
        return None
    return Step(
        goal=goal.name,
        action=click(PAGE_BUILDING_DETAIL, "btn_level"),
        expect=Expect(modal=MODAL_ACCEL, timeout_s=8.0),
        reason=f"必升「{decision.card.name}」正在升级，用动员令加速",
        accel_pending=True,
        accel_after=0,
    )


def _is_must(
    state: WorldState, profile: Profile, name: str, level: int | None, now: float
) -> bool:
    """这栋楼这一级算不算必升：还要升到 must_level / 扩建要求的等级才算。

    已经到这个等级、只是继续往上升的，不烧动员令（配置里 must_level=1 的建筑
    到了 1 级之后，后面都是普通升级）。
    """
    target = target_for(profile, name)
    if (
        target is not None
        and target.must_level is not None
        and (level is None or level < target.must_level)
    ):
        return True
    for item in must_for_decision(state, now):
        if names_match(item.name, name) and (level is None or level < item.required):
            return True
    return False


def _done_step(obs: Observation, decision: Decision, goal: Goal, level: int | None) -> Step | None:
    """到顶了吗？到了就记 done 并退出（返回 None = 没到顶，继续往下走）。"""
    goal_level = decision.target_level
    maxed = obs.texts.get("level_max") == "max"
    reached = level is not None and goal_level > 0 and level >= goal_level
    if not (maxed or reached):
        return None
    label = "已满级" if maxed else f"等级 {level} 已到目标 {goal_level}"
    return Step(
        goal=goal.name,
        action=click(PAGE_BUILDING_DETAIL, "back_to_cards"),
        reason=f"「{decision.card.name}」{label}，记 done 并退出",
        done_key=f"{decision.card.name}@{goal_level}",
        clear_visit=True,
    )


def _upgrade_step(
    obs: Observation, decision: Decision, goal: Goal, level: int | None, now: float
) -> Step:
    """点升级还是退出：字不对、资源不够、读不出等级，一律退出，不瞎点。"""
    name = decision.card.name
    allowed, why = upgrade_allowed(obs)
    enough, cost_why = cost_sufficient(obs)
    if allowed and enough is False:
        return _leave(goal, name, f"「{name}」{cost_why}，不点升级", now, error="资源不足")
    if allowed and enough is None:
        # 没量到红字占比：宁可这一轮不升，也不去撞「资源不足」弹窗
        return _leave(goal, name, f"「{name}」{cost_why}，不点升级", now, error="资源读数不明")
    if allowed:
        return Step(
            goal=goal.name,
            action=click(PAGE_BUILDING_DETAIL, "btn_level"),
            reason=f"「{name}」点升级",
            # 不马上退出详情：点完升级，这块按钮会翻成「加速」，
            # 下一轮按策略决定要不要烧动员令（`accel_after` 那几轮）。
            accel_after=ACCEL_AFTER_ROUNDS,
            cooldown=(name, now + 30.0),
            dirty_queue=True,
        )
    if level is None:
        return _leave(
            goal,
            name,
            f"「{name}」等级读不出（{why}），宁可少升一级也不瞎点",
            now,
            error="详情页等级读不出",
        )
    return _leave(goal, name, f"「{name}」{why}，退出", now)


def _enhance_allowed(obs: Observation) -> bool:
    """强化按钮：写着「强化」才点（同一块橙色也可能是别的）。"""
    state = obs.button("btn_enhance")
    label = (state.text or "").strip()
    return clickable(obs, "btn_enhance") and (not label or "强化" in label)


def _leave(
    goal: Goal, name: str, reason: str, now: float, *, error: str | None = None
) -> Step:
    """退出详情，并把这栋楼放进冷却：不然下一轮又选中它，来回切页面。

    这一步没升级成功（资源不够 / 读不出等级 / 按钮不是升级 / 强化点太多次），
    留在列表里会立刻被再次选中。记 600 秒冷却，让引擎去找别的楼。
    """
    return Step(
        goal=goal.name,
        action=click(PAGE_BUILDING_DETAIL, "back_to_cards"),
        reason=reason,
        clear_visit=True,
        cooldown=(name, now + SKIP_COOLDOWN_S),
        error=error,
    )
