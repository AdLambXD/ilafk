"""输入执行器：注入动作不能把自己人吓跑，也不该放过真人（不碰真机）。

真机 API（cursor_pos / key_pressed / idle_ms）和 time 都换成受控假实现，
手动调 _poll() 驱动监视器，等价于让轮询线程在两帧注入之间跑一遍。
"""

from typing import ClassVar

import pytest

from ilafk.core import input as input_mod
from ilafk.core import safety, win32
from ilafk.core.input import InputController
from ilafk.core.safety import ActionBlocked, RealInputWatcher, SafetyGate


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.events = []

    def move_abs(self, x, y):
        self.events.append(("move", x, y))

    def mouse_down(self, button="left"):
        self.events.append(("down", button))

    def mouse_up(self, button="left"):
        self.events.append(("up", button))

    def wheel(self, delta):
        self.events.append(("wheel", delta))

    def key_down(self, vk):
        self.events.append(("keydown", vk))

    def key_up(self, vk):
        self.events.append(("keyup", vk))


class FakeWindow:
    def __init__(self, size=(1000, 500)):
        self.size = size

    def to_screen(self, x, y):
        return x, y


def make(allow_escape=False):
    return InputController(backend=FakeBackend(), allow_escape=allow_escape)


def test_escape_is_refused():
    ctl = make()
    with pytest.raises(ActionBlocked):
        ctl.press("esc")
    assert not ctl.backend.events


def test_escape_allowed_when_explicit():
    ctl = make(allow_escape=True)
    ctl.press("esc", hold=0.0)
    assert ("keydown", 0x1B) in ctl.backend.events


def test_click_inside_forbidden_area_is_refused():
    ctl = make()
    ctl.bind(FakeWindow((1000, 500)))
    ctl.set_blocked([("加速", (0.4, 0.7, 0.6, 0.8))])
    with pytest.raises(ActionBlocked):
        ctl.click(500, 375)
    assert not [e for e in ctl.backend.events if e[0] == "down"]


def test_click_outside_forbidden_area_is_allowed():
    ctl = make()
    ctl.bind(FakeWindow((1000, 500)))
    ctl.set_blocked([("加速", (0.4, 0.7, 0.6, 0.8))])
    ctl.click(100, 100)
    assert ("down", "left") in ctl.backend.events


def test_blocklist_without_window_is_ignored():
    ctl = make()
    ctl.set_blocked([("加速", (0.0, 0.0, 1.0, 1.0))])
    ctl.click(10, 10)
    assert ("down", "left") in ctl.backend.events


# ---------------- 注入 vs 安全监视（模拟时间 + 模拟光标） ----------------
class FakeClock:
    """代替 time 模块：monotonic 和 sleep 共用一条时间线，测试瞬间跑完。"""

    def __init__(self, start=1000.0):
        self.t = start

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        if seconds and seconds > 0:
            self.t += float(seconds)


class FakeRng:
    def random(self):
        return 0.0  # 让 idle_micro_move 每次都真的动一下

    def uniform(self, a, b):
        return a


class _Plan:
    def __init__(self, points):
        self.points = points


class FakeHumanizer:
    def __init__(self, duration=0.2, points=12):
        self.rng = FakeRng()
        self.duration = duration
        self.points = points

    def plan_move(self, start, end):
        step = self.duration / self.points
        pts = []
        for i in range(1, self.points + 1):
            t = i / self.points
            pts.append(
                (
                    start[0] + (end[0] - start[0]) * t,
                    start[1] + (end[1] - start[1]) * t,
                    step,
                )
            )
        return _Plan(pts)

    def click_hold(self):
        return 0.06

    def micro_offset(self, radius=2.5):
        return 1.0, -1.0


class Sim:
    """模拟真机：光标位置 + 按键状态，tick() 就是监视线程跑一帧。"""

    def __init__(self, clock, watcher, gate=None):
        self.clock = clock
        self.watcher = watcher
        self.gate = gate
        self.cursor = (400, 300)
        self.buttons: dict[int, bool] = {}

    def cursor_pos(self):
        return self.cursor

    def key_pressed(self, vk):
        return bool(self.buttons.get(int(vk), False))

    def idle_ms(self):
        return 400

    def tick(self):
        self.clock.t += 0.002
        self.watcher._poll()
        if self.gate is not None:
            self.gate.ensure_can_act()


class SimBackend:
    name = "sim"
    BTN: ClassVar[dict[str, int]] = {
        "left": win32.VK_LBUTTON,
        "right": win32.VK_RBUTTON,
        "middle": win32.VK_MBUTTON,
    }

    def __init__(self, sim):
        self.sim = sim
        self.events = []

    def move_abs(self, x, y):
        self.events.append(("move", int(x), int(y)))
        self.sim.cursor = (int(x), int(y))
        self.sim.tick()

    def mouse_down(self, button="left"):
        self.events.append(("down", button))
        self.sim.buttons[self.BTN[button]] = True
        self.sim.tick()

    def mouse_up(self, button="left"):
        self.events.append(("up", button))
        self.sim.buttons[self.BTN[button]] = False
        self.sim.tick()

    def wheel(self, delta):
        self.events.append(("wheel", delta))
        self.sim.tick()

    def key_down(self, vk):
        self.events.append(("keydown", vk))
        self.sim.buttons[int(vk)] = True
        self.sim.tick()

    def key_up(self, vk):
        self.events.append(("keyup", vk))
        self.sim.buttons[int(vk)] = False
        self.sim.tick()


def make_session(monkeypatch, humanizer=None):
    clock = FakeClock()
    monkeypatch.setattr(safety, "time", clock)
    monkeypatch.setattr(input_mod, "time", clock)

    watcher = RealInputWatcher()
    gate = SafetyGate(watcher=watcher, require_foreground=False)
    sim = Sim(clock, watcher, gate)
    monkeypatch.setattr(win32, "cursor_pos", sim.cursor_pos)
    monkeypatch.setattr(win32, "key_pressed", sim.key_pressed)
    monkeypatch.setattr(win32, "idle_ms", sim.idle_ms)

    backend = SimBackend(sim)
    ctl = InputController(
        backend=backend,
        humanizer=humanizer or FakeHumanizer(),
        guard=gate.ensure_can_act,
    )
    ctl.on_inject = watcher.note_inject
    watcher._seed_state()
    return clock, watcher, sim, gate, backend, ctl


def settle(clock, watcher, gate, seconds=0.5):
    """动作结束、尾巴过期之后再看一帧：这时不该把刚才的注入翻成真人。"""
    clock.t += seconds
    watcher._poll()
    gate.ensure_can_act()


def test_idle_micro_move_is_not_real_input(monkeypatch):
    _clock, watcher, _sim, gate, _backend, ctl = make_session(monkeypatch)
    for _ in range(30):
        gate.ensure_can_act()
        ctl.idle_micro_move()
        watcher._poll()
        gate.ensure_can_act()
    assert watcher.last_real_ts == 0
    assert watcher.real_recent(700) is False


def test_300_injected_actions_never_look_like_real_input(monkeypatch):
    clock, watcher, _sim, gate, _backend, ctl = make_session(monkeypatch)
    kinds = ["move", "click", "press", "hotkey", "wheel"]
    actions = [kinds[i % len(kinds)] for i in range(300)]
    for idx in range(5, 300, 10):
        actions[idx] = "micro"  # 30 次空闲微动
    actions[150] = "long_move"  # 一次模拟 3 秒的长动作

    for i, kind in enumerate(actions):
        gate.ensure_can_act()
        if kind == "move":
            ctl.move_to(200 + i % 300, 160 + i % 200)
        elif kind == "click":
            ctl.click(220 + i % 200, 180 + i % 120)
        elif kind == "press":
            ctl.press("a")
        elif kind == "hotkey":
            ctl.hotkey("ctrl", "b")
        elif kind == "wheel":
            ctl.wheel(120)
        elif kind == "micro":
            ctl.idle_micro_move()
        else:  # long_move：30 个采样点、总时长 3 秒，超过 SELF_INJECT_GRACE_S
            ctl.humanizer.duration = 3.0
            ctl.humanizer.points = 30
            ctl.move_to(600, 450)
            ctl.humanizer.duration = 0.2
            ctl.humanizer.points = 12
        watcher._poll()
        gate.ensure_can_act()
        settle(clock, watcher, gate)

    gate.ensure_can_act()
    assert watcher.last_real_ts == 0
    assert watcher.real_recent(700) is False


def test_100_injected_moves_do_not_look_like_real_input(monkeypatch):
    """连续注入轨迹（每帧移动都 >4px）也不能被判成真人在拖鼠标。"""
    clock, watcher, _sim, gate, _backend, ctl = make_session(monkeypatch)
    for i in range(300):
        gate.ensure_can_act()
        ctl.move_to(50 + (i * 7) % 900, 50 + (i * 11) % 400)
        watcher._poll()
        settle(clock, watcher, gate)
    assert watcher.last_real_ts == 0
