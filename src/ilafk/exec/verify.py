"""事后核对：动作做出去之后，画面到底变没变成期望的样子（规范 §3）。

这里只回答"现在满足了没有"，不判断该不该等、该不该改点别的：

- `matches` 是一次快照的判定，纯函数，给影子模式和 journal 复用。
- `wait_for` 是"多看一眼"：按 `poll_s` 重新观测，直到期待出现或超时。

时间来源全部注入（`sleep` / `clock`），单测里换成假时钟就能毫秒内跑完，
真机上和 `time` 没有区别。

超时返回 `(None, 原因)` 而不是最后一个 `Observation`：调用方拿到的必须是
"没看到期望"这件事本身，不能拿一帧没满足的画面当"大概成了"。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from ..ui.observation import Observation
from .actions import Expect


def _text_hit(obs: Observation, needle: str) -> bool:
    """子串命中任一读数文字，或命中 `notes`（读数的解释也算"看到了")。"""
    return any(needle in value for value in obs.texts.values()) or any(
        needle in note for note in obs.notes
    )


def matches(obs: Observation, expect: Expect) -> tuple[bool, str]:
    """这一帧满足期望吗？返回 `(是否满足, 能写进日志的原因)`。

    三项（page / text / gone）写了几项查几项，空字符串当作没写：
    一个空的期望字符串不是"什么都满足"，而是"这一项不查"。
    """
    hits: list[str] = []
    misses: list[str] = []

    if expect.page:
        if obs.page == expect.page:
            hits.append(f"页面={obs.page}")
        else:
            misses.append(f"页面={obs.page}，期望 {expect.page}")

    if expect.text:
        if _text_hit(obs, expect.text):
            hits.append(f"文字={expect.text}")
        else:
            misses.append(f"文字里没有「{expect.text}」")

    if expect.modal:
        if obs.modal == expect.modal:
            hits.append(f"浮层={obs.modal}")
        else:
            misses.append(f"浮层={obs.modal}，期望 {expect.modal}")

    if expect.gone:
        # 元素根本没出现在 buttons 里 = 画面上没有它，同样算消失
        state = obs.buttons.get(expect.gone)
        if state is not None and state.present:
            misses.append(f"元素「{expect.gone}」还在")
        else:
            hits.append(f"消失={expect.gone}")

    if misses:
        return False, "；".join(misses)
    if not hits:
        return True, "没有期望"
    return True, " ".join(hits)


def wait_for(
    observer,
    grab,
    expect: Expect,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    poll_s: float = 0.25,
) -> tuple[Observation | None, str]:
    """反复观测直到期望满足；返回 `(那一帧, 原因)`，超时返回 `(None, 超时原因)`。

    `poll_s` 只决定多久重看一次，不决定成败：慢的界面靠 `expect.timeout_s` 兜。
    """
    timeout = max(0.0, float(expect.timeout_s))
    step = max(0.01, float(poll_s))
    deadline = clock() + timeout

    obs = observer.observe(grab())
    while True:
        ok, reason = matches(obs, expect)
        if ok:
            return obs, reason
        now = clock()
        if now >= deadline:
            return None, f"超时 {timeout:g} 秒没等到：{reason}"
        sleep(min(step, deadline - now))
        obs = observer.observe(grab())
