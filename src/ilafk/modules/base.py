"""模块基类与上下文。

新增功能只需要：
  1. 在 modules/ 下写一个继承 Module 的类
  2. 在 modules/__init__.py 的 REGISTRY 里登记
  3. 在 config/hotkeys.toml 里给它一个热键（可选）
核心代码一行都不用改。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

log = logging.getLogger(__name__)


class AppLike(Protocol):
    def status_lines(self) -> list[str]: ...


@dataclass
class Context:
    app: Any
    config: Any
    capturer: Any
    input: Any
    humanizer: Any
    safety: Any
    ocr: Any
    pages: Any
    state: Any
    hud: Any
    window_locator: Any
    # assets/ui_map.toml 的界面地图（旧版 regions/pages 的替代品，可为 None）
    uimap: Any = None
    log: logging.Logger = field(default=log)

    def window(self):
        return self.window_locator.find()

    def frame(self):
        return self.capturer.grab(self.window())


class Module:
    id: str = "module"
    name: str = "模块"
    hotkey_action: str = ""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.log = logging.getLogger(f"ilafk.module.{self.id}")
        self.enabled = False
        self._last_error: str | None = None
        self._last_tick = 0.0
        self._ticker = None

    # ---------------- 生命周期 ----------------
    def toggle(self) -> bool:
        if self.enabled:
            self.stop()
        else:
            self.start()
        return self.enabled

    def start(self) -> None:
        self.enabled = True
        self._last_error = None
        self.log.info("%s 已启动", self.name)

    def stop(self) -> None:
        self.enabled = False
        self.log.info("%s 已停止", self.name)

    # ---------------- 循环 ----------------
    def tick(self) -> None:
        raise NotImplementedError

    def status(self) -> str:
        return f"{self.name}: {'运行' if self.enabled else '停止'}"

    # ---------------- 工具 ----------------
    def guard(self) -> None:
        self.ctx.safety.ensure_can_act()

    def note_error(self, message: str) -> None:
        if message != self._last_error:
            self.log.warning(message)
            self._last_error = message

    def region_px(self, name: str, width: int, height: int) -> tuple[int, int, int, int] | None:
        box = self.ctx.config.region(name)
        if box is None:
            return None
        x1, y1, x2, y2 = box
        return int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height)

    def region_center(self, name: str, width: int, height: int) -> tuple[int, int] | None:
        box = self.region_px(name, width, height)
        if box is None:
            return None
        return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
