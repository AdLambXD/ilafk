"""升本决策逻辑的离线测试。

这套测试的价值在于：**不用开游戏**就能验证「队列满时绝不点按钮」这条铁律。
真机上"队列满还在一遍遍点"是最典型的挂机事故，所以决策被抽成了纯函数。
"""

from __future__ import annotations

import pytest

from ilafk.modules.upgrade import (
    Card,
    Step,
    View,
    choose_card,
    decide,
    detail_action,
    is_building_card,
    names_match,
    parse_queue_text,
    pick_button_box,
    queue_is_full,
    queue_watch_step,
    strict_must_build,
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


def test_queue_watch_polls_then_goes_back():
    """队列满 → 主界面每 5 秒看一次；有一个空位就回建设页。"""
    assert queue_watch_step((2, 2)) == "wait"
    assert queue_watch_step((1, 2)) == "back_to_build"
    assert queue_watch_step((0, 2)) == "back_to_build"
    # 读不出队列：先等几轮，连续读不出就回建设页直接看卡片，别在主界面干等
    assert queue_watch_step(None, 0) == "wait"
    assert queue_watch_step(None, 2) == "wait"
    assert queue_watch_step(None, 3) == "back_to_build"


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
        # 只有区域建筑卡片（本账号没有一键升级）：点卡片进详情
        (View.LIST_NO_ONEKEY, (2, 2), Step.OPEN_BUILDING),
        (View.LIST_NO_ONEKEY, (1, 2), Step.OPEN_BUILDING),
        (View.LIST_NO_ONEKEY, None, Step.OPEN_BUILDING),
        # 建筑详情：点强化
        (View.DETAIL, None, Step.DETAIL_ACTION),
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


@pytest.mark.parametrize(
    "view,expected",
    [
        (View.LIST_NO_ONEKEY, Step.WAIT_NO_ONEKEY),
        (View.DETAIL, Step.LEAVE_DETAIL),
    ],
)
def test_decide_with_enhance_disabled(view, expected):
    """关掉逐建筑强化后，这两种视图都不许点建筑/强化。"""
    assert decide(view, None, enhance=False) == expected


def test_full_queue_never_leads_to_clicking_upgrade():
    """回归：队列满时任何视图都不允许出现 OPEN_PANEL。"""
    for view in View:
        if view is View.PANEL:
            continue
        assert decide(view, (2, 2)) is not Step.OPEN_PANEL


def test_card_upgradable_when_level_unknown():
    assert Card("未知建筑", 0, 0).upgradable is True
    assert Card("满级建筑", 0, 0, cur=4, total=4).upgradable is False
    assert Card("可升建筑", 0, 0, cur=2, total=4).upgradable is True
    assert Card("满级建筑", 0, 0, cur=4, total=4).label == "满级建筑 4/4"


def test_choose_card_order_skip_locked_targets():
    cards = [
        Card("贸易管理中心", 100, 100, cur=1, total=1),
        Card("通用港口2", 200, 200, cur=2, total=4),
        Card("综合工厂", 300, 300, cur=3, total=3),
        Card("维护设备", 400, 400, cur=0, total=3),
    ]
    # 默认：按视觉顺序挑第一张能升的（贸易管理中心已满级）
    assert choose_card(cards).name == "通用港口2"
    # 路线优先
    assert choose_card(cards, order=["维护设备", "通用港口2"]).name == "维护设备"
    # 跳过的、锁定的不点
    assert choose_card(cards, skip={"通用港口2"}).name == "维护设备"
    assert choose_card(cards, locked=["维护设备"], skip={"综合工厂"}).name == "通用港口2"
    # 严格模式：路线没命中就不点；非严格模式回退到第一张能升的
    assert choose_card(cards, order=["不存在的建筑"], strict=True) is None
    assert choose_card(cards, order=["不存在的建筑"]).name == "通用港口2"
    # 到目标等级不再点
    assert (
        choose_card(
            cards,
            targets={"通用港口2": 2},
            skip={"维护设备", "综合工厂", "贸易管理中心"},
        )
        is None
    )


@pytest.mark.parametrize(
    ("level_ratio", "enhance_ratio", "expected"),
    [
        (0.66, 0.00, "level"),      # 可升级
        (0.64, 0.65, "level"),      # 两个都能点：先升级
        (0.02, 0.65, "enhance"),    # 只能强化
        (0.00, 0.03, "none"),       # 已满级「等级达到上限」
        (0.00, 0.00, "none"),       # 建造计时中
    ],
)
def test_detail_action_priority(level_ratio, enhance_ratio, expected):
    assert detail_action(level_ratio, enhance_ratio) == expected


@pytest.mark.parametrize(
    ("stats", "expected"),
    [
        # 真机实测的「升级」按钮：(400,883) 348x78，面积 24165，填充 0.89
        ([(0, 0, 348, 78, 24165)], (0, 0, 348, 78)),
        # 「等级达到上限」的单个字块（宽高比≈1）不能当成按钮
        ([(0, 0, 42, 42, 818)], None),
        # 文字条：宽但填充率极低（只有笔画）
        ([(0, 0, 500, 50, 6000)], None),
        # 太小（图标）
        ([(0, 0, 50, 50, 2000)], None),
        # 多个里挑面积最大的
        (
            [(0, 0, 120, 40, 3200), (0, 100, 348, 78, 24165)],
            (0, 100, 348, 78),
        ),
        # 空
        ([], None),
    ],
)
def test_pick_button_box(stats, expected):
    assert pick_button_box(stats) == expected


def test_must_build_never_falls_back_to_other_buildings():
    """扩建面板给了必升清单时：清单里的都升不动就等，不许去点别的建筑。"""
    cards = [
        Card("舰队通讯中心", 100, 100, cur=0, total=5),
        Card("通用港口3", 200, 200, cur=1, total=4),
        Card("主力舰生产线", 300, 300, cur=0, total=5),
    ]
    missing = ["主力舰生产线", "通用港口3"]

    # 必升建筑都可点 → 按必升顺序来
    assert choose_card(cards, order=missing, strict=True).name == "主力舰生产线"

    # 必升建筑都在排队/没资源（skip 里）→ 宁可返回 None，也不点舰队通讯中心
    assert choose_card(cards, order=missing, skip=set(missing), strict=True) is None
    # 非严格模式才会退化成"第一张能升的"——这是之前的浪费行为
    assert choose_card(cards, order=missing, skip=set(missing)).name == "舰队通讯中心"


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        # 同一栋：OCR 常常丢掉结尾的罗马数字 I
        ("主力舰生产线", "主力舰生产线I", True),
        ("军事港口I", "军事港口1", True),
        ("通用港口3", "通用港口3", True),
        # 名字相近但是两栋不同的建筑
        ("居住区", "小型居住区", False),
        ("居住区", "居住区扩展", False),
        ("高级居住区", "居住区扩展", False),
        ("通用港口2", "通用港口3", False),
        ("军事港口2", "军事港口3", False),
        # OCR 错一个字不是名字匹配问题（宁可匹配不上，也别升错）
        ("增援指挥中心", "支援指挥中心", False),
        ("", "居住区", False),
    ],
)
def test_names_match(a, b, expected):
    assert names_match(a, b) is expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("舰队通讯中心", True),
        ("通用港口4", True),
        ("仓库扩展", True),
        ("任务", False),
        ("装备生效中", False),
        ("参与寻宝加速基地升级", False),
        ("一键升级", False),
        ("", False),
    ],
)
def test_is_building_card(name, expected):
    assert is_building_card(name) is expected


def test_roadmap_order_picks_the_right_buildings():
    """真机 3 本的卡片 + 全建筑路线图：不能因为「小型居住区」把「居住区」挑走。"""
    cards = [
        Card("舰队通讯中心", 400, 1280, cur=1, total=5),
        Card("通用港口3", 1265, 1282, cur=4, total=4),
        Card("主力舰生产线", 2138, 1281, cur=5, total=5),
        Card("支援指挥中心", 438, 1363, cur=0, total=1),
        Card("金属炼化工厂", 1286, 1363, cur=0, total=5),
        Card("居住区", 2093, 1364, cur=0, total=3),
        Card("晶体合成工厂", 1287, 1447, cur=0, total=5),
    ]
    order = [
        "外交管理中心", "仓库", "小型居住区", "工程船坞设备", "空间站商贸中心",
        "贸易管理中心", "通用港口2", "维护设备", "综合工厂", "驱逐舰船坞设备",
        "舰队通讯中心", "增援指挥中心", "通用港口3", "金属炼化工厂",
        "晶体合成工厂", "主力舰生产线I", "居住区",
    ]
    targets = {
        "外交管理中心": 1, "仓库": 3, "小型居住区": 2, "工程船坞设备": 5,
        "空间站商贸中心": 1, "贸易管理中心": 1, "通用港口2": 4, "维护设备": 3,
        "综合工厂": 3, "驱逐舰船坞设备": 5, "舰队通讯中心": 5, "增援指挥中心": 1,
        "通用港口3": 4, "金属炼化工厂": 5, "晶体合成工厂": 5,
        "主力舰生产线I": 5, "居住区": 3,
    }
    # 路线图第一个能升的是「舰队通讯中心」，不是被「小型居住区」模糊命中的「居住区」
    pick = choose_card(cards, order=order, targets=targets)
    assert pick is not None and pick.name == "舰队通讯中心"

    # 舰队通讯中心升不动（skip）→ 下一栋是增援/支援指挥中心（OCR 名字对不上则跳过）
    pick = choose_card(cards, order=order, targets=targets, skip={"舰队通讯中心"})
    assert pick is not None and pick.name == "金属炼化工厂"

    # 队列满的严格模式：清单里没有可升的就不再点任何东西
    pick = choose_card(cards, order=["主力舰生产线I"], targets=targets, strict=True)
    assert pick is None


@pytest.mark.parametrize(
    ("must", "queue", "expected"),
    [
        # 没有必升清单 → 不需要严格
        ([], (1, 2), False),
        # 队列满 → 严格只点必升（点了也没位置）
        (["主力舰生产线"], (2, 2), True),
        # 队列有空位 → 允许按路线图升非必升（一栋必升在建造时另一格别浪费）
        (["主力舰生产线"], (1, 2), False),
        (["主力舰生产线"], (0, 2), False),
        # 队列读不出 → 保守，只点必升
        (["主力舰生产线"], None, True),
    ],
)
def test_strict_must_build_depends_on_free_queue_slot(must, queue, expected):
    assert strict_must_build(must, queue) is expected


def test_maxed_building_in_order_is_skipped():
    """路线图里挂着一栋已满级的建筑时，不能点它空转。"""
    cards = [
        Card("通用港口3", 100, 100, cur=4, total=4),   # 已满
        Card("主力舰生产线", 200, 200, cur=3, total=5),
    ]
    order = ["通用港口3", "主力舰生产线"]
    # 严格模式：跳过满级的那栋，选下一栋能升的必升
    assert choose_card(cards, order=order, strict=True).name == "主力舰生产线"
    # 只有满级的那栋在清单里 → 严格模式返回 None，别乱点
    assert choose_card(cards, order=["通用港口3"], strict=True) is None


def test_free_queue_slot_falls_back_to_roadmap_order():
    """必升在建造（skip）时，队列有空位就按路线图点非必升。"""
    cards = [
        Card("舰队通讯中心", 100, 100, cur=1, total=5),
        Card("金属炼化工厂", 200, 200, cur=0, total=5),
        Card("主力舰生产线", 300, 300, cur=3, total=5),
    ]
    missing = ["主力舰生产线"]
    order = [*missing, "金属炼化工厂", "舰队通讯中心"]

    # 队列 1/2：必升在建造 → 按路线图先点金属炼化工厂
    strict = strict_must_build(missing, (1, 2))
    assert not strict
    assert choose_card(cards, order=order, skip=set(missing), strict=strict).name == (
        "金属炼化工厂"
    )

    # 队列 2/2：严格 → 只认必升清单，一个都不点
    strict = strict_must_build(missing, (2, 2))
    assert strict
    strict_order = list(missing)
    assert choose_card(cards, order=strict_order, skip=set(missing), strict=strict) is None

