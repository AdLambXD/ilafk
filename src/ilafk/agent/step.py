"""一步动作的记账单（`engine` 产出，`loop` 执行）。

单独一个模块是为了让 `engine`（决策）和 `detail`（详情页那几种动作）都能用，
又不互相 import —— 详情页逻辑从 `engine` 拆出去以后，这两个模块是平级的。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..exec.actions import Action, Expect
from .cards import Decision


@dataclass(frozen=True)
class Step:
    """一步：做什么、期待什么、以及要顺手记到状态里的东西。

    动作类字段都可能为 None：`action is None` 表示"这一轮不出手"，
    什么时候再看由 `wait_s` 说了算（`idle_wait` / 退避）。
    """

    goal: str
    action: Action | None = None
    expect: Expect | None = None
    reason: str = ""
    wait_s: float | None = None

    # 记账：调用方把这些应用到 WorldState
    done_key: str | None = None
    visit: Decision | None = None
    clear_visit: bool = False
    enhance_clicks: int | None = None
    cooldown: tuple[str, float] | None = None
    expand_attempt: bool | None = None
    expand_clicked: bool | None = None
    expand_checked: bool = False
    # 刚点完升级，还留给下一轮几轮时间去等按钮变成「加速」（0 = 不再等）
    accel_after: int | None = None
    # 加速弹窗是我们自己开的：下一轮点「确认」
    accel_pending: bool | None = None
    error: str | None = None
    # 队列刚被我们改过（点了升级）：回到基地主界面重读之前不许再选卡
    dirty_queue: bool = False
    # 队列满时的那一次强化巡检已经做过
    swept: bool = False
