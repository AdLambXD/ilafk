"""按钮文字判定：只认「升级/建造」，加速只给必升建筑。"""

from __future__ import annotations

import pytest

from ilafk.modules.upgrade import UpgradeModule

clean = UpgradeModule._clean_label
is_upgrade = UpgradeModule._is_upgrade_label
is_accel = UpgradeModule._is_accel_label


@pytest.mark.parametrize("label", ["升级", "建造", "升级 / 建造", " 升级 ", "口升级"])
def test_upgrade_labels(label):
    assert is_upgrade(label)


@pytest.mark.parametrize("label", ["加速", "口加速", "在建造", "", "读不出", "强化"])
def test_not_upgrade_labels(label):
    # 「在建造」是 OCR 噪声或别的状态：宁可漏一次升级，也不能点错
    assert not is_upgrade(label)


@pytest.mark.parametrize("label", ["加速", "口加速", "加速×"])
def test_accel_labels(label):
    assert is_accel(label)


@pytest.mark.parametrize("label", ["升级", "建造", "", "强化"])
def test_not_accel_labels(label):
    assert not is_accel(label)


def test_clean_label_drops_noise():
    assert clean("加 速×1") == "加速"
    assert clean("") == ""
