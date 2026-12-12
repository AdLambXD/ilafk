"""这一轮该干什么（纯函数）。

优先级表见 `00-conventions.md` §4，tier 越小越先做：

    0 recover_unknown   页面不认识 / 连续黑帧
    1 settle_panel      有弹窗开着，先关掉
    2 must_build        扩建条件里的必升建筑还没到位
    3 expand_base       条件齐、资源够 → 扩建
    4 enhance           详情页还有可点的强化
    5 fill_queue        队列有空位（或队列未知）
    6 enhance_sweep     队列刚满、本次还没巡检过强化
    7 error_backoff     上一轮失败且没有正经目标 → 短退避
    8 idle_wait         队列满、无事可做 → 读计时待机

一次只返回一个目标：动作执行完必须重新观测，再算下一个。
"""

from __future__ import annotations

from dataclasses import dataclass

GOAL_RECOVER_UNKNOWN = "recover_unknown"
GOAL_SETTLE_PANEL = "settle_panel"
GOAL_MUST_BUILD = "must_build"
GOAL_EXPAND_BASE = "expand_base"
GOAL_ENHANCE = "enhance"
GOAL_FILL_QUEUE = "fill_queue"
GOAL_ENHANCE_SWEEP = "enhance_sweep"
GOAL_ERROR_BACKOFF = "error_backoff"
GOAL_IDLE_WAIT = "idle_wait"

TIERS: dict[str, int] = {
    GOAL_RECOVER_UNKNOWN: 0,
    GOAL_SETTLE_PANEL: 1,
    GOAL_MUST_BUILD: 2,
    GOAL_EXPAND_BASE: 3,
    GOAL_ENHANCE: 4,
    GOAL_FILL_QUEUE: 5,
    GOAL_ENHANCE_SWEEP: 6,
    GOAL_ERROR_BACKOFF: 7,
    GOAL_IDLE_WAIT: 8,
}

# 连续这么多帧认不出页面，就不该继续"只等不动"了
UNKNOWN_FRAMES_LIMIT = 3


@dataclass(frozen=True)
class WorldView:
    """决策需要的一小块世界状态（比完整的 WorldState 更窄，方便写单测）。"""

    page: str = "unknown"
    unknown_frames: int = 0
    modal_open: bool = False
    must_build_pending: bool = False
    expand_ready: bool = False
    enhance_available: bool = False
    queue: tuple[int, int] | None = None
    enhance_swept: bool = False
    last_error: str | None = None
    # 扩建面板不在"该关掉的弹窗"里：它是我们自己打开读条件用的。
    # 队列满了、又隔够久了，就该去看一眼（看也不点，除非条件齐）。
    expand_due: bool = False


@dataclass(frozen=True)
class Goal:
    name: str
    tier: int
    reason: str


def _goal(name: str, reason: str) -> Goal:
    return Goal(name=name, tier=TIERS[name], reason=reason)


def pick_goal(world: WorldView) -> Goal:
    """按优先级表挑一个目标；每个分支都要说清"为什么"。"""
    if world.page == "unknown" or world.unknown_frames >= UNKNOWN_FRAMES_LIMIT:
        return _goal(GOAL_RECOVER_UNKNOWN, "页面认不出，先回基地主界面重认")
    if world.modal_open:
        return _goal(GOAL_SETTLE_PANEL, "有面板/弹窗开着，先关掉再决策")
    if world.must_build_pending:
        return _goal(GOAL_MUST_BUILD, "扩建条件里的必升建筑还没到位")
    if world.expand_ready:
        return _goal(GOAL_EXPAND_BASE, "扩建条件已满足，可以扩")
    if world.expand_due:
        return _goal(GOAL_EXPAND_BASE, "队列满了，隔够久了，去看一眼扩建面板")
    if world.enhance_available:
        return _goal(GOAL_ENHANCE, "详情页还有可点的强化")
    if world.queue is None:
        return _goal(GOAL_FILL_QUEUE, "队列未知，先回建设页确认")
    used, total = world.queue
    if used < total:
        return _goal(GOAL_FILL_QUEUE, f"队列还有空位 {used}/{total}")
    if not world.enhance_swept:
        # tier 6 目前是空操作：只标记"本轮已巡检"，不逐栋点强化（未实现）。
        # 没有这一层，队列满时 `idle_wait` 和 `error_backoff` 永远轮不到。
        return _goal(GOAL_ENHANCE_SWEEP, "队列刚满，本次还没巡检强化")
    if world.last_error:
        return _goal(GOAL_ERROR_BACKOFF, f"上一轮失败：{world.last_error}")
    return _goal(GOAL_IDLE_WAIT, f"队列满 {used}/{total}，按倒计时待机")
