"""选卡纯函数的离线测试。

这些用例决定"会不会点错一栋楼"，所以逐条对着 00-conventions §5 的规则写：
必升优先、黑名单、到顶、冷却、名单外、名字匹配。
"""

from __future__ import annotations

import pytest

from ilafk.agent.cards import (
    UNKNOWN_LEVEL,
    Card,
    Decision,
    MustBuild,
    Profile,
    Target,
    names_match,
    normal_name,
    resolve_name,
    select_card,
)


def _profile(*order: Target, allow_unknown: bool = False) -> Profile:
    return Profile(order=tuple(order), allow_unknown=allow_unknown)


# ---------------------------------------------------------------- 1 ~ 5 必升


def test_must_build_wins_over_empty_order():
    """1. 必升有未到位的、队列空 → tier 0，选那栋，target_level = required。"""
    decision = select_card(
        _profile(),
        [Card("金属炼化工厂", 2, 5)],
        must_build=(MustBuild("金属炼化工厂", required=3),),
    )
    assert decision is not None
    assert decision.tier == 0
    assert decision.card.name == "金属炼化工厂"
    assert decision.target_level == 3


def test_must_build_uses_required_not_config_level():
    """2. 必升要求 4、卡片 cur=3/total=4 → 选中，target=4。"""
    decision = select_card(
        _profile(),
        [Card("金属炼化工厂", cur=3, total=4)],
        must_build=(MustBuild("金属炼化工厂", required=4),),
    )
    assert decision is not None
    assert decision.tier == 0
    assert decision.target_level == 4


def test_must_build_already_satisfied_falls_through():
    """3. 必升 cur=4/required=4 → 跳过，落到 tier 1/2。"""
    decision = select_card(
        _profile(Target("仓库", 3)),
        [Card("金属炼化工厂", 4, 5), Card("仓库", 1, 3)],
        must_build=(MustBuild("金属炼化工厂", required=4, cur=4),),
    )
    assert decision is not None
    assert decision.card.name == "仓库"
    assert decision.tier in (1, 2)


def test_must_build_overrides_blacklist():
    """4. 必升撞 mode="never" → 仍然选中，reason 含"覆盖"。"""
    decision = select_card(
        _profile(Target("金属炼化工厂", target_level=1, mode="never")),
        [Card("金属炼化工厂", 1, 5)],
        must_build=(MustBuild("金属炼化工厂", required=3),),
    )
    assert decision is not None
    assert decision.tier == 0
    assert decision.card.name == "金属炼化工厂"
    assert decision.target_level == 3
    assert "覆盖" in decision.reason


def test_must_build_overrides_passed_target_level():
    """5. 必升已过 target_level（required 比配置大）→ 仍然选中。"""
    decision = select_card(
        _profile(Target("金属炼化工厂", target_level=2)),
        [Card("金属炼化工厂", 2, 5)],
        must_build=(MustBuild("金属炼化工厂", required=4),),
    )
    assert decision is not None
    assert decision.tier == 0
    assert decision.target_level == 4
    assert "覆盖" in decision.reason


# ---------------------------------------------------------------- 6 ~ 8 优先级


def test_priority_before_normal():
    """6. mode="priority" 排在 normal 之前。"""
    decision = select_card(
        _profile(Target("仓库", 3), Target("晶体合成工厂", 5, mode="priority")),
        [Card("仓库", 1, 3), Card("晶体合成工厂", 1, 5)],
    )
    assert decision is not None
    assert decision.card.name == "晶体合成工厂"
    assert decision.tier == 1


def test_order_decides_within_same_mode():
    """7. 同一档里按 order 先后取第一个可选的。"""
    decision = select_card(
        _profile(Target("仓库", 3), Target("综合工厂", 3)),
        [Card("综合工厂", 1, 3), Card("仓库", 1, 3)],
    )
    assert decision is not None
    assert decision.card.name == "仓库"
    assert decision.tier == 2


def test_never_is_never_selected():
    """8. mode="never" 永不选中。"""
    decision = select_card(
        _profile(Target("某某活动建筑", 5, mode="never")),
        [Card("某某活动建筑", 1, 5)],
    )
    assert decision is None


# ---------------------------------------------------------------- 9 ~ 10 名单外


@pytest.mark.parametrize("text", ["参与寻宝加速基地升级", "装备生效中"])
def test_unknown_disallowed_never_selected(text):
    """9. allow_unknown=False 时名单外文字永不选中（活动横幅/装备按钮）。"""
    assert select_card(_profile(Target("仓库", 3)), [Card(text, 1, 5)]) is None


@pytest.mark.parametrize("text", ["参与寻宝加速基地升级", "装备生效中"])
def test_junk_never_selected_even_if_allow_unknown(text):
    """按钮文字连 allow_unknown 也不许点：那不是建筑，点了会开出活动页。"""
    profile = _profile(allow_unknown=True)
    assert select_card(profile, [Card(text, 1, 5)]) is None


def test_allow_unknown_allows_unlisted_building():
    """10. allow_unknown=True 时名单外建筑可被选中（tier=2）。"""
    decision = select_card(
        _profile(allow_unknown=True),
        [Card("某某活动建筑", 1, 5)],
    )
    assert decision is not None
    assert decision.tier == 2
    assert decision.card.name == "某某活动建筑"
    assert decision.target_level == 5  # 缺省目标 = 满级


# ---------------------------------------------------------------- 11 ~ 13 排除


def test_card_at_target_is_skipped():
    """11a. cur >= target → 跳过。"""
    assert select_card(_profile(Target("仓库", 3)), [Card("仓库", 3, 5)]) is None


def test_done_key_is_skipped():
    """11b. done 里有 "名字@目标等级" → 跳过。"""
    decision = select_card(
        _profile(Target("仓库", 3)),
        [Card("仓库", 1, 5)],
        done={"仓库@3"},
    )
    assert decision is None


def test_cooldown_blocks_until_expired():
    """12. cooldown 未到期 → 跳过；到期后可再选。"""
    profile = _profile(Target("仓库", 3))
    cards = [Card("仓库", 1, 5)]
    assert select_card(profile, cards, cooldown={"仓库": 10.0}, now=5.0) is None
    assert select_card(profile, cards, cooldown={"仓库": 10.0}, now=10.0) is not None


def test_target_above_max_level_is_clamped():
    """13. target_level=99、卡片 total=4 → 取 4，reason 含"夹住"。"""
    decision = select_card(_profile(Target("仓库", 99)), [Card("仓库", 1, 4)])
    assert decision is not None
    assert decision.target_level == 4
    assert "夹住" in decision.reason


# ---------------------------------------------------------------- 14 ~ 15 名字


def test_residential_is_not_small_residential():
    """14. 「居住区」不会匹配到配置里的「小型居住区」。"""
    assert names_match("居住区", "小型居住区") is False
    assert resolve_name("居住区", ["小型居住区"]) is None
    assert select_card(_profile(Target("小型居住区", 2)), [Card("居住区", 1, 3)]) is None


def test_capital_ship_line_matches_roman_one():
    """15. 「主力舰生产线」匹配到「主力舰生产线I」。"""
    assert names_match("主力舰生产线", "主力舰生产线I") is True
    decision = select_card(_profile(Target("主力舰生产线I", 5)), [Card("主力舰生产线", 1, 5)])
    assert decision is not None
    assert decision.card.name == "主力舰生产线"
    assert decision.target_level == 5


def test_arabic_digits_are_different_buildings():
    """2/3 是不同建筑：归一化不能把它们抹成同一栋。"""
    assert names_match("主力舰生产线2", "主力舰生产线3") is False
    assert normal_name("主力舰生产线I") == "主力舰生产线1"
    assert normal_name(" 主力舰 生产线l ") == "主力舰生产线1"


# ---------------------------------------------------------------- 16 全不可选


def test_nothing_selectable_returns_none():
    """16. 全部不可选 → 返回 None。"""
    profile = _profile(
        Target("仓库", 3),
        Target("某某活动建筑", 5, mode="never"),
    )
    cards = [
        Card("仓库", 3, 5),  # 到顶
        Card("某某活动建筑", 1, 5),  # 黑名单
        Card("参与寻宝加速基地升级", 1, 5),  # 名单外
    ]
    assert select_card(profile, cards, done={"综合工厂@3"}) is None
    assert select_card(_profile(), []) is None


# ---------------------------------------------------------------- 等级读不出


def test_unknown_levels_are_not_treated_as_maxed():
    """等级读不出：按未到顶处理，进详情看一眼才知道（宁少一级不越目标）。"""
    decision = select_card(_profile(Target("仓库", 3)), [Card("仓库")])
    assert decision is not None
    assert decision.target_level == 3

    decision = select_card(_profile(Target("仓库")), [Card("仓库")])
    assert decision is not None
    assert decision.target_level == UNKNOWN_LEVEL


def test_unknown_target_resolves_to_max_level():
    """target_level 缺省 = 满级；读得出满级就直接按满级判到顶。"""
    assert select_card(_profile(Target("仓库")), [Card("仓库", 5, 5)]) is None


def test_must_build_respects_enhance_setting():
    """必升的 enhance 跟随路线图里同一栋的配置，不因为是必升就强行点强化。"""
    decision = select_card(
        _profile(Target("主力舰生产线I", 5, enhance=False)),
        [Card("主力舰生产线", 1, 5)],
        must_build=(MustBuild("主力舰生产线I", required=3),),
    )
    assert decision is not None
    assert decision.tier == 0
    assert decision.enhance is False


def test_decision_is_frozen():
    """决定是只读快照：下游改不动，日志里贴出来的就是当时那条。"""
    decision = select_card(_profile(Target("仓库", 3)), [Card("仓库", 1, 5)])
    assert isinstance(decision, Decision)
    with pytest.raises((AttributeError, TypeError)):
        decision.target_level = 4  # type: ignore[misc]


# ---------------------------------------------------------------- 升级中的卡片
# 卡片上读到倒计时（`⏱ 00:59:43`）就说明这栋楼正在升级：详情页按钮这时是
# 「加速」，点进去只会白跑一趟再退出来。选卡阶段就要跳过。


def test_upgrading_card_is_skipped_for_another_one():
    decision = select_card(
        _profile(Target("通用港口4", 5), Target("仓库扩展", 5)),
        [Card("通用港口4", 2, 4, remaining_s=3599), Card("仓库扩展", 2, 4)],
    )
    assert decision is not None
    assert decision.card.name == "仓库扩展"


def test_all_cards_upgrading_means_no_decision():
    decision = select_card(_profile(Target("通用港口4", 5)), [Card("通用港口4", 2, 4, remaining_s=60)])
    assert decision is None


def test_unknown_remaining_does_not_skip():
    """读不出倒计时（None）不能当成"在升级"，否则能升的楼全被跳过。"""
    decision = select_card(_profile(Target("仓库扩展", 5)), [Card("仓库扩展", 2, 4)])
    assert decision is not None


def test_upgrading_must_build_is_skipped_this_round():
    """必升建筑正在升级：这一轮不点它，但原因要能看出来，不是"必升丢了"。"""
    decision = select_card(
        _profile(Target("主力舰生产线I", 5)),
        [Card("主力舰生产线", 1, 5, remaining_s=120)],
        must_build=(MustBuild("主力舰生产线I", required=3),),
    )
    assert decision is None


@pytest.mark.parametrize("name", ["强化", "升级", "返回", "关闭", "建造中"])
def test_button_words_are_never_cards_even_when_unknown_allowed(name):
    """详情页按钮文字落进卡片区时，`allow_unknown` 也不许点（真机框重叠过）。"""
    assert select_card(_profile(allow_unknown=True), [Card(name, None, None)]) is None


# ---------------------------------------------------------------- 必升清单的保鲜期
# 扩建条件是会变的（升完一栋就换），从 state.json 捞回来的那份要能看出"几小时前的"。


def test_stale_must_build_reason_says_how_old():
    decision = select_card(
        _profile(Target("主力舰生产线I", 5)),
        [Card("主力舰生产线", 1, 5)],
        must_build=(MustBuild("主力舰生产线I", required=3, cur=1, age_s=30 * 3600),),
    )

    assert decision is not None and decision.tier == 0
    assert "小时前" in decision.reason


def test_must_build_older_than_two_days_is_dropped():
    """两天前的条件不再排 tier 0：让 `expand_base` 去看一次新的，别凭旧条件升楼。"""
    decision = select_card(
        _profile(Target("主力舰生产线I", 1)),
        [Card("主力舰生产线", 1, 5)],
        must_build=(MustBuild("主力舰生产线I", required=3, cur=1, age_s=50 * 3600),),
    )

    assert decision is None

# ---------------------------------------------------------------- priority_level（手写必升）


# ---------------------------------------------------------------- priority_level / must_level


def test_priority_level_is_the_priority_tier():
    """priority_level 是「优先档」：比 normal 先，但压不过扩建必升（tier 0）。"""
    decision = select_card(
        _profile(
            Target("仓库", 3),
            Target("通用港口4", 4, priority_level=4),
        ),
        [Card("仓库", 1, 3), Card("通用港口4", 3, 4)],
    )

    assert decision is not None
    assert decision.card.name == "通用港口4"
    assert decision.tier == 1
    assert decision.target_level == 4
    assert "优先" in decision.reason


def test_priority_level_shares_the_tier_with_priority_mode():
    """和 mode="priority" 同档：按 build_order 先后，不额外插队。"""
    decision = select_card(
        _profile(
            Target("晶体合成工厂", 5, mode="priority"),
            Target("通用港口4", 4, priority_level=4),
        ),
        [Card("晶体合成工厂", 1, 5), Card("通用港口4", 3, 4)],
    )

    assert decision is not None
    assert decision.card.name == "晶体合成工厂"
    assert decision.tier == 1


def test_must_level_goes_before_priority_and_normal():
    """must_level 是必升：排在 priority 与 normal 之前，tier 0。"""
    decision = select_card(
        _profile(
            Target("晶体合成工厂", 5, mode="priority"),
            Target("仓库", 3),
            Target("通用港口4", 4, must_level=4),
        ),
        [Card("晶体合成工厂", 1, 5), Card("仓库", 1, 3), Card("通用港口4", 3, 4)],
    )

    assert decision is not None
    assert decision.card.name == "通用港口4"
    assert decision.tier == 0
    assert decision.target_level == 4
    assert "必升" in decision.reason


def test_must_level_overrides_never():
    """必升压过黑名单：扩建卡住会挡住后面所有建筑，和面板必升同一规矩。"""
    decision = select_card(
        _profile(Target("通用港口4", 4, mode="never", must_level=4)),
        [Card("通用港口4", 3, 4)],
    )

    assert decision is not None
    assert decision.tier == 0


def test_priority_level_does_not_override_never():
    """优先不是必升：配成 never 的楼，priority_level 也不越过去点。"""
    decision = select_card(
        _profile(Target("某某活动建筑", 5, mode="never", priority_level=5)),
        [Card("某某活动建筑", 1, 5)],
    )

    assert decision is None


def test_must_level_then_priority_level():
    """两个都写：先按 must_level 升到必升等级，之后接着按 priority_level 升。"""
    prof = _profile(Target("仓库扩展", 6, must_level=4, priority_level=5))

    first = select_card(prof, [Card("仓库扩展", 2, 6)])
    second = select_card(prof, [Card("仓库扩展", 4, 6)])

    assert first is not None and first.tier == 0 and first.target_level == 4
    assert second is not None and second.tier == 1 and second.target_level == 5


def test_must_level_stops_at_its_level():
    """到了 must_level、target_level 也是这个数：不再点。"""
    decision = select_card(
        _profile(Target("通用港口4", 4, must_level=4)),
        [Card("通用港口4", 4, 4)],
    )

    assert decision is None


def test_must_level_skips_when_upgrading():
    """正在升级（卡片上有倒计时）就跳过，别点进去白跑。"""
    decision = select_card(
        _profile(Target("通用港口4", 4, must_level=4)),
        [Card("通用港口4", 3, 4, remaining_s=120)],
    )

    assert decision is None


def test_priority_level_stops_at_its_level():
    """到了 priority_level 就回到自己的位置：target_level 也是 4，所以不再点。"""
    decision = select_card(
        _profile(Target("通用港口4", 4, priority_level=4)),
        [Card("通用港口4", 4, 4)],
    )

    assert decision is None


def test_after_priority_level_default_rules_apply():
    """到了 priority_level 之后按默认规则继续：target_level 更高就接着升（tier 2）。"""
    decision = select_card(
        _profile(Target("仓库扩展", 6, priority_level=4)),
        [Card("仓库扩展", 4, 6)],
    )

    assert decision is not None
    assert decision.tier == 2
    assert decision.target_level == 6


def test_priority_level_skips_when_upgrading():
    """正在升级（卡片上有倒计时）就跳过，别点进去白跑。"""
    decision = select_card(
        _profile(Target("通用港口4", 4, priority_level=4)),
        [Card("通用港口4", 3, 4, remaining_s=120)],
    )

    assert decision is None


def test_panel_must_still_fills_the_gap():
    """配置里漏写的建筑：扩建面板读到的必升照样兜底选它。"""
    decision = select_card(
        _profile(Target("仓库", 3)),
        [Card("仓库", 1, 3), Card("高级仓库扩展", 1, 5)],
        must_build=(MustBuild("高级仓库扩展", required=4),),
    )

    assert decision is not None
    assert decision.card.name == "高级仓库扩展"
    assert decision.tier == 0
    assert decision.target_level == 4
    assert "必升" in decision.reason