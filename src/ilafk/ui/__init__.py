"""界面知识层：页面识别、元素读取、点击落点、禁点区。

只回答"屏幕上有什么"，不做任何业务判断（谁是必升、谁该先升、点不点得起，
那是 `agent/` 的事）。这一层不许 import `agent` / `app`。
"""

from .observation import (
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_EXPAND_PANEL,
    PAGE_IDS,
    PAGE_NAMES,
    PAGE_ONEKEY_PANEL,
    PAGE_RECOVER,
    PAGE_STAR_MAP,
    PAGE_UNKNOWN,
    ButtonState,
    Observation,
    blank_observation,
    page_id,
)

__all__ = [
    "PAGE_BASE_BUILD",
    "PAGE_BASE_MAIN",
    "PAGE_BUILDING_DETAIL",
    "PAGE_EXPAND_PANEL",
    "PAGE_IDS",
    "PAGE_NAMES",
    "PAGE_ONEKEY_PANEL",
    "PAGE_RECOVER",
    "PAGE_STAR_MAP",
    "PAGE_UNKNOWN",
    "ButtonState",
    "Observation",
    "blank_observation",
    "page_id",
]
