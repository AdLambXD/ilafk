"""出手：把一步动作原样做出去，然后交给 `verify` 核对（规范 §2/§3）。

硬约束：

- 一次只做一个动作：点 A 就是点 A，不顺手点 B。
- 页面不对就一次都不点。这是防误点付费入口的最后一道闸：宁可这一步失败，
  也不能在"星图"页上按"基地建设"的坐标点下去。
- 元素在 `ui.toml` 里登记不出来，同样不点（猜坐标比不点更危险）。
- 任何异常都不出这一层：`ActionBlocked`（真人正在操作）和别的异常都折成
  `ActionResult.ok=False`，由上层决定退避还是换目标。
- **不重试**：`attempts` 恒为 1，重试是恢复/决策层的事。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..core.safety import ActionBlocked
from ..ui.observation import PAGE_NAMES, PAGE_UNKNOWN, Observation
from .actions import (
    KIND_CLICK,
    KIND_DRAG,
    KIND_KEY,
    KIND_WAIT,
    MAX_WAIT_S,
    Action,
    ActionResult,
    Expect,
    blocked,
    done,
)
from .verify import wait_for

if TYPE_CHECKING:
    from ..core.capture import Frame


class Executor:
    """执行器：`controller` 出手，`observer` 核对，`uimap` 提供坐标。

    `grab` 是无参可调用（真机抓一帧，单测返回预设帧）；`sleep` / `clock` 也注入，
    单测里换成假时钟，不必真等。
    """

    def __init__(
        self,
        controller,
        observer,
        uimap,
        grab,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_s: float = 0.25,
    ) -> None:
        self.controller = controller
        self.observer = observer
        self.uimap = uimap
        self.grab = grab
        self.sleep = sleep
        self.clock = clock
        self.poll_s = poll_s

    # ---------------- 对外 ----------------
    def run(
        self,
        action: Action,
        expect: Expect | None = None,
        current: Observation | None = None,
    ) -> ActionResult:
        """做一步动作并核对。绝不抛异常，失败一律 `ok=False` + 原因。"""
        try:
            return self._run(action, expect, current)
        except ActionBlocked as exc:
            return blocked(f"真人操作，让行：{exc}")
        except Exception as exc:  # 执行器是主循环的一个齿轮，不许把循环带崩
            return blocked(f"执行失败：{exc}")

    # ---------------- 内部 ----------------
    def _run(
        self,
        action: Action,
        expect: Expect | None,
        current: Observation | None,
    ) -> ActionResult:
        frame: Frame | None = None
        obs = current

        # 页面闸门：页面不对就一次都不点
        # 例外只有 `allow_unknown_page`（恢复时按固定坐标点左下角「基地」），
        # 这时没有元素可查，也就无从核对页面。
        if action.page != PAGE_UNKNOWN and not action.allow_unknown_page:
            if obs is None:
                frame = self.grab()
                obs = self.observer.observe(frame)
            if obs.page != action.page:
                return blocked(f"页面不对：现在 {obs.page}，动作要求在 {action.page}", obs)

        if action.kind == KIND_WAIT:
            # 等待类动作只等，绝不顺手点任何东西
            seconds = min(max(0.0, action.seconds), MAX_WAIT_S)
            if seconds > 0:
                self.sleep(seconds)
        elif action.kind == KIND_KEY:
            self.controller.press(action.target)
        elif action.kind == KIND_CLICK and action.point is not None:
            # 点列表里的一张卡片：坐标来自当前帧的读数（卡片会滚动），
            # 但页面照样在前面核对过了，绝不因为"坐标是算出来的"就放行。
            x, y = action.point
            self.controller.click(x, y)
        elif action.kind == KIND_CLICK and action.box is not None:
            # 按归一化坐标盲点（恢复专用）：这是唯一不查元素的路径，
            # 目标框由 `exec/recover.py` 的常量给定，不来自 OCR、不来自猜测。
            if frame is None:
                frame = self.grab()
            x0, y0, x1, y1 = action.box
            x = int((x0 + x1) * 0.5 * frame.width)
            y = int((y0 + y1) * 0.5 * frame.height)
            self.controller.click(x, y)
        else:  # click / drag
            page_name = PAGE_NAMES.get(action.page)
            if page_name is None:
                return blocked(f"ui.toml 里没有页面 {action.page}")
            page = self.uimap.page(page_name)
            if page is None:
                return blocked(f"ui.toml 里没有页面 {page_name}")
            element = page.find(action.target)
            if element is None:
                return blocked(f"ui.toml 里没有元素 {action.target}")
            if frame is None:
                frame = self.grab()
            if action.kind == KIND_CLICK:
                x, y = element.center(frame.width, frame.height)
                self.controller.click(x, y)
            elif action.kind == KIND_DRAG:
                start, end = element.drag_points(frame.width, frame.height)
                self.controller.drag(*start, *end)
            else:  # `Action` 构造时已挡住未知类型，这里只是兜底
                raise ValueError(f"未知动作类型: {action.kind}")

        if expect is None:
            # 没有期望也要重新看一帧：不许拿"我刚点了 A"当事实
            return done(self.observer.observe(self.grab()))
        seen, reason = wait_for(
            self.observer,
            self.grab,
            expect,
            sleep=self.sleep,
            clock=self.clock,
            poll_s=self.poll_s,
        )
        if seen is None:
            return blocked(f"期望没出现：{reason}")
        return done(seen, reason=reason)
