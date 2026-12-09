"""卡片 OCR：等级文字里的竖杠噪声、名字前后粘的边框。

真机来源：扩建面板「扩建条件」两张卡片并排，OCR 读成
  「通用港口3 113/4」「主力舰生产线l 10/5」
等级条的竖杠被认成 1，名字右边粘了个 l。不处理的话：
  - 名字被过滤掉 → 必升清单只剩一栋 → 另一栋排队时机器人以为没活干
  - 等级读不出 → 条件永远判成"没满足"，扩建永远不点
"""

from __future__ import annotations

import pytest

from ilafk.core.uimap import clean_card_name, parse_card_level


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
