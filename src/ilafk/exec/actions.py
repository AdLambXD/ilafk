"""执行层的公共契约：一个动作、一个期望、一个结果（规范 §3）。

这一层不判断"该不该做"，只负责"把这一步做出去，然后看结果"。
所以 `Action` 里没有优先级、没有策略，只有"点哪个元素 / 按哪个键 / 等多久"。

- 一个动作只做一件事：点 A 就是点 A，不许顺手点 B（规范 §2 硬约束）。
- 动作做完一律重新观测，不许用"我刚点了 A，所以现在应该在 B"当事实。
- 失败是可恢复事件：`ActionResult.ok=False` 带上原因，由上层决定退避还是换目标，
  绝不调用 `stop()`。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..ui.observation import PAGE_UNKNOWN, Observation

KIND_CLICK = "click"
KIND_DRAG = "drag"
KIND_KEY = "key"
KIND_WAIT = "wait"

KINDS = (KIND_CLICK, KIND_DRAG, KIND_KEY, KIND_WAIT)

# 一个动作最多等多久（秒）。超过就不是"慢"，是"这个期望根本不会发生"。
DEFAULT_TIMEOUT_S = 6.0

# 等待类动作的上限：读不到倒计时的兜底等待也不该超过这个数（规范 §7）。
MAX_WAIT_S = 120.0


@dataclass(frozen=True)
class Action:
    """一步动作。

    `target` 是 `assets/ui.toml` 里的元素名（click/drag），或者按键名（key）。
    `page` 是动作应当发生的页面；页面不对时执行器宁可失败，也不要在错的页面上点。

    `allow_unknown_page` 只给"往回捞"用：页面认不出来、浮层挡住锚点时，
    需要点一个固定屏幕位置（左下角「基地」）。这时 `payload["box"]` 给归一化坐标，
    执行器跳过页面核对。默认关，正常动作一律核对页面。
    """

    kind: str
    target: str = ""
    page: str = PAGE_UNKNOWN
    payload: dict = field(default_factory=dict)
    allow_unknown_page: bool = False

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"未知动作类型: {self.kind}")

    @property
    def seconds(self) -> float:
        return float(self.payload.get("seconds", 0.0))

    @property
    def box(self) -> tuple[float, float, float, float] | None:
        """归一化坐标框（只在按位置点的时候有）。"""
        raw = self.payload.get("box")
        return tuple(float(v) for v in raw) if raw else None

    @property
    def point(self) -> tuple[int, int] | None:
        """像素坐标（只在点列表卡片时有：坐标来自当前这一帧的读数）。"""
        x, y = self.payload.get("x"), self.payload.get("y")
        if x is None or y is None:
            return None
        return int(x), int(y)


def click(page: str, target: str) -> Action:
    return Action(kind=KIND_CLICK, target=target, page=page)


def drag(page: str, target: str) -> Action:
    return Action(kind=KIND_DRAG, target=target, page=page)


def press(key: str) -> Action:
    return Action(kind=KIND_KEY, target=key)


def click_box(box: tuple[float, float, float, float]) -> Action:
    """按归一化坐标点一下，不认页面。

    只用于恢复：页面认不出来的时候，左下角「基地」是唯一能安全盲点的位置
    （它的左侧就是屏幕边缘，离任何付费/加速入口都很远）。
    """
    return Action(
        kind=KIND_CLICK,
        target="",
        page=PAGE_UNKNOWN,
        payload={"box": tuple(float(v) for v in box)},
        allow_unknown_page=True,
    )


def click_at(page: str, x: int, y: int) -> Action:
    """在指定页面上点一个**像素坐标**（屏幕坐标，不是归一化）。

    只给"列表里的卡片"用：卡片位置随建筑多少、滚动而变，`ui.toml` 里是一个区域
    不是一颗按钮，坐标只能来自当前这一帧的读数。页面照样核对，绝不放行。
    """
    return Action(
        kind=KIND_CLICK,
        target="",
        page=page,
        payload={"x": int(x), "y": int(y)},
    )


def wait(seconds: float) -> Action:
    return Action(kind=KIND_WAIT, payload={"seconds": max(0.0, min(MAX_WAIT_S, float(seconds)))})


@dataclass(frozen=True)
class Expect:
    """动作之后的期望；几项都是可选的，写几项查几项。

    `modal` 查的是浮层名字（比如点开扩建面板后 `modal == "expand"`），
    `gone` 查的是元素名字（比如关掉面板后 `expand_modal` 应该消失）。
    注意：没有模板图的按钮判不出在不在，`gone` 对它们不可靠，只用于带模板的元素。
    """

    page: str | None = None
    text: str | None = None
    gone: str | None = None
    modal: str | None = None
    timeout_s: float = DEFAULT_TIMEOUT_S


@dataclass
class ActionResult:
    """一步动作的结果，含"动作之后看到的那一帧"。"""

    ok: bool
    reason: str = ""
    observed: Observation | None = None
    attempts: int = 1

    @property
    def failed(self) -> bool:
        return not self.ok


def blocked(reason: str, observed: Observation | None = None) -> ActionResult:
    """没做成（真人操作让行、元素不在、期望没出现）。"""
    return ActionResult(ok=False, reason=reason, observed=observed)


def done(observed: Observation | None = None, reason: str = "") -> ActionResult:
    return ActionResult(ok=True, reason=reason, observed=observed)
