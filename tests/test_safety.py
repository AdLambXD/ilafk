"""输入监视的时间窗口逻辑（纯逻辑，不碰真机）。

真机 API（cursor_pos / key_pressed / idle_ms）全部 monkeypatch 掉，手动调
_poll() 驱动，模拟"我们注入的轨迹 / 游戏回中光标 / 真人动鼠标按键"。
"""

import pytest

from ilafk.core import win32
from ilafk.core.safety import ActionBlocked, RealInputWatcher, SafetyGate


def test_no_real_input_at_start():
    watcher = RealInputWatcher()
    assert watcher.real_recent(700) is False


def test_note_real_marks_recent():
    watcher = RealInputWatcher()
    watcher.note_real("mouse-move", "1,2")
    assert watcher.real_recent(700) is True


def test_inject_window_swallows_events(monkeypatch):
    watcher = RealInputWatcher()
    pos = [500, 500]
    # 不 monkeypatch 的话这个用例会读真机：本机此刻正好按着某个键（Shift/Ctrl）
    # 或鼠标键，`_poll` 就会记成真人输入，测试随机变红。
    _patch_inputs(monkeypatch, pos=pos, idle=300)
    watcher._last_pos = (500, 500)
    watcher.note_inject(0.05)
    watcher._poll()  # 窗口内：不应该把自己注入的动作记成真人
    assert watcher.real_recent(700) is False


def test_inject_window_expires():
    watcher = RealInputWatcher()
    watcher.note_inject(0.0)
    assert watcher._injected_until <= __import__("time").monotonic()


# ---------------- 光标：命令坐标 vs 真人 ----------------
def _patch_inputs(monkeypatch, *, pos, keys=None, idle=400):
    """把 win32 的三件套换成受控假实现；pos 用可变 list 方便逐帧改。"""
    keys = keys if keys is not None else {}
    monkeypatch.setattr(win32, "cursor_pos", lambda: (int(pos[0]), int(pos[1])))
    monkeypatch.setattr(win32, "key_pressed", lambda vk: bool(keys.get(int(vk), False)))
    monkeypatch.setattr(win32, "idle_ms", lambda: idle)


def test_two_frame_move_outside_command_positions_is_real(monkeypatch):
    watcher = RealInputWatcher()
    pos = [500, 500]
    _patch_inputs(monkeypatch, pos=pos, idle=300)
    watcher._last_pos = (500, 500)

    watcher._poll()
    assert watcher.real_recent(700) is False

    pos[0] += 30
    watcher._poll()  # 第一帧：先记账，还不能确定是不是真人
    assert watcher.real_recent(700) is False

    pos[0] += 30
    watcher._poll()  # 第二帧：连续两帧离开命令坐标且大幅位移 → 真人在拖鼠标
    assert watcher.real_recent(700) is True


def test_two_frame_move_raises_action_blocked(monkeypatch):
    watcher = RealInputWatcher()
    gate = SafetyGate(watcher=watcher, require_foreground=False)
    pos = [400, 400]
    _patch_inputs(monkeypatch, pos=pos, idle=300)
    watcher._last_pos = (400, 400)
    gate.ensure_can_act()  # 一开始没人动

    pos[1] += 40
    watcher._poll()
    pos[1] += 40
    watcher._poll()

    with pytest.raises(ActionBlocked) as exc:
        gate.ensure_can_act()
    assert "检测到真人操作，让行" in str(exc.value)


def test_move_within_command_position_tolerance_is_not_real(monkeypatch):
    watcher = RealInputWatcher()
    watcher.note_inject(grace_s=0.0, pos=(500, 500))  # 我们刚命令光标去这里
    pos = [500, 500]
    _patch_inputs(monkeypatch, pos=pos, idle=300)
    watcher._last_pos = (500, 500)

    # 其中 496→503 单帧位移 7px，但都还在命令坐标 ±4px 内 → 仍然算自己造成的
    for target in ((503, 500), (496, 500), (500, 504), (500, 496), (504, 504)):
        pos[0], pos[1] = target
        watcher._poll()
        assert watcher.real_recent(700) is False


def test_small_single_frame_move_is_not_real(monkeypatch):
    """单帧抖动 3px 不能直接判真人（以前任何一点位移都算）。"""
    watcher = RealInputWatcher()
    pos = [500, 500]
    _patch_inputs(monkeypatch, pos=pos, idle=300)
    watcher._last_pos = (500, 500)
    for _ in range(5):
        pos[0] += 3
        watcher._poll()
        assert watcher.real_recent(700) is False


# ---------------- 按键边沿 ----------------
def test_key_edge_is_real_immediately(monkeypatch):
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[500, 500], keys=keys, idle=300)
    watcher._seed_state()
    gate = SafetyGate(watcher=watcher, require_foreground=False)
    gate.ensure_can_act()

    keys[0x41] = True  # 真按下 A
    watcher._poll()

    with pytest.raises(ActionBlocked) as exc:
        gate.ensure_can_act()
    assert "检测到真人操作，让行" in str(exc.value)


def test_key_edge_during_inject_window_is_still_real(monkeypatch):
    """豁免窗口只挡我们自己注入的键，真人按键照样立刻让行。"""
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[500, 500], keys=keys, idle=300)
    watcher._seed_state()
    watcher.note_inject(grace_s=2.0)  # 窗口开着

    keys[0x42] = True
    watcher._poll()
    assert watcher.real_recent(700) is True


def test_injected_key_edge_is_not_real(monkeypatch):
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[500, 500], keys=keys, idle=300)
    watcher._seed_state()
    watcher.note_inject(grace_s=0.3, keys=(0x41,))

    keys[0x41] = True  # 我们自己按下的 A
    watcher._poll()
    assert watcher.real_recent(700) is False


def test_mouse_down_outside_command_positions_is_real(monkeypatch):
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[700, 700], keys=keys, idle=300)
    watcher.note_inject(grace_s=0.0, pos=(500, 500))  # 我们只命令过 (500,500)
    watcher._seed_state()

    keys[win32.VK_LBUTTON] = True  # 真人在别处按下鼠标
    watcher._poll()
    assert watcher.real_recent(700) is True


def test_mouse_down_is_real_even_during_inject_window(monkeypatch):
    """豁免窗口不该盖住真人的点击（我们自己按的键有单独记账）。"""
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[700, 700], keys=keys, idle=300)
    watcher._seed_state()
    watcher.note_inject(grace_s=2.0, pos=(500, 500))  # 动作中的豁免窗口开着

    keys[win32.VK_LBUTTON] = True
    watcher._poll()
    assert watcher.real_recent(700) is True


def test_injected_mouse_down_is_not_real_even_if_cursor_moved(monkeypatch):
    """我们注入的点击就算被游戏挪了光标，也不能算真人。"""
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[700, 700], keys=keys, idle=300)
    watcher._seed_state()
    watcher.note_inject(grace_s=0.3, pos=(500, 500), buttons=("left",))

    keys[win32.VK_LBUTTON] = True
    watcher._poll()
    assert watcher.real_recent(700) is False


def test_injected_click_at_command_position_is_not_real(monkeypatch):
    watcher = RealInputWatcher()
    keys: dict[int, bool] = {}
    _patch_inputs(monkeypatch, pos=[500, 500], keys=keys, idle=300)
    watcher.note_inject(grace_s=0.3, pos=(500, 500))
    watcher._seed_state()

    keys[win32.VK_LBUTTON] = True  # 我们自己在命令坐标上点击
    watcher._poll()
    assert watcher.real_recent(700) is False


def test_command_positions_are_capped(monkeypatch):
    watcher = RealInputWatcher()
    for i in range(50):
        watcher.note_inject(grace_s=0.0, pos=(i, i))
    assert len(watcher._command_positions) == RealInputWatcher.COMMAND_POS_KEEP
    # 最旧的已经挤掉，最新的还在
    assert (49, 49) in watcher._command_positions
    assert (0, 0) not in watcher._command_positions
