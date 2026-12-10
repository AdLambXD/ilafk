"""计时器读取的黄金样本 + 解析容错：真实帧底部栏里的两个倒计时药丸。

样本来源：真机现场截图 QQ_1796907564206.png（2560x1600，用户提供），
底部栏此刻是「通用港口4 01:14:06」「仓库扩展 01:09:13」，队列 2/2。

裁剪做法：只把 y ∈ [0.90, 1.0] 的整宽条带从原帧裁出来，贴到一张同样
2560x1600 的灰色画布的原位置上，存成 tests/fixtures/base_main_bar.png。
这样归一化坐标仍然有效（timer_zone 整块落在条带里 —— 它的上沿 0.905 > 0.90），
文件从几 MB 降到几百 KB。灰色画布顺带给了"这一帧没在扩建"的场景：
timer_expand 的框 [0.446, 0.868, 0.553, 0.919] 整个在条带之上，那里是纯灰。

真实数值（本帧）：4446 = 01:14:06，4153 = 01:09:13。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from ilafk.core.capture import Frame
from ilafk.core.ocr import OcrEngine, parse_seconds
from ilafk.core.paths import UI_MAP_FILE
from ilafk.core.uimap import Element, Timer, UiMap

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "base_main_bar.png"
PAGE = "基地主界面"
OWNER_PORT = "通用港口4"
OWNER_WAREHOUSE = "仓库扩展"
SECONDS = (4153, 4446)  # 排序后：仓库扩展 01:09:13、通用港口4 01:14:06
TOLERANCE_S = 5


def _load_frame() -> Frame:
    if not FIXTURE.exists():
        pytest.skip(f"缺少黄金样本 {FIXTURE.name}")
    image = cv2.imdecode(np.fromfile(str(FIXTURE), dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return Frame(image, 0.0, (0, 0, image.shape[1], image.shape[0]), "file")


@pytest.fixture(scope="module")
def frame() -> Frame:
    return _load_frame()


@pytest.fixture(scope="module")
def page():
    uimap = UiMap(UI_MAP_FILE)
    uimap.load(force=True)
    found = uimap.page(PAGE)
    assert found is not None, f"ui_map.toml 里没有「{PAGE}」页"
    return found


@pytest.fixture(scope="module")
def ocr():
    engine = OcrEngine.instance()
    if not engine.enabled:
        pytest.skip("未安装 OCR 依赖")
    return engine


@pytest.fixture(scope="module")
def build_timers(frame, page, ocr) -> list[Timer]:
    element = page.find("timer_zone")
    assert element is not None, "「基地主界面」缺少 timer_zone"
    timers = page.read_timers(frame, element, ocr)
    if not getattr(ocr, "enabled", False):
        # OCR 依赖缺失时 OcrEngine 会把自己关掉，读出来一律是空：那是环境问题，不是代码错
        pytest.skip("未安装 OCR 依赖")
    return timers


def test_timer_zone_elements_are_declared(page):
    """断言 0：配置里两种计时器都在，盒子和实测一致（坐标写错的话后面全是空谈）。"""
    expand = page.find("timer_expand")
    zone = page.find("timer_zone")
    assert expand is not None and expand.type == "timer" and expand.optional is True
    assert zone is not None and zone.type == "timers"
    assert zone.box == pytest.approx((0.545, 0.905, 0.905, 0.995), abs=1e-3)
    assert expand.box == pytest.approx((0.446, 0.868, 0.553, 0.919), abs=1e-3)
    # 只读区：绝不带 to，也永远不可点
    assert zone.to is None and expand.to is None
    assert not zone.clickable and not expand.clickable


def test_reads_two_build_pills(build_timers):
    """断言 A：这一帧必须读出恰好 2 个建筑升级计时。"""
    assert len(build_timers) == 2, [(t.raw, t.owner) for t in build_timers]
    assert all(timer.kind == "build" for timer in build_timers)
    assert all(timer.owner is not None for timer in build_timers)


def test_owners_are_building_names(build_timers):
    """断言 B：OWNER 是药丸上的建筑名（OCR 中文有噪声，用"包含"比）。"""
    owners = [(timer.owner or "").replace(" ", "") for timer in build_timers]
    assert any(OWNER_PORT in owner for owner in owners), owners
    assert any(OWNER_WAREHOUSE in owner for owner in owners), owners


def test_seconds_match_the_frame(build_timers):
    """断言 C：01:14:06 = 4446、01:09:13 = 4153（±5 秒容 OCR 抖动）。"""
    seconds = sorted(timer.seconds for timer in build_timers if timer.seconds is not None)
    assert len(seconds) == 2, [t.raw for t in build_timers]
    assert seconds == pytest.approx(list(SECONDS), abs=TOLERANCE_S)


def test_raw_is_kept_verbatim(build_timers):
    """断言 D：raw 永远保留 OCR 原文，方便读不出秒数时人工对账。"""
    assert all(timer.raw.startswith("01:") for timer in build_timers), [t.raw for t in build_timers]
    assert all(timer.id for timer in build_timers)


def test_no_expand_timer_in_this_frame(frame, page, ocr):
    """断言 E：这一帧没在扩建，固定框是装饰图 → 空列表，不是异常，也不是猜出来的 0。"""
    element = page.find("timer_expand")
    assert element is not None
    assert page.read_timers(frame, element, ocr) == []


def test_empty_region_returns_empty_list(page, ocr):
    """读不到就返回 []，绝不抛异常：整块灰的框、越界的框都一样。"""
    gray = np.full((1600, 2560, 3), 128, np.uint8)
    blank = Frame(gray, 0.0, (0, 0, 2560, 1600), "file")
    for element in (
        Element("timer_gray", "timer", (0.1, 0.1, 0.3, 0.2)),
        Element("timers_gray", "timers", (0.545, 0.905, 0.905, 0.995)),
        Element("timers_bad", "timers", (0.0, 0.0, 1.0, 1.0)),  # 全是灰也算空
        Element("text_ignored", "text", (0.0, 0.0, 1.0, 1.0)),  # 别的类型直接不算
    ):
        assert page.read_timers(blank, element, ocr) == []


def test_timer_types_and_format_survive_roundtrip(tmp_path):
    """新类型和新字段要能存盘再读回来，否则校准中心一保存就把它们抹掉。"""
    uimap = UiMap(tmp_path / "ui_map.toml")
    page = uimap.page(PAGE, create=True)
    page.elements.append(Element("timer_expand", "timer", (0.446, 0.868, 0.553, 0.919), optional=True))
    page.elements.append(Element("timer_zone", "timers", (0.545, 0.905, 0.905, 0.995), format="dhms"))
    uimap.save()

    loaded = UiMap(tmp_path / "ui_map.toml")
    loaded.load(force=True)
    elements = loaded.pages[PAGE].elements
    assert [(e.name, e.type) for e in elements] == [("timer_expand", "timer"), ("timer_zone", "timers")]
    assert elements[0].optional is True and elements[0].format == "hms"
    assert elements[1].format == "dhms"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("01:14:06", 4446),
        ("01:09:13", 4153),
        ("1:4:6", 3846),  # 前导零全丢
        ("O1:14:O6", 4446),  # O 被读成字母
        ("0l:14:06", 4446),  # 1 被读成小写 L
        ("01：14：06", 4446),  # 中文冒号
        ("０１:１４:０６", 4446),  # 全角数字
        ("通用港口4 01:14:06", 4446),  # 名字和时间粘在一起
        ("14:06", 846),  # 只剩两段按 分:秒
        ("00:00:00", 0),  # 到期：0 不是 None
        ("快速", None),
    ],
)
def test_parse_seconds_tolerates_ocr_noise(text, expected):
    assert parse_seconds(text) == expected
