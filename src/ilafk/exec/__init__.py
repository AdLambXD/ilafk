"""执行层：把一步动作做出去，再验证它到底成没成。

分工：`actions` 是契约（纯数据），`executor` 出手，`verify` 事后核对，
`recover` 收尾（把画面拉回能决策的状态）。

这一层可以 import `ui` 和 `core`，但不许 import `agent` / `app`：
"该不该做"是决策层的事，这里只负责做和核对。
"""

from .actions import (
    DEFAULT_TIMEOUT_S,
    KIND_CLICK,
    KIND_DRAG,
    KIND_KEY,
    KIND_WAIT,
    Action,
    ActionResult,
    Expect,
    blocked,
    click,
    click_at,
    click_box,
    done,
    drag,
    press,
    wait,
)
from .executor import Executor
from .verify import matches, wait_for

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "KIND_CLICK",
    "KIND_DRAG",
    "KIND_KEY",
    "KIND_WAIT",
    "Action",
    "ActionResult",
    "Executor",
    "Expect",
    "blocked",
    "click",
    "click_at",
    "click_box",
    "done",
    "drag",
    "matches",
    "press",
    "wait",
    "wait_for",
]
