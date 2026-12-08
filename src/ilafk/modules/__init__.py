"""模块注册表：新增功能只需要在这里加一行。"""

from __future__ import annotations

from .base import Context, Module
from .keymap import KeymapModule
from .minescan import MineScanModule
from .upgrade import UpgradeModule

MODULES = (KeymapModule, UpgradeModule, MineScanModule)


def build_modules(ctx: Context) -> dict[str, Module]:
    modules: dict[str, Module] = {}
    for cls in MODULES:
        module = cls(ctx)
        modules[module.id] = module
    return modules
