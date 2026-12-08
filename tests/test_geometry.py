from ilafk.core.geometry import Box, norm_to_px, px_to_norm

import pytest


def test_box_roundtrip():
    box = Box(0.1, 0.2, 0.3, 0.4)
    assert box.to_px(1000, 500) == (100, 100, 300, 200)
    assert box.center == pytest.approx((0.2, 0.3))


def test_box_from_px():
    box = Box.from_px(100, 50, 300, 250, 1000, 500)
    assert box.x1 == 0.1 and box.y1 == 0.1
    assert box.x2 == 0.3 and box.y2 == 0.5


def test_norm_px_roundtrip():
    nx, ny = px_to_norm(640, 360, 1280, 720)
    assert norm_to_px(nx, ny, 1280, 720) == (640, 360)
