"""卡片 OCR：等级文字里的竖杠噪声、名字前后粘的边框。

真机来源：扩建面板「扩建条件」两张卡片并排，OCR 读成
  「通用港口3 113/4」「主力舰生产线l 10/5」
等级条的竖杠被认成 1，名字右边粘了个 l。不处理的话：
  - 名字被过滤掉 → 必升清单只剩一栋 → 另一栋排队时机器人以为没活干
  - 等级读不出 → 条件永远判成"没满足"，扩建永远不点
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from ilafk.core.uimap import UiMap, clean_card_name, parse_card_level, parse_card_timer


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3/4", (3, 4)),
        ("0/5", (0, 5)),
        ("5 / 5", (5, 5)),
        ("5／5", (5, 5)),
        # 等级条竖杠被读成 1
        ("113/4", (3, 4)),
        ("10/5", (0, 5)),
        ("111/4", (1, 4)),
        # 合法的两位数不能被截坏
        ("13/15", (13, 15)),
        # 认不出 / 不合理
        ("", None),
        ("升级", None),
        ("3/0", None),
        ("3/99", None),
    ],
)
def test_parse_card_level(text, expected):
    assert parse_card_level(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("通用港口3", "通用港口3"),
        ("主力舰生产线l", "主力舰生产线"),
        ("|通用港口3|", "通用港口3"),
        (" 通用港口3 ", "通用港口3"),
        ("舰队通讯中心  ", "舰队通讯中心"),
        ("", ""),
        ("|||", ""),
    ],
)
def test_clean_card_name(text, expected):
    assert clean_card_name(text) == expected


# ---------------------------------------------------------------- 卡片上的倒计时
# 真机来源：升级中的卡片上会多一行「⏱ 8:15:41」。读不到它，选卡阶段就不知道
# 这栋楼在升级，只能点进去、看到按钮写着「加速」、再退出来（白跑一趟）。


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("⏱ 00:59:43", 3583),
        ("8:15:41", 8 * 3600 + 15 * 60 + 41),
        ("12:34", 754),
        ("1:02:03:04", 93784),
        ("剩余 00:10:00", 600),
        # 不是倒计时：等级、名字、空
        ("2/4", None),
        ("113/4", None),
        ("通用港口4", None),
        ("", None),
        # 分/秒超范围的不认（宁可当没有倒计时）
        ("99:99", None),
        ("1:99:99", None),
    ],
)
def test_parse_card_timer(text, expected):
    assert parse_card_timer(text) == expected


@dataclass
class _Item:
    """和 `core.ocr.OcrItem` 同形（`read_cards` 只要 text/cx/cy）。"""

    text: str
    box: tuple[int, int, int, int]

    @property
    def cx(self) -> int:
        return (self.box[0] + self.box[2]) // 2

    @property
    def cy(self) -> int:
        return (self.box[1] + self.box[3]) // 2


class _Ocr:
    def __init__(self, items) -> None:
        self.items = list(items)

    def read(self, image, min_score: float = 0.0, **kwargs):
        return list(self.items)


class _Element:
    """整个画面就是卡片区：单测只验"名字配等级/时间"这段逻辑。"""

    def px(self, width: int, height: int) -> tuple[int, int, int, int]:
        return (0, 0, width, height)


class _Frame:
    def __init__(self, width: int = 2560, height: int = 1600) -> None:
        self.image = np.zeros((height, width, 3), dtype=np.uint8)


def _item(text: str, cx: int, cy: int, w: int = 90, h: int = 24) -> _Item:
    return _Item(text, (cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2))


def test_read_cards_attaches_upgrade_countdown():
    ocr = _Ocr(
        [
            _item("通用港口4", 400, 1280),
            _item("2/4", 520, 1280),
            _item("⏱ 00:59:43", 540, 1300),
            _item("仓库扩展", 900, 1365),
            _item("2/4", 1020, 1365),
        ]
    )
    rows = UiMap.read_cards(UiMap(), _Frame(), _Element(), ocr, scale=1.0)

    by_name = {row.name: row for row in rows}
    assert by_name["通用港口4"].remaining_s == 3583
    assert by_name["通用港口4"].cur == 2
    assert by_name["仓库扩展"].remaining_s is None


def test_read_cards_timer_text_is_not_a_card_name():
    """时间文字不能被当成一张卡片（否则会去点一个不存在的建筑）。"""
    ocr = _Ocr([_item("⏱ 00:59:43", 400, 1280)])
    assert UiMap.read_cards(UiMap(), _Frame(), _Element(), ocr, scale=1.0) == []
