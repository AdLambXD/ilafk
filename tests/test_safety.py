"""输入监视的时间窗口逻辑（纯逻辑，不碰真机）。"""

from ilafk.core.safety import RealInputWatcher


def test_no_real_input_at_start():
    watcher = RealInputWatcher()
    assert watcher.real_recent(700) is False


def test_note_real_marks_recent():
    watcher = RealInputWatcher()
    watcher.note_real("mouse-move", "1,2")
    assert watcher.real_recent(700) is True


def test_inject_window_swallows_events(monkeypatch):
    watcher = RealInputWatcher()
    watcher.note_inject(0.05)
    watcher._poll()  # 窗口内：不应该把自己注入的动作记成真人
    assert watcher.real_recent(700) is False


def test_inject_window_expires():
    watcher = RealInputWatcher()
    watcher.note_inject(0.0)
    assert watcher._injected_until <= __import__("time").monotonic()
