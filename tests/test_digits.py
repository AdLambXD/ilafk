"""基地等级数字模板匹配测试。"""

from __future__ import annotations

import cv2
import numpy as np

from ilafk.core.digits import DigitReader


def draw_digit(number: int) -> np.ndarray:
    image = np.zeros((80, 60, 3), np.uint8)
    cv2.putText(
        image, str(number), (6, 66), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (200, 200, 200), 4, cv2.LINE_AA
    )
    return image


def test_reads_matching_digit(tmp_path):
    reader = DigitReader(tmp_path)
    for number in (2, 5, 6):
        reader.save_digit(draw_digit(number), number)
    assert reader.numbers == [2, 5, 6]

    scene = np.zeros((200, 200, 3), np.uint8)
    scene[40:120, 60:120] = draw_digit(5)
    box = (60, 40, 120, 120)
    number, score = reader.read(scene, box)
    assert number == 5 and score > 0.9


def test_unknown_when_no_template_matches(tmp_path):
    reader = DigitReader(tmp_path)
    reader.save_digit(draw_digit(2), 2)
    scene = np.zeros((200, 200, 3), np.uint8)
    # 画面是噪声，不该硬认成 2
    rng = np.random.default_rng(0)
    scene[:] = rng.integers(0, 255, scene.shape, dtype=np.uint8)
    number, _score = reader.read(scene, (40, 40, 140, 140))
    assert number is None


def test_identical_templates_are_ambiguous(tmp_path):
    reader = DigitReader(tmp_path)
    same = draw_digit(3)
    reader.save_digit(same, 3)
    reader.save_digit(same, 4)
    scene = np.zeros((160, 160, 3), np.uint8)
    scene[40:120, 50:110] = same
    number, _score = reader.read(scene, (50, 40, 110, 120))
    assert number is None  # 两个模板一样，分不出来就宁可不认


def test_empty_directory_returns_none(tmp_path):
    reader = DigitReader(tmp_path / "missing")
    scene = np.zeros((100, 100, 3), np.uint8)
    assert reader.read(scene, (10, 10, 90, 90)) == (None, 0.0)
