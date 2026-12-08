"""用真实截图做离线回归：页面识别 / 面板判定 / 按钮可点性。

截图在 reports/（真机抓的），没有就跳过——不联网、不碰游戏。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from ilafk.core.capture import Frame
from ilafk.core.pages import PageDetector, PageKind

REPORTS = Path(__file__).resolve().parents[1] / "reports"

BASE_MAIN = REPORTS / "probe_20261207_233830.png"   # 3D 基地主界面
BASE_BUILD = REPORTS / "probe_20261207_231239.png"  # 基地建设页
PANEL = REPORTS / "probe_20261207_231342.png"       # 一键升级面板


def load(path: Path) -> Frame:
    if not path.exists():
        pytest.skip(f"缺少真实截图 {path.name}")
    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    return Frame(img, 0.0, (0, 0, img.shape[1], img.shape[0]), "file")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (BASE_MAIN, PageKind.BASE_MAIN),
        (BASE_BUILD, PageKind.BASE_BUILD),
        (PANEL, PageKind.UPGRADE_PANEL),
    ],
)
def test_page_detection(path: Path, expected: PageKind):
    frame = load(path)
    detection = PageDetector().detect(frame, None)
    assert detection.kind is expected
    assert detection.score > 0.9


def test_pages_are_distinguishable():
    detector = PageDetector()
    kinds = {
        detector.detect(load(p), None).kind for p in (BASE_MAIN, BASE_BUILD, PANEL) if p.exists()
    }
    assert len(kinds) == len([p for p in (BASE_MAIN, BASE_BUILD, PANEL) if p.exists()])
