"""观测结果的数据结构（`ui` 层产出，`agent` 层消费）。

设计约束（规范 §3）：

- 这里只是数据，没有业务判断：不知道谁是"必升"、谁是"优先级"、该点哪里。
- 读不到就是 `None` / 空元组，**绝不填一个默认值假装读到了**。
- `Timer.seconds is None` 是"读到文字但没解析出来"，`0` 才是"确认到期"。
- 每个字面量都进 `notes`，影子模式和 journal 靠它解释"为什么这一轮没动"。

页面用英文 slug（`PageId`）而不是中文页面名：日志、录像回放、影子 diff 都要
跨版本可比，而界面文案会改。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..core.uimap import CardRow, Timer

# ---------------------------------------------------------------- PageId

PAGE_UNKNOWN = "unknown"
PAGE_BASE_MAIN = "base_main"
PAGE_BASE_BUILD = "base_build"
PAGE_BUILDING_DETAIL = "building_detail"
PAGE_EXPAND_PANEL = "expand_panel"
PAGE_ONEKEY_PANEL = "onekey_panel"
PAGE_STAR_MAP = "star_map"
PAGE_RECOVER = "recover"

# `assets/ui.toml` 里的中文页面名 → PageId。只在这里翻译一次。
PAGE_IDS: dict[str, str] = {
    "星系列表": PAGE_RECOVER,
    "星图": PAGE_STAR_MAP,
    "基地主界面": PAGE_BASE_MAIN,
    "基地建设": PAGE_BASE_BUILD,
    "建筑详情": PAGE_BUILDING_DETAIL,
    "一键升级面板": PAGE_ONEKEY_PANEL,
}

# 反查：写日志、在 ui.toml 里找元素时要用中文名。
PAGE_NAMES: dict[str, str] = {slug: name for name, slug in PAGE_IDS.items()}

# 浮层（弹窗）名字；`Observation.modal` 用它。
MODAL_EXPAND = "expand"
MODAL_ACCEL = "accel"
MODAL_ONEKEY = "onekey"
# 详情页上方弹出白底提示（「资源不足」这类）：升级没点成功，得先关掉再退出去
MODAL_NO_RES = "no_resource"


def page_id(name: str | None) -> str:
    """中文页面名 → PageId；没登记的页面一律 unknown。"""
    if not name:
        return PAGE_UNKNOWN
    return PAGE_IDS.get(name, PAGE_UNKNOWN)


# ---------------------------------------------------------------- 读数


@dataclass
class ButtonState:
    """一个按钮读到的样子。

    `present=False` 表示画面上没有这个按钮；`enabled=None` 表示看不出灰/亮
    （比如被别的浮层挡住），这种时候调用方必须按"不确定"处理，不能默认能点。
    """

    present: bool = False
    enabled: bool | None = None
    text: str | None = None
    box: tuple[float, float, float, float] | None = None


@dataclass
class Observation:
    """一帧画面的读数。同一帧 + 同一份 ui.toml 必须得到同样的 Observation。"""

    page: str = PAGE_UNKNOWN
    score: float = 0.0
    ts: float = 0.0

    # 队列 (已用, 总数)；只在基地主界面读得到，其它页面一律 None
    queue: tuple[int, int] | None = None
    timers: tuple[Timer, ...] = ()
    cards: tuple[CardRow, ...] = ()

    buttons: dict[str, ButtonState] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    colors: dict[str, float] = field(default_factory=dict)

    modal: str | None = None
    blank: bool = False
    notes: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        """记一条"这一项为什么没读到"，进 journal。"""
        if message not in self.notes:
            self.notes.append(message)

    def timer(self, kind: str) -> Timer | None:
        """按 kind 取第一个倒计时（`expand` / `build`）。"""
        for item in self.timers:
            if item.kind == kind:
                return item
        return None

    def button(self, name: str) -> ButtonState:
        return self.buttons.get(name, ButtonState())


def blank_observation(ts: float = 0.0) -> Observation:
    """纯黑/纯色帧：什么都不读，直接标记 blank。"""
    return Observation(page=PAGE_UNKNOWN, ts=ts, blank=True, notes=["黑帧：画面无内容"])
