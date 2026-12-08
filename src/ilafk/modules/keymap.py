"""键盘增强：把常用操作映射成单键宏。

config/keymap.toml 示例：
    [macros.回基地]
    hotkey = "q"
    steps = [
      { action = "click", x = 0.50, y = 0.965, wait = 0.6 },
    ]
"""

from __future__ import annotations

import time

from .base import Module


class KeymapModule(Module):
    id = "keymap"
    name = "键盘增强"
    hotkey_action = "keymap"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.macros: dict[str, dict] = {}
        self.reload()

    def reload(self) -> None:
        data = self.ctx.config.get("keymap") or {}
        self.macros = dict(data.get("macros") or {})

    def bindings(self) -> dict[str, str]:
        return {
            f"macro:{name}": str(cfg.get("hotkey", "")).strip()
            for name, cfg in self.macros.items()
            if cfg.get("hotkey")
        }

    def run_macro(self, name: str) -> bool:
        macro = self.macros.get(name)
        if not macro:
            self.log.warning("宏不存在: %s", name)
            return False
        window = self.ctx.window()
        if window is None:
            return False
        width, height = window.size
        self.log.info("执行宏: %s", name)
        for step in macro.get("steps", []):
            action = str(step.get("action", "click"))
            try:
                self._run_step(action, step, width, height)
            except Exception as exc:
                self.log.warning("宏 %s 步骤失败: %s", name, exc)
                return False
            wait = float(step.get("wait", 0.35))
            if wait > 0:
                time.sleep(wait)
        return True

    def _run_step(self, action: str, step: dict, width: int, height: int) -> None:
        self.guard()
        if action == "click":
            x = int(float(step.get("x", 0.5)) * (width - 1))
            y = int(float(step.get("y", 0.5)) * (height - 1))
            button = str(step.get("button", "left"))
            self.ctx.input.click(x, y, button=button)
        elif action == "move":
            x = int(float(step.get("x", 0.5)) * (width - 1))
            y = int(float(step.get("y", 0.5)) * (height - 1))
            self.ctx.input.move_to(x, y)
        elif action == "drag":
            x1 = int(float(step.get("x1", 0.5)) * (width - 1))
            y1 = int(float(step.get("y1", 0.5)) * (height - 1))
            x2 = int(float(step.get("x2", 0.5)) * (width - 1))
            y2 = int(float(step.get("y2", 0.5)) * (height - 1))
            self.ctx.input.drag(x1, y1, x2, y2)
        elif action == "key":
            self.ctx.input.press(str(step.get("key", "space")))
        elif action == "hotkey":
            keys = step.get("keys") or ["ctrl"]
            self.ctx.input.hotkey(*[str(k) for k in keys])
        elif action == "wheel":
            self.ctx.input.wheel(int(step.get("delta", -120)))
        elif action == "wait":
            time.sleep(float(step.get("seconds", 1.0)))
        else:
            raise ValueError(f"未知动作: {action}")

    def tick(self) -> None:
        # 宏是事件驱动，不需要周期轮询
        return

    def status(self) -> str:
        return f"键盘宏: {len(self.macros)} 个"
