"""决策看到的「世界状态」：观测并进来，查询只读事实（不决策、不点鼠标）。

单独一个模块是为了让 `engine` 保持短小：`engine` 只管"这一轮出哪一步"，
状态的合并规则（队列什么时候可信、自己开的浮层算不算挡路）全在这里，
改坏了只影响这一处。

两条容易踩的规矩，落在本模块里：

1. **队列读数只在基地主界面读得到**，而且会过期、会被我们自己的点击改掉。
   所以 `queue_now()` 有三种回答：`(cur, total)` 可信、`None` 不可信。
   `None` 的含义是"先回基地主界面重读"，绝不是"队列有空位"。
2. **自己打开的扩建面板不算挡路的浮层**。它由 `expand_attempt` 标着；
   否则"开了就关、关了又开"，永远读不到条件。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from ..ui.observation import (
    MODAL_EXPAND,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_UNKNOWN,
    Observation,
)
from .cards import MUST_DROP_S, Decision, MustBuild
from .goals import WorldView

# 队列读数多久算过期：过了就回基地主界面重读，不在建设页凭旧数据选卡
QUEUE_TTL_S = 120.0

# 队列计数连续读不出这么多次，就退避一轮（不猜"有空位"）
QUEUE_MISS_LIMIT = 3

# 扩建面板的复查间隔：没人扩建时一小时看一次，看也不点
EXPAND_RECHECK_S = 3600.0

# 条件清单一行，例如「主力舰生产线 0/5」「通用港口3 2/4」
_CONDITION_RE = re.compile(r"^(?P<name>.+?)\s*(?P<cur>\d+)\s*/\s*(?P<req>\d+)\s*$")

# 条件清单里这些词不是建筑名（整行是标题/提示时跳过）
_CONDITION_JUNK = ("条件", "需要", "前置", "尚未")


@dataclass
class WorldState:
    """决策看到的全部事实。只由 `merge()` 写，别处只读。"""

    page: str = PAGE_UNKNOWN
    modal: str | None = None
    blank: bool = False
    obs: Observation | None = None

    # 连续认不出页面的帧数：超过 3 帧就不再"干等"
    unknown_frames: int = 0

    queue: tuple[int, int] | None = None
    # 队列是什么时候读到的；`None` = 不知道时间（测试/冷启动），按"不过期"处理
    queue_ts: float | None = None
    # 我们刚点过升级：队列内容变了，重读之前不许再选卡
    queue_stale: bool = False
    # 队列连续读不出来几次：读不到不是"有空位"，转几圈就去退避，别空转
    queue_misses: int = 0
    timers: tuple[Any, ...] = ()
    cards: tuple[Any, ...] = ()
    must_build: tuple[MustBuild, ...] = ()
    # 必升清单是什么时候读到的（单调时钟）。`None` = 从没读到过（冷启动/重启还没看面板）。
    # 它同时决定"要不要先去看一次扩建面板"和"这份清单还算不算新鲜"。
    must_seen_at: float | None = None
    conditions: str = ""

    done: set[str] = field(default_factory=set)
    cooldown: dict[str, float] = field(default_factory=dict)
    enhance_swept: bool = False
    last_error: str | None = None

    # 正在处理的这栋楼（点开卡片时记下，退出详情时清掉）
    visit: Decision | None = None
    enhance_clicks: int = 0

    # 扩建面板是我自己打开的吗；上次看扩建面板的时间；连点几次没打开
    expand_attempt: bool = False
    expand_checked_at: float | None = None
    expand_misses: int = 0
    # 本轮打开扩建面板走到哪一步了：False = 还没拖徽章，True = 拖完了、下一步点数字区
    expand_clicked: bool = False

    # 刚点完升级，按钮马上会变成「加速」：还剩几轮等它变（0 = 不在这个过程里）。
    # 等的过程绝不点第二次「升级」，只等按钮翻个字。
    accel_after: int = 0
    # 「动员令加速」弹窗是我们自己点开的：下一轮点「确认」；否则（误开的）只点 X
    accel_pending: bool = False

    def copy(self, **changes: Any) -> WorldState:
        return replace(self, **changes)


# ---------------------------------------------------------------- 读数 → 事实


def parse_conditions(text: str) -> tuple[MustBuild, ...]:
    """把「主力舰生产线 0/5 | 通用港口3 2/4」解析成必升清单。

    解析不出来的行整行跳过并保留原文（`WorldState.conditions`），
    绝不猜一个"0/1"出来——凭猜的数据升级就是升错楼。
    """
    items: list[MustBuild] = []
    for raw in re.split(r"[|｜]", text or ""):
        line = raw.strip()
        if not line or any(word in line for word in _CONDITION_JUNK):
            continue
        match = _CONDITION_RE.match(line)
        if match is None:
            continue
        items.append(
            MustBuild(
                name=match.group("name").strip(),
                required=int(match.group("req")),
                cur=int(match.group("cur")),
            )
        )
    return tuple(items)


def queue_now(state: WorldState, now: float) -> tuple[int, int] | None:
    """现在还能信得过的队列读数；过期、刚被改过、没读到，都是 `None`。

    `None` 的含义是"先去基地主界面重读"，不是"队列满了"也不是"有空位"。
    """
    if state.queue is None or state.queue_stale:
        return None
    if state.queue_ts is not None and now - state.queue_ts > QUEUE_TTL_S:
        return None
    return state.queue


# ---------------------------------------------------------------- 观测 → 状态


def merge(previous: WorldState, obs: Observation, *, now: float | None = None) -> WorldState:
    """把一帧读数并进世界状态。只做事实合并，不做决策。

    `now` 用来给队列打时间戳：`None` 表示调用方不关心过期（单测常见），
    这时沿用旧时间戳，`queue_now` 也不会因为"没时间"就把它判成过期。
    """
    state = previous.copy()
    state.obs = obs
    state.page = obs.page
    state.modal = obs.modal
    state.blank = obs.blank
    state.unknown_frames = (
        0 if obs.page != PAGE_UNKNOWN and not obs.blank else previous.unknown_frames + 1
    )

    # 队列只在基地主界面读得到；别的页面读到的是港区计数，不能混用
    if obs.page == PAGE_BASE_MAIN:
        if obs.queue is not None:
            state.queue = obs.queue
            state.queue_ts = now
            state.queue_stale = False
            state.queue_misses = 0
            if obs.queue[0] < obs.queue[1]:
                # 出现空位：这一轮的空位是新情况，强化巡检重新算一次
                state.enhance_swept = False
        else:
            state.queue_misses = previous.queue_misses + 1
    state.timers = obs.timers

    if obs.page == PAGE_BASE_BUILD:
        state.cards = obs.cards
        conditions = obs.texts.get("expand_conditions")
        if conditions:
            state.conditions = conditions
            parsed = parse_conditions(conditions)
            if parsed:
                state.must_build = parsed
                state.must_seen_at = now if now is not None else previous.must_seen_at

    # 扩建面板：自己点了但没开，记一次；开着就清零
    if obs.modal == MODAL_EXPAND:
        state.expand_misses = 0
        state.expand_clicked = False
    elif state.expand_attempt and state.expand_clicked and obs.page == PAGE_BASE_BUILD:
        # 拖完徽章、点了数字区还没开：算一次失败，下一轮重新拖一遍
        state.expand_misses = previous.expand_misses + 1
        state.expand_attempt = False
        state.expand_clicked = False

    # 页面掉出去之后，"正在处理这栋楼"就作废了：回来也未必还是那一栋
    if obs.page not in (PAGE_BUILDING_DETAIL, PAGE_BASE_BUILD):
        state.visit = None
        state.enhance_clicks = 0
    return state


# ---------------------------------------------------------------- 状态 → 事实


def clickable(obs: Observation, name: str) -> bool:
    """按钮现在能不能点：找得到实心橙色（present）且没被判成灰。"""
    state = obs.button(name)
    return bool(state.present) and state.enabled is not False


def panel_blocks(state: WorldState) -> bool:
    """浮层挡路了吗。自己打开的扩建面板不算挡路。"""
    ours = state.modal == MODAL_EXPAND and state.expand_attempt
    return state.modal is not None and not ours


def must_pending(state: WorldState, now: float) -> bool:
    """必升还有没到位的吗——只在队列确认有空位时才认，没空位点了也建不了。"""
    queue = queue_now(state, now)
    if queue is None or queue[0] >= queue[1]:
        return False
    return any(
        item.cur is None or item.cur < item.required for item in must_for_decision(state, now)
    )


def conditions_ok(state: WorldState) -> bool:
    """扩建条件齐了没：条件清单里每一栋都到位，且没有红字警告。"""
    if state.modal != MODAL_EXPAND:
        return False
    if not state.must_build:
        return False
    if any(item.cur is None or item.cur < item.required for item in state.must_build):
        return False
    red = (state.obs.colors.get("cond_warn_red") if state.obs else None) or 0.0
    return red <= 0.0


def expand_ready(state: WorldState) -> bool:
    """面板开着、条件齐、按钮亮 —— 可以点扩建了。"""
    if state.page != PAGE_BASE_BUILD or state.obs is None:
        return False
    return conditions_ok(state) and clickable(state.obs, "expand_submit")


def must_age(state: WorldState, now: float) -> float | None:
    """必升清单是多久以前读到的（秒）；从没读到过返回 `None`。"""
    if state.must_seen_at is None:
        return None
    return max(0.0, now - state.must_seen_at)


def must_for_decision(state: WorldState, now: float) -> tuple[MustBuild, ...]:
    """现在还能拿去做 tier 0 的必升清单。

    两天前的扩建条件不再参与选卡（`expand_due` 会让我们先去看一次面板）；
    一天到两天之间的仍然用，但把年龄带给 `_pick_must`，让原因里写清"几小时前的"。
    """
    if not state.must_build:
        return ()
    age = must_age(state, now)
    if age is None:
        return state.must_build
    if age > MUST_DROP_S:
        return ()
    return tuple(replace(item, age_s=age) for item in state.must_build)


def expand_due(state: WorldState, now: float) -> bool:
    """该去看一眼扩建面板了吗。

    三种情况都算该去：自己开着、必升清单没有/太旧（冷启动先读一次，否则 tier 0
    永远空着等队列满）、队列满了且隔够久了。

    队列读数只可能在基地主界面刷新，所以别的页面上一旦过期（120 秒）就会变成
    `None`。真机试跑撞过这个死循环：基地主界面判定"该看面板" → 进建设页 →
    队列读数过期 → 判定"还没到看面板的时候" → 回基地重读 → 又"该看面板"……
    因此在建设页上不再拿队列读数当否决条件：面板就在这一页，看一眼就知道该不该扩建。
    """
    if state.expand_attempt:
        return True
    queue = queue_now(state, now)
    if queue is None and state.page != PAGE_BASE_BUILD:
        return False  # 先回基地主界面重读，别凭旧数据乱走
    if not must_for_decision(state, now):
        # 冷启动 / 清单过期：先去看一次面板。`expand_checked_at` 同时是"别反复开门"
        # 的刹车——读不到条件也不能每轮都去拖一次徽章。
        return state.expand_checked_at is None or now - state.expand_checked_at >= EXPAND_RECHECK_S
    if queue is None:
        return False  # 清单已知、队列读数过期：回基地重读，别在建设页瞎逛
    if queue[0] < queue[1]:
        return False
    return state.expand_checked_at is None or now - state.expand_checked_at >= EXPAND_RECHECK_S


def world_view(state: WorldState, now: float) -> WorldView:
    """把 WorldState 压成 `pick_goal` 要的那一小块（优先级表只看这些）。"""
    enhance = False
    if state.page == PAGE_BUILDING_DETAIL and state.obs is not None:
        decision = state.visit
        wants_enhance = decision.enhance if decision is not None else True
        enhance = wants_enhance and clickable(state.obs, "btn_enhance")
    return WorldView(
        page=state.page,
        unknown_frames=state.unknown_frames,
        modal_open=panel_blocks(state),
        must_build_pending=must_pending(state, now),
        expand_ready=expand_ready(state),
        enhance_available=enhance,
        queue=queue_now(state, now),
        enhance_swept=state.enhance_swept,
        last_error=state.last_error,
        expand_due=expand_due(state, now),
    )
