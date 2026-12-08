"""升本决策逻辑的离线测试。

这套测试的价值在于：**不用开游戏**就能验证「队列满时绝不点按钮」这条铁律。
真机上"队列满还在一遍遍点"是最典型的挂机事故，所以决策被抽成了纯函数。
"""

from __future__ import annotations

import pytest

from ilafk.modules.upgrade import (
    Step,
    View,
    decide,
    parse_queue_text,
    queue_is_full,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1/2", (1, 2)),
        ("2/2", (2, 2)),
        ("0/2", (0, 2)),
        ("1 / 2", (1, 2)),
        ("1／2", (1, 2)),
        ("2|2", (2, 2)),
        ("建造队列 1/2", (1, 2)),
        ("", None),
        ("没有数字", None),
        ("3/2", None),      # 超过总数：OCR 读错，不能信
        ("1/0", None),      # 总数为 0：不合理
    ],
)
def test_parse_queue_text(text, expected):
    assert parse_queue_text(text) == expected


def test_queue_is_full_is_tri_state():
    assert queue_is_full((2, 2)) is True
    assert queue_is_full((1, 2)) is False
    # 读不到 ≠ 空位，必须是 None
    assert queue_is_full(None) is None


@pytest.mark.parametrize(
    "view,queue,expected",
    [
        # 面板开着：先处理面板，别的都不管
        (View.PANEL, (1, 2), Step.HANDLE_PANEL),
        (View.PANEL, None, Step.HANDLE_PANEL),
        # 建筑列表：队列满就收起回全景（全景才有倒计时），不满才点一键升级
        (View.BUILD_LIST, (2, 2), Step.COLLAPSE),
        (View.BUILD_LIST, (1, 2), Step.OPEN_PANEL),
        (View.BUILD_LIST, (0, 2), Step.OPEN_PANEL),
        (View.BUILD_LIST, None, Step.OPEN_PANEL),
        # 只有区域建筑卡片（本账号没有一键升级）：底部坐标是卡片，永远不点
        (View.LIST_NO_ONEKEY, (2, 2), Step.WAIT_NO_ONEKEY),
        (View.LIST_NO_ONEKEY, (1, 2), Step.WAIT_NO_ONEKEY),
        (View.LIST_NO_ONEKEY, None, Step.WAIT_NO_ONEKEY),
        # 全景：满就等，不满就展开列表
        (View.BASE_3D, (2, 2), Step.WAIT_FULL),
        (View.BASE_3D, (1, 2), Step.EXPAND_LIST),
        (View.BASE_3D, None, Step.EXPAND_LIST),
        # 基地主界面：只有底部页签可点
        (View.BASE_MAIN, (2, 2), Step.EXPAND_LIST),
        (View.BASE_MAIN, None, Step.EXPAND_LIST),
        # 认不出的页面：只等不动
        (View.OTHER, (0, 2), Step.WAIT),
        (View.OTHER, None, Step.WAIT),
    ],
)
def test_decide(view, queue, expected):
    assert decide(view, queue) == expected


def test_full_queue_never_leads_to_clicking_upgrade():
    """回归：队列满时任何视图都不允许出现 OPEN_PANEL。"""
    for view in View:
        if view is View.PANEL:
            continue
        assert decide(view, (2, 2)) is not Step.OPEN_PANEL
