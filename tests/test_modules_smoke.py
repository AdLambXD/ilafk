"""用假上下文把每个模块真的构造一遍、跑一轮 tick。

这类测试很便宜，但能兜住"改了 __init__ 顺序 / 属性没初始化"这种
启动即崩的问题——真机上就是它让整个进程起不来。
"""

from __future__ import annotations

import types

import pytest

from ilafk.core.capture import Frame
from ilafk.core.config import Config
from ilafk.core.pages import PageDetector
from ilafk.modules import build_modules


class FakeWindow:
    hwnd = 1
    size = (2560, 1600)
    origin = (0, 0)
    is_foreground = True

    def to_screen(self, x, y):
        return x, y

    def activate(self):
        return True


class FakeCapturer:
    def __init__(self, frame=None):
        self.frame = frame

    def grab(self, window=None):
        return self.frame


class FakeSafety:
    def __init__(self):
        self.progress = 0

    def mark_progress(self):
        self.progress += 1

    def ensure_can_act(self):
        return None


class FakeInput:
    def __init__(self):
        self.clicks = []

    def bind(self, window):
        return None

    def click(self, x, y):
        self.clicks.append((x, y))

    def move_to(self, x, y, humanize=True):
        return None


class FakeOcr:
    def read(self, *args, **kwargs):
        return []


def make_ctx(frame=None):
    cfg = Config()
    return types.SimpleNamespace(
        app=None,
        config=cfg,
        capturer=FakeCapturer(frame),
        input=FakeInput(),
        humanizer=None,
        safety=FakeSafety(),
        ocr=FakeOcr(),
        pages=PageDetector(),
        state=None,
        hud=None,
        window_locator=lambda: FakeWindow(),
        window=lambda: FakeWindow(),
    )


def test_all_modules_construct_and_tick():
    ctx = make_ctx()
    modules = build_modules(ctx)
    assert {"upgrade", "minescan", "keymap"} <= set(modules)
    for module in modules.values():
        assert module.status()
        module.tick()  # 默认关闭，tick 不应该做任何事
        assert module.enabled is False


@pytest.mark.parametrize("path,fragments", [
    ("probe_20261207_233830.png", ["基地主界面"]),
    ("probe_20261207_231239.png", ["一键升级", "dry-run"]),
    ("probe_20261207_231342.png", ["面板", "dry-run"]),
])
def test_upgrade_module_states_on_real_frames(path, fragments):
    from pathlib import Path

    import cv2
    import numpy as np

    from ilafk.modules.upgrade import UpgradeModule

    file = Path(__file__).resolve().parents[1] / "reports" / path
    if not file.exists():
        pytest.skip(f"缺少真实截图 {path}")
    image = cv2.imdecode(np.fromfile(str(file), dtype=np.uint8), cv2.IMREAD_COLOR)
    frame = Frame(image, 0.0, (0, 0, image.shape[1], image.shape[0]), "file")

    ctx = make_ctx(frame)
    module = UpgradeModule(ctx)
    module.dry_run = True
    module.tick()
    status = module.status()
    for fragment in fragments:
        assert fragment in status


def test_upgrade_module_waits_on_unknown_page():
    from ilafk.modules.upgrade import UpgradeModule

    image = __import__("numpy").zeros((1600, 2560, 3), dtype="uint8")
    frame = Frame(image, 0.0, (0, 0, 2560, 1600), "fake")
    module = UpgradeModule(make_ctx(frame))
    module.tick()
    assert "不认识" in module.status() or "unknown" in module.status()
