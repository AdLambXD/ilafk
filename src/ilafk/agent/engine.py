"""这一轮该做什么，以及具体做哪一步（纯函数：不吃画面、不点鼠标、不睡）。

职责分工：

- `agent/goals.py`：优先级表，决定"这一轮干哪一类事"。
- `agent/state.py`：世界状态与事实查询（队列可不可信、浮层算不算挡路）。
- `agent/detail.py`：建筑详情页的那一步（强化 / 升级 / 退出）。
- 本模块：把"哪一类事"翻译成"具体哪一个动作"，并把记账写回状态。

一轮只出一个动作，动作执行完必须重新观测（规范 §2）。

**队列满时为什么一定要先回基地**：队列只在基地主界面读得到，点过一次升级之后
读数就变了。所以 `queue_now()` 一旦给出 `None`（过期 / 刚点过 / 从没读到），
本模块只会点「back」回基地重读，**一张卡片都不点**。这样"队列满了还在建设页
点卡片"在结构上就不可能发生。
"""

from __future__ import annotations

import random
from typing import Any

from ..exec.actions import Expect, click, click_at, drag
from ..exec.recover import recover_action
from ..ui.observation import (
    MODAL_ACCEL,
    MODAL_EXPAND,
    MODAL_NO_RES,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
)
from .cards import AccelPolicy, Card, Profile, select_card
from .detail import SKIP_COOLDOWN_S, detail_step, read_level
from .goals import GOAL_RECOVER_UNKNOWN, GOAL_SETTLE_PANEL, Goal, pick_goal
from .state import (
    EXPAND_RECHECK_S,
    QUEUE_MISS_LIMIT,
    QUEUE_TTL_S,
    WorldState,
    clickable,
    expand_ready,
    merge,
    must_for_decision,
    parse_conditions,
    queue_now,
    world_view,
)
from .step import Step
from .timers import WakePlan, plan_wake

# 升级点下去之后这栋楼多久内别再说"该升它了"（等游戏自己刷新卡片）
BUILD_COOLDOWN_S = 30.0

# 没有正经目标、上一轮又失败时的退避区间
BACKOFF_MIN_S = 30.0
BACKOFF_MAX_S = 120.0

# 扩建面板连点这么多次都没开，就别再点了（会变成盲点徽章）
EXPAND_MAX_MISSES = 3

_GOAL_RECOVER = GOAL_RECOVER_UNKNOWN
_GOAL_SETTLE = GOAL_SETTLE_PANEL


# ---------------------------------------------------------------- 入口


def next_step(
    state: WorldState,
    profile: Profile,
    *,
    now: float,
    rng: random.Random | None = None,
    accel: AccelPolicy | None = None,
) -> Step:
    """算这一步。永不抛异常：状态不全就退避，不猜。"""
    accel = accel or AccelPolicy()
    goal = pick_goal(world_view(state, now))
    if state.obs is None:
        return Step(goal=goal.name, reason="还没有观测过", wait_s=1.0)
    # 动员令加速弹窗是我们自己点开的：点「确认」把这次加速做完。
    # 不是我们开的（误点/残留）就交给 `_settle` 只点 X。
    if state.modal == MODAL_ACCEL and state.accel_pending:
        return _confirm_accel(state, goal, now)
    # 详情页上能做的只有详情页的事（强化/升级/退出），
    # 不管优先级表算出来的是哪个目标，都不许在详情页点卡片背后的东西。
    if state.page == PAGE_BUILDING_DETAIL and goal.name not in (_GOAL_RECOVER, _GOAL_SETTLE):
        return detail_step(state, profile, goal, now, accel)
    handler = _HANDLERS.get(goal.name, _idle)
    return handler(state, profile, goal, now, rng)


def _confirm_accel(state: WorldState, goal: Goal, now: float) -> Step:
    """点弹窗底部的「确认」，把这次动员令加速做完。

    用完之后必须回基地重读队列：加速会把正在升级的楼直接做完，队列格子变了。
    """
    name = state.visit.card.name if state.visit is not None else "?"
    return Step(
        goal=goal.name,
        action=click(state.page or PAGE_BUILDING_DETAIL, "btn_accel_confirm"),
        # 弹窗关掉 = 确认成功；关不掉（动员令不够）下一轮只点 X，不再点确认
        expect=Expect(gone="btn_accel_confirm", timeout_s=8.0),
        reason=f"确认用动员令加速「{name}」",
        accel_pending=False,
        accel_after=0,
        clear_visit=True,
        dirty_queue=True,
        cooldown=(name, now + BUILD_COOLDOWN_S),
    )


# ---------------------------------------------------------------- 各类目标


def _recover(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    action = recover_action(state.obs)
    if action is None:
        # 恢复策略说"不用恢复"，但目标仍是恢复：多半是页面认得出、只是刚才抖了一下
        return Step(goal=goal.name, reason="页面已经正常，下一轮重新决策", wait_s=1.0)
    return Step(goal=goal.name, action=action, reason=goal.reason)


def _settle(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """关浮层。别人开的「动员令加速」只点 X —— 我们自己的那个在 `next_step` 里确认。"""
    action = recover_action(state.obs)
    if action is None:
        return Step(goal=goal.name, reason="浮层已经没了", wait_s=1.0)
    clears_expand = state.modal == MODAL_EXPAND and state.expand_attempt
    # 「资源不足」弹窗：这栋楼刚刚证明升不动，关掉之后必须冷却它，
    # 否则下一轮又选中同一张卡，一秒来回切页面。
    blocked_card = state.modal == MODAL_NO_RES and state.visit is not None
    return Step(
        goal=goal.name,
        action=action,
        reason=f"先关掉「{state.modal}」再决策",
        clear_visit=True if blocked_card else None,
        cooldown=(state.visit.card.name, now + SKIP_COOLDOWN_S) if blocked_card else None,
        expand_attempt=False if clears_expand else None,
    )


def _go_build_page(state: WorldState, goal: Goal, reason: str) -> Step:
    return Step(
        goal=goal.name,
        action=click(PAGE_BASE_MAIN, "btn_base_build"),
        expect=Expect(page=PAGE_BASE_BUILD),
        reason=reason,
    )


def _expand(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """扩建：去建设页 → 拖开面板 → 条件齐就点，否则关掉走人。"""
    if state.page == PAGE_BASE_MAIN:
        return _go_build_page(state, goal, "去建设页看扩建条件")
    if state.page != PAGE_BASE_BUILD:
        action = recover_action(state.obs)
        return Step(goal=goal.name, action=action, reason="不在建设页，先回去")

    if state.modal != MODAL_EXPAND:
        if state.expand_misses >= EXPAND_MAX_MISSES:
            return Step(
                goal=goal.name,
                action=click(PAGE_BASE_BUILD, "back"),
                reason=f"试了 {state.expand_misses} 次都没打开扩建面板，先回基地",
                expand_attempt=False,
                expand_clicked=False,
                expand_checked=True,
                error="扩建面板打不开",
            )
        if not state.expand_attempt:
            # 第一步：把徽章拖上去（点一下没用，得按住往上拖）
            return Step(
                goal=goal.name,
                action=drag(PAGE_BASE_BUILD, "expand_drag"),
                reason="拖起扩建徽章",
                expand_attempt=True,
                expand_clicked=False,
            )
        # 第二步：徽章拖起来以后，点原来那块数字区才真的开面板
        # （真机实测：只拖不开，拖完再点就开）
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "expand_badge"),
            expect=Expect(modal=MODAL_EXPAND, timeout_s=6.0),
            reason="点徽章上的数字区，打开扩建面板",
            expand_attempt=True,
            expand_clicked=True,
        )

    if expand_ready(state):
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "expand_submit"),
            reason="条件齐、扩建按钮是亮的：扩建",
            expand_attempt=False,
            expand_checked=True,
            dirty_queue=True,
        )

    why = _expand_blocked_reason(state)
    return Step(
        goal=goal.name,
        action=click(PAGE_BASE_BUILD, "expand_modal_close"),
        reason=f"扩建条件不齐（{why}），关面板回基地",
        expand_attempt=False,
        expand_checked=True,
    )


def _expand_blocked_reason(state: WorldState) -> str:
    if not state.must_build:
        return "条件清单没读到"
    short = [
        f"{item.name} {item.cur}/{item.required}"
        for item in state.must_build
        if item.cur is None or item.cur < item.required
    ]
    if short:
        return "；".join(short)
    if state.obs is not None and not clickable(state.obs, "expand_submit"):
        return "条件都到了但按钮是灰的（资源不够）"
    red = (state.obs.colors.get("cond_warn_red") if state.obs else 0.0) or 0.0
    return f"条件区有红字（占比 {red:.3f}）"


def _fill(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """填队列 / 升必升：先确认队列空闲，再去建设页 → 选一张卡 → 进详情。"""
    if state.page == PAGE_BASE_MAIN:
        if queue_now(state, now) is None:
            # 读不到 / 过期 / 刚点过升级：都按"先去重读"处理，不猜有空位
            if state.queue_misses >= QUEUE_MISS_LIMIT:
                return _backoff(goal, f"队列计数连续 {state.queue_misses} 次读不出")
            return Step(goal=goal.name, reason="队列读数还没出来，再看一帧", wait_s=2.0)
        return _go_build_page(state, goal, goal.reason)
    if state.page != PAGE_BASE_BUILD:
        action = recover_action(state.obs)
        return Step(goal=goal.name, action=action, reason="不在建设页，先回去")

    queue = queue_now(state, now)
    if queue is None:
        # 队列不知道（过期 / 刚点过升级 / 从没读到）：先回基地主界面重读。
        # 这一条就是"队列满时绝不在建设页点卡片"——没确认空位，一张都不点。
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "back"),
            expect=Expect(page=PAGE_BASE_MAIN, timeout_s=8.0),
            reason="队列读数不可信（过期或刚建过），先回基地主界面重读",
        )
    if queue[0] >= queue[1]:
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "back"),
            expect=Expect(page=PAGE_BASE_MAIN, timeout_s=8.0),
            reason=f"队列已满 {queue[0]}/{queue[1]}，回基地主界面待机",
        )

    cards = [_as_card(item) for item in state.cards]
    decision = select_card(
        profile, cards, must_for_decision(state, now), state.done, state.cooldown, now
    )
    if decision is None:
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "back"),
            reason="没有可点的卡片（都不在名单里 / 都到顶 / 都在冷却），回基地待机",
        )
    return Step(
        goal=goal.name,
        action=click_at(PAGE_BASE_BUILD, decision.card.cx, decision.card.cy),
        # 真机上点卡片到详情面板画出来偶尔要 7~10 秒（游戏卡顿时更久），
        # 6 秒会白记一次失败，下一轮才看到面板。放到 12 秒。
        expect=Expect(page=PAGE_BUILDING_DETAIL, timeout_s=12.0),
        reason=decision.reason,
        visit=decision,
        enhance_clicks=0,
    )


def _sweep(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """队列满时的那一次强化巡检。

    现在只标记"巡检过了"：真正逐栋点强化还没实现（那要一栋栋进详情）。
    这么做的理由很实在——不标记它，`pick_goal` 每轮都返回 `enhance_sweep`，
    待机和退避永远轮不到，日志也一直在说"还没巡检"，等于状态机空转。
    """
    return Step(
        goal=goal.name,
        reason="队列满：本次强化巡检先跳过（未实现），标记已巡检，进入待机",
        wait_s=2.0,
        swept=True,
    )


def _backoff(goal: Goal, reason: str) -> Step:
    """短退避：失败不是终点，等一会儿重看，不 stop、不连点。"""
    return Step(goal=goal.name, reason=reason, wait_s=BACKOFF_MIN_S, error=reason)


def _backoff_goal(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """`error_backoff`：上一轮失败且没有正经目标，等一小会儿再观测。"""
    return Step(
        goal=goal.name, reason=state.last_error or "上一轮失败，先退避", wait_s=BACKOFF_MIN_S
    )


def _idle(state: WorldState, profile: Profile, goal: Goal, now: float, rng) -> Step:
    """待机：队列满、没正经目标。不在基地主界面就先回去，然后按倒计时算下次醒来。"""
    if state.page == PAGE_BASE_BUILD:
        # 队列满了就回基地主界面待机：留在建设页只会手痒去点卡片
        return Step(
            goal=goal.name,
            action=click(PAGE_BASE_BUILD, "back"),
            expect=Expect(page=PAGE_BASE_MAIN, timeout_s=8.0),
            reason="队列满、无事可做，回基地主界面待机",
        )
    if state.page != PAGE_BASE_MAIN:
        action = recover_action(state.obs)
        if action is not None:
            return Step(goal=goal.name, action=action, reason="回基地主界面待机")
    plan = plan_wake(state.timers, now, rng=rng)
    return Step(goal=goal.name, reason=plan.detail, wait_s=plan.delay_s)


# ---------------------------------------------------------------- 小工具


def _as_card(row: Any) -> Card:
    """`core.uimap.CardRow` → `agent.cards.Card`（决策层不认识 cv2 那一侧的类型）。"""
    return Card(
        name=str(getattr(row, "name", "") or ""),
        cur=getattr(row, "cur", None),
        total=getattr(row, "total", None),
        cx=int(getattr(row, "cx", 0) or 0),
        cy=int(getattr(row, "cy", 0) or 0),
        remaining_s=getattr(row, "remaining_s", None),
    )


def apply_step(state: WorldState, step: Step, *, now: float) -> WorldState:
    """把 `Step` 里记的账写回状态（主循环在动作执行完之后调用一次）。"""
    changes: dict[str, Any] = {}
    if step.done_key:
        done = set(state.done)
        done.add(step.done_key)
        changes["done"] = done
    if step.visit is not None:
        changes["visit"] = step.visit
    if step.clear_visit:
        changes["visit"] = None
        changes["enhance_clicks"] = 0
    if step.enhance_clicks is not None:
        changes["enhance_clicks"] = step.enhance_clicks
    if step.cooldown is not None:
        cooldown = dict(state.cooldown)
        name, until = step.cooldown
        cooldown[name] = until
        changes["cooldown"] = cooldown
    if step.expand_attempt is not None:
        changes["expand_attempt"] = step.expand_attempt
    if step.expand_clicked is not None:
        changes["expand_clicked"] = step.expand_clicked
    if step.accel_after is not None:
        changes["accel_after"] = step.accel_after
    if step.accel_pending is not None:
        changes["accel_pending"] = step.accel_pending
    if step.expand_checked:
        changes["expand_checked_at"] = now
    if step.dirty_queue:
        changes["queue_stale"] = True
    if step.swept:
        changes["enhance_swept"] = True
    changes["last_error"] = step.error
    return state.copy(**changes)


def wake_plan(state: WorldState, now: float, *, rng: random.Random | None = None) -> WakePlan:
    """`idle_wait` 时下一轮什么时候醒（不 sleep，只是把时间点算出来）。"""
    return plan_wake(state.timers, now, rng=rng)


_HANDLERS = {
    "recover_unknown": _recover,
    "settle_panel": _settle,
    "expand_base": _expand,
    "must_build": _fill,
    "fill_queue": _fill,
    "enhance": lambda state, profile, goal, now, rng: detail_step(state, profile, goal, now),
    "enhance_sweep": _sweep,
    "error_backoff": _backoff_goal,
    "idle_wait": _idle,
}

__all__ = [
    "BACKOFF_MAX_S",
    "BACKOFF_MIN_S",
    "BUILD_COOLDOWN_S",
    "EXPAND_MAX_MISSES",
    "EXPAND_RECHECK_S",
    "QUEUE_MISS_LIMIT",
    "QUEUE_TTL_S",
    "Step",
    "WorldState",
    "apply_step",
    "clickable",
    "merge",
    "next_step",
    "parse_conditions",
    "queue_now",
    "read_level",
    "wake_plan",
    "world_view",
]
