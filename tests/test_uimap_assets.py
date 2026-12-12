"""`assets/ui.toml` 引用的模板图必须真的存在，而且不能是一块纯色。

踩过的坑（2026-12-12）：面板没打开时从那一帧抠图，抠到的是纯黑背景（灰度标准差 0.3）。
`TM_CCOEFF_NORMED` 对常量图没有梯度，任何位置都能匹配到 ~1.0 —— 模板"处处命中"，
`present` 就永远是真。这类错误不会让测试变红，只会让机器人对着空气点，所以单独守一条。
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from ilafk.core.paths import TEMPLATES, UI_MAP_FILE
from ilafk.core.uimap import UiMap

# 纯色块的标准差远低于这个值；真按钮/图标/文字都在 20 以上。
MIN_STD = 5.0

# 四角标定用的截图带绿色标注框，抠出来可能整块偏色，不参与这条检查。
SKIP_PREFIX = "cal_"


@pytest.fixture(scope="module")
def uimap() -> UiMap:
    uimap = UiMap(UI_MAP_FILE)
    uimap.load()
    return uimap


def _referenced(uimap: UiMap) -> list[tuple[str, str]]:
    out = []
    for page in uimap.pages.values():
        for element in page.elements:
            if element.template:
                out.append((f"{page.name}/{element.name}", element.template))
    return out


def test_every_referenced_template_exists(uimap: UiMap) -> None:
    refs = _referenced(uimap)
    assert refs, "ui.toml 里一个模板引用都没有，检查路径是不是读错了"
    missing = [f"{owner} -> {stem}.png" for owner, stem in refs
               if not (TEMPLATES / f"{stem}.png").exists()]
    assert missing == [], f"ui.toml 引用了不存在的模板图: {missing}"


def test_no_flat_template(uimap: UiMap) -> None:
    flat = []
    for owner, stem in _referenced(uimap):
        if stem.startswith(SKIP_PREFIX) and "anchor" in stem:
            continue
        path = TEMPLATES / f"{stem}.png"
        if not path.exists():
            continue  # 上一条测试负责报缺失
        image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None or image.size == 0:
            flat.append(f"{owner} -> {stem}.png（读不出）")
            continue
        std = float(image.std())
        if std < MIN_STD:
            flat.append(f"{owner} -> {stem}.png（std={std:.1f}，阈值 {MIN_STD}）")
    assert flat == [], "模板是纯色块，匹配分会处处为 1.0: " + "; ".join(flat)
