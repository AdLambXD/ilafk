import pytest

from ilafk.core.input import InputController
from ilafk.core.safety import ActionBlocked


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
