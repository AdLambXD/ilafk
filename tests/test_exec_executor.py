"""`exec/executor.py`：一步动作做出去 + 核对（假控制器 / 假观察者 / 假时钟）。

三条"一次都没点"的路径都要验证：页面不对、元素不在、被真人打断。
坐标一律拿 `Element.center` / `Element.drag_points` 当答案，不硬编码数字。
"""

from __future__ import annotations

from ilafk.core.safety import ActionBlocked
from ilafk.core.uimap import Element, PageMap, UiMap
from ilafk.exec.actions import (
    KIND_CLICK,
    KIND_WAIT,
    MAX_WAIT_S,
    Action,
    Expect,
    click,
    drag,
    press,
)
from ilafk.exec.executor import Executor
from ilafk.ui.observation import PAGE_BASE_BUILD, PAGE_RECOVER, PAGE_STAR_MAP, Observation

WIDTH, HEIGHT = 1000, 500

# 基地建设页上的两个元素：一个按钮、一个拖拽区
SUBMIT_BOX = (0.4, 0.6, 0.6, 0.7)
DRAG_BOX = (0.5, 0.5, 0.6, 0.6)
DRAG_DX, DRAG_DY = -300, -40


class FakeFrame:
    def __init__(self, width: int = WIDTH, height: int = HEIGHT) -> None:
        self.width = width
        self.height = height
        self.ts = 0.0


class FakeGrab:
    """每次抓一帧预设的假帧，并数抓了几次。"""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    def __call__(self) -> FakeFrame:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return FakeFrame()


class FakeController:
    """记录每次注入；可以指定某个动作抛 `ActionBlocked` / 别的异常。

    抛异常时**不**记账：真实控制器拒点时键本来就按不下去，
    所以"一次都没点"断言的就是这份账本为空。
    """

    def __init__(self, block_on: str | None = None, error_on: str | None = None) -> None:
        self.calls: list[tuple] = []
        self.attempts = 0
        self.block_on = block_on
        self.error_on = error_on

    def _do(self, name: str, *args) -> None:
        self.attempts += 1
        if self.block_on == name:
            raise ActionBlocked("检测到真人操作")
        if self.error_on == name:
            raise RuntimeError("注入失败")
        self.calls.append((name, *args))

    def click(self, x: int, y: int) -> None:
        self._do("click", x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._do("drag", x1, y1, x2, y2)

    def press(self, key: str) -> None:
        self._do("press", key)

    @property
    def clicks(self) -> list[tuple]:
        return [call for call in self.calls if call[0] == "click"]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


class FakeObserver:
    """依次吐出预设观测；用完重复最后一帧（真实观测永远不会"没帧可读"）。"""

    def __init__(self, *observations: Observation) -> None:
        self.queued = list(observations) or [Observation()]
        self.calls = 0

    def observe(self, frame) -> Observation:
        self.calls += 1
        if len(self.queued) > 1:
            return self.queued.pop(0)
        return self.queued[0]


def make_uimap(tmp_path) -> UiMap:
    uimap = UiMap(tmp_path / "ui.toml")
    uimap.pages = {
        "基地建设": PageMap(
            name="基地建设",
            elements=[
                Element(name="expand_submit", type="button", box=SUBMIT_BOX),
                Element(name="view_drag", type="drag", box=DRAG_BOX, dx=DRAG_DX, dy=DRAG_DY),
            ],
        )
    }
    return uimap


def make(tmp_path, *, observations=None, controller=None, grab=None):
    """搭一套执行器 + 各个假件，返回 (executor, controller, observer, clock, grab)。"""
    controller = controller or FakeController()
    observer = FakeObserver(*(observations or [Observation(page=PAGE_BASE_BUILD)]))
    grab = grab or FakeGrab()
    clock = FakeClock()
    executor = Executor(
        controller,
        observer,
        make_uimap(tmp_path),
        grab,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    return executor, controller, observer, clock, grab


def make_uimap_element(name: str) -> Element:
    elements = {
        "expand_submit": Element(name="expand_submit", type="button", box=SUBMIT_BOX),
        "view_drag": Element(name="view_drag", type="drag", box=DRAG_BOX, dx=DRAG_DX, dy=DRAG_DY),
    }
    return elements[name]


def expected_center() -> tuple[int, int]:
    return make_uimap_element("expand_submit").center(WIDTH, HEIGHT)


# ---------------------------------------------------------------- 点击


def test_click_lands_on_element_center(tmp_path) -> None:
    executor, controller, observer, _, grab = make(tmp_path)
    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"), current=Observation(page=PAGE_BASE_BUILD))

    assert result.ok is True
    assert len(controller.clicks) == 1
    _, x, y = controller.clicks[0]
    want_x, want_y = expected_center()
    assert abs(x - want_x) <= 1 and abs(y - want_y) <= 1
    assert result.attempts == 1
    # 页面是传进来的，抓帧只为算坐标；动作后还要重新看一帧
    assert grab.calls == 2 and observer.calls == 1


def test_page_mismatch_never_clicks(tmp_path) -> None:
    executor, controller, observer, _, grab = make(tmp_path)
    result = executor.run(
        click(PAGE_BASE_BUILD, "expand_submit"), current=Observation(page=PAGE_STAR_MAP)
    )

    assert result.ok is False
    assert "页面不对" in result.reason
    assert result.attempts == 1
    # 一次都没点，连帧都不用抓
    assert controller.clicks == [] and controller.attempts == 0
    assert grab.calls == 0 and observer.calls == 0


def test_page_mismatch_from_live_observation_never_clicks(tmp_path) -> None:
    executor, controller, observer, _, grab = make(
        tmp_path, observations=[Observation(page=PAGE_STAR_MAP)]
    )
    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"))

    assert result.ok is False and "页面不对" in result.reason
    assert controller.clicks == [] and controller.attempts == 0
    assert observer.calls == 1 and grab.calls == 1


def test_unknown_element_never_clicks(tmp_path) -> None:
    executor, controller, _, _, _ = make(tmp_path)
    result = executor.run(click(PAGE_BASE_BUILD, "no_such_button"), current=Observation(page=PAGE_BASE_BUILD))

    assert result.ok is False
    assert result.reason == "ui.toml 里没有元素 no_such_button"
    assert controller.clicks == [] and controller.attempts == 0


def test_unregistered_page_never_clicks(tmp_path) -> None:
    executor, controller, _, _, _ = make(tmp_path)
    # 页面 slug 是对的（recover → 星系列表），但这份 ui.toml 里没登记这个页面
    result = executor.run(
        click(PAGE_RECOVER, "retry"), current=Observation(page=PAGE_RECOVER)
    )
    assert result.ok is False
    assert result.reason == "ui.toml 里没有页面 星系列表"
    assert controller.clicks == [] and controller.attempts == 0

    # 连页面都没给的点击：不知道去哪找元素，同样不点
    loose = executor.run(Action(kind=KIND_CLICK, target="expand_submit"))
    assert loose.ok is False
    assert loose.reason == "ui.toml 里没有页面 unknown"
    assert controller.clicks == [] and controller.attempts == 0


# ---------------------------------------------------------------- 让行 / 异常


def test_human_interrupt_blocks_instead_of_raising(tmp_path) -> None:
    executor, controller, *_ = make(tmp_path, controller=FakeController(block_on="click"))
    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"), current=Observation(page=PAGE_BASE_BUILD))

    assert result.ok is False
    assert "让行" in result.reason and "真人" in result.reason
    assert controller.clicks == []
    # 不重试：只尝试过一次
    assert controller.attempts == 1 and result.attempts == 1


def test_human_interrupt_on_key_press_never_clicks(tmp_path) -> None:
    executor, controller, *_ = make(tmp_path, controller=FakeController(block_on="press"))
    result = executor.run(press("space"))

    assert result.ok is False and "让行" in result.reason
    assert controller.clicks == [] and result.attempts == 1


def test_other_errors_are_swallowed(tmp_path) -> None:
    # 控制器炸了
    executor, controller, *_ = make(tmp_path, controller=FakeController(error_on="click"))
    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"), current=Observation(page=PAGE_BASE_BUILD))
    assert result.ok is False and "执行失败" in result.reason

    # 抓帧炸了
    executor, controller, _, _, _ = make(tmp_path, grab=FakeGrab(error=OSError("窗口没了")))
    result = executor.run(click(PAGE_BASE_BUILD, "expand_submit"))
    assert result.ok is False and "执行失败" in result.reason and "窗口没了" in result.reason
    assert controller.clicks == []

    # 观测炸了
    class BrokenObserver:
        def observe(self, frame):
            raise ValueError("识别崩了")

    executor = Executor(
        FakeController(), BrokenObserver(), make_uimap(tmp_path), FakeGrab(),
        sleep=FakeClock().sleep, clock=FakeClock().clock,
    )
    result = executor.run(Action(kind=KIND_WAIT, payload={"seconds": 0}))
    assert result.ok is False and "执行失败" in result.reason


# ---------------------------------------------------------------- 拖拽 / 按键 / 等待


def test_drag_uses_drag_points(tmp_path) -> None:
    executor, controller, _, _, _ = make(tmp_path)
    result = executor.run(drag(PAGE_BASE_BUILD, "view_drag"), current=Observation(page=PAGE_BASE_BUILD))

    assert result.ok is True
    assert len(controller.calls) == 1
    name, x1, y1, x2, y2 = controller.calls[0]
    assert name == "drag"
    start, end = make_uimap_element("view_drag").drag_points(WIDTH, HEIGHT)
    assert (x1, y1) == start and (x2, y2) == end
    assert (x2 - x1, y2 - y1) == (DRAG_DX, DRAG_DY)


def test_key_press_is_forwarded(tmp_path) -> None:
    executor, controller, _, _, _ = make(tmp_path)
    result = executor.run(press("space"))

    assert result.ok is True
    assert controller.calls == [("press", "space")]
    assert result.attempts == 1


def test_wait_action_sleeps_clamped_and_touches_nothing(tmp_path) -> None:
    executor, controller, _, clock, grab = make(tmp_path)
    # 直接造一个没被工厂夹过的秒数，验证执行器自己也夹
    result = executor.run(Action(kind=KIND_WAIT, payload={"seconds": 9999}))

    assert result.ok is True
    assert clock.sleeps == [MAX_WAIT_S]
    assert clock.now == MAX_WAIT_S
    assert controller.calls == [] and controller.attempts == 0
    assert grab.calls == 1  # 只抓了一帧来做"动作之后"的观测


# ---------------------------------------------------------------- 期望


def test_expect_satisfied_returns_the_observed_frame(tmp_path) -> None:
    before = Observation(page=PAGE_BASE_BUILD)
    after = Observation(page=PAGE_BASE_BUILD, texts={"materials": "扩建材料 3/5"})
    executor, controller, _, clock, _ = make(tmp_path, observations=[before, after])

    result = executor.run(
        click(PAGE_BASE_BUILD, "expand_submit"),
        expect=Expect(text="扩建材料", timeout_s=1.0),
    )

    assert result.ok is True
    assert result.observed is after
    assert "扩建材料" in result.reason
    assert clock.sleeps == []  # 第一次看就满足，不该白等
    assert len(controller.clicks) == 1


def test_expect_timeout_is_blocked(tmp_path) -> None:
    executor, controller, _, clock, _ = make(tmp_path, observations=[Observation(page=PAGE_BASE_BUILD)])
    result = executor.run(
        click(PAGE_BASE_BUILD, "expand_submit"),
        expect=Expect(text="永远等不到", timeout_s=1.0),
    )

    assert result.ok is False
    assert result.reason.startswith("期望没出现：超时")
    assert result.observed is None
    assert result.attempts == 1
    assert clock.now == 1.0  # 假时间只走到超时，没有真睡
    assert len(controller.clicks) == 1  # 动作只做一次，等的是结果
