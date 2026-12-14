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


# ---------------- 兜底：系统空闲时间被重置 ----------------
# 真机踩点：16:25:47 没人操作也报「检测到真人操作，让行」。原因是旧兜底拿
# "idle 读数很小"当判据，而游戏自己产生输入事件（回中光标）同样会把 idle 归零；
# POLL_S=8ms 比 12ms 判定窗还密，一个事件会被连着好几轮读到，所以"连续两次都很小"
# 也挡不住。
#
# 新判据看"重置"：idle 比上一轮明显倒退才算新事件，且要在一个窗口里出现两次
# （相隔 >= REPEAT_MIN_GAP_S）才认人。这两种方向都必须测：漏报会把真人当成自己，
# 误报会让机器人一晚上都在"让行"。


class _Clock:
    """可控的单调时钟：只给 `safety.time.monotonic` 用。"""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _patch_idle_sequence(monkeypatch, seq):
    """`idle_ms` 按顺序吐；序列用完后停在最后一个值（真机上它会一直变大）。"""
    state = {"i": 0}

    def _idle() -> int:
        index = min(state["i"], len(seq) - 1)
        state["i"] = index + 1
        return seq[index]

    monkeypatch.setattr(win32, "idle_ms", _idle)


def _drive(monkeypatch, seq, *, step_s, polls, inject=None, command_pos=None):
    """驱动 `_poll`：固定光标、可控时钟、按序列喂 idle。返回 watcher。"""
    from ilafk.core import safety as safety_mod

    watcher = RealInputWatcher()
    clock = _Clock()
    monkeypatch.setattr(safety_mod, "time", clock)
    monkeypatch.setattr(win32, "cursor_pos", lambda: (500, 500))
    monkeypatch.setattr(win32, "key_pressed", lambda vk: False)
    _patch_idle_sequence(monkeypatch, seq)
    watcher._last_pos = (500, 500)
    if inject is not None:
        watcher.note_inject(grace_s=inject, pos=command_pos or (500, 500))
    for _ in range(polls):
        watcher._poll()
        clock.advance(step_s)
    return watcher


def test_single_idle_reset_is_not_real(monkeypatch):
    """单个输入事件（idle 只归零一次）：游戏自己也会制造，不能算真人。"""
    watcher = _drive(monkeypatch, [30, 2, 10, 18, 26, 34], step_s=0.008, polls=6)
    assert watcher.real_recent(700) is False


def test_sustained_idle_resets_are_real(monkeypatch):
    """持续输入（滚轮一格一格、小键盘连按）：窗口内两次重置且隔够开 → 让行。"""
    watcher = _drive(monkeypatch, [30, 2, 30, 2, 30, 2], step_s=0.25, polls=6)
    assert watcher.real_recent(700) is True


def test_two_resets_too_close_are_one_event(monkeypatch):
    """相邻两轮读到同一个事件（只隔 0.05 秒）：并成一次，不能算真人。"""
    watcher = _drive(monkeypatch, [30, 2, 30, 2], step_s=0.05, polls=4)
    assert watcher.real_recent(700) is False


def test_idle_reset_at_command_position_is_not_real(monkeypatch):
    """光标刚被我们命令过：那个归零是游戏在响应我们自己的动作。"""
    watcher = _drive(
        monkeypatch,
        [30, 2, 30, 2, 30, 2],
        step_s=0.25,
        polls=6,
        inject=0.0,
        command_pos=(500, 500),
    )
    assert watcher.real_recent(700) is False


def test_idle_reset_inside_inject_window_is_not_real(monkeypatch):
    """注入尾巴里不管读到什么归零都不算真人（真人按键另有边沿判定）。"""
    from ilafk.core import safety as safety_mod

    watcher = _drive(monkeypatch, [30, 2, 30, 2, 30, 2], step_s=0.25, polls=6, inject=10.0)
    assert safety_mod.RealInputWatcher is RealInputWatcher  # 同一个类，只是 readability
    assert watcher.real_recent(700) is False


def test_numpad_keys_are_watched():
    """删掉"idle 很小"的宽窗后，小键盘要能被键盘边沿看到，不能变成聋子。"""
    watched = set(RealInputWatcher.KEY_VKS)
    for vk in (0x60, 0x61, 0x69, 0x6B, 0x6D, 0x6F):
        assert vk in watched
