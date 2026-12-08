"""矿点图标识别回归测试。

真机样本是 tests/fixtures/starmap_mines.png：从真人星图截图里裁的一小块，
里面有 9 个贴在计划圈边上的绿色矿点图标 + 基地标签，用来防止
「调阈值把识别调瞎了」这类回归。合成图测试则不依赖任何截图。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from ilafk.core import markers

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "starmap_mines.png"

GREEN = (110, 230, 130)  # BGR


def draw_glyph(canvas: np.ndarray, x: int, y: int, scale: float = 1.0) -> None:
    """画一个和游戏里同形状的图标：折角括号 + 一个短箭头。

    游戏里的图标是细线条，不是实心块，所以这里也用 line 画，
    填充率才对得上（实心块的填充率是 1.0，会被形状过滤挡掉）。
    """
    w = max(7, int(15 * scale))
    h = max(5, int(10 * scale))
    t = max(1, int(2 * scale))
    cv2.line(canvas, (x, y), (x + w // 2, y), GREEN, t)                   # 上横
    cv2.line(canvas, (x, y), (x, y + h), GREEN, t)                        # 左竖
    cv2.line(canvas, (x + w // 2 + 2, y + h // 2), (x + w, y + h // 2), GREEN, t)  # 箭头身
    cv2.line(canvas, (x + w - 2, y + h // 2), (x + w - t, y + h), GREEN, t)        # 箭头尾


def test_finds_glyphs_on_blank_canvas():
    canvas = np.zeros((400, 600, 3), np.uint8)
    spots = [(60, 80), (200, 150), (380, 300)]
    for x, y in spots:
        draw_glyph(canvas, x, y)
    icons = markers.find_icons(canvas)
    assert len(icons) == len(spots), [(i.x, i.y, i.w, i.h) for i in icons]
    for (x, y), icon in zip(
        sorted(spots, key=lambda p: (p[1], p[0])), sorted(icons, key=lambda i: (i.y, i.x)), strict=True
    ):
        assert abs(icon.cx - (x + 7)) <= 7
        assert abs(icon.cy - (y + 5)) <= 7


def test_ignores_dark_and_other_colors():
    canvas = np.zeros((300, 400, 3), np.uint8)
    # 暗绿：不满足亮度要求
    cv2.rectangle(canvas, (20, 20), (36, 30), (40, 90, 50), -1)
    # 纯蓝 / 纯红：不是绿色
    cv2.rectangle(canvas, (60, 20), (76, 30), (200, 60, 30), -1)
    cv2.rectangle(canvas, (100, 20), (116, 30), (40, 40, 220), -1)
    # 太大的绿色块：不是图标（面板/进度条）
    cv2.rectangle(canvas, (150, 100), (330, 200), GREEN, -1)
    assert markers.find_icons(canvas) == []


def test_ui_boxes_are_excluded():
    canvas = np.zeros((300, 400, 3), np.uint8)
    draw_glyph(canvas, 30, 30)     # 落在排除区里
    draw_glyph(canvas, 250, 200)   # 正常
    icons = markers.find_icons(canvas, ui_boxes=[(0, 0, 60, 60)])
    assert len(icons) == 1
    assert icons[0].cx > 100


def test_split_glyph_parts_are_merged():
    """图标被拆成两块（括号 + 箭头）时要合成一个，而不是报两个矿点。"""
    canvas = np.zeros((200, 300, 3), np.uint8)
    cv2.line(canvas, (50, 50), (58, 50), GREEN, 2)
    cv2.line(canvas, (50, 50), (50, 60), GREEN, 2)
    # 箭头：一个 6 像素高的 V，和游戏里图标右半边同尺寸
    cv2.line(canvas, (62, 53), (68, 56), GREEN, 2)
    cv2.line(canvas, (62, 60), (68, 56), GREEN, 2)
    icons = markers.find_icons(canvas)
    assert len(icons) == 1
    assert icons[0].w >= 15


def test_higher_resolution_frame_with_scale():
    """4K 这类更大的帧：图标同样变大，传对 scale 就还能按同一套阈值识别。"""
    canvas = np.zeros((1200, 1920, 3), np.uint8)
    draw_glyph(canvas, 200, 300, scale=1.5)
    scale = 1920 / markers.REF_WIDTH
    assert len(markers.find_icons(canvas, scale=scale)) == 1


@pytest.mark.skipif(not FIXTURE.exists(), reason="缺少真机星图样本")
def test_real_starmap_fixture():
    image = cv2.imdecode(np.fromfile(str(FIXTURE), dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    height, width = image.shape[:2]
    icons = markers.find_icons(image, markers.default_ui_boxes(width, height))
    # 这一小块里有 9 个矿点图标；允许上下浮动，但不能一个都找不到，也不能满屏乱框
    assert 7 <= len(icons) <= 12, [(i.x, i.y, i.w, i.h) for i in icons]
    for icon in icons:
        assert 5 <= icon.w <= 30
        assert 3 <= icon.h <= 20
