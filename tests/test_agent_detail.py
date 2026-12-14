"""建筑详情页的规矩：不该点的绝不动，到顶就退，资源不够就退。

这一页是"误点付费入口"最危险的地方：同一块橙色可能是「升级」，也可能是「加速」。
所以这里的用例都在验"什么情况下**不**点"，而不是"点了"。
"""

from __future__ import annotations

import pytest

from _agent_helpers import (
    NOW,
    base_build,
    card,
    decision_for,
    detail,
    enhance_on,
    off,
    on,
    profile,
    step_of,
)
from ilafk.agent.cards import AccelPolicy, Profile, Target
from ilafk.agent.detail import (
    MAX_ENHANCE_CLICKS,
    SKIP_COOLDOWN_S,
    cost_sufficient,
    read_level,
    upgrade_allowed,
)
from ilafk.agent.engine import BUILD_COOLDOWN_S, WorldState, apply_step, merge, next_step
from ilafk.ui.observation import MODAL_ACCEL, Observation


def step_for(obs: Observation, *, target: int = 5, enhance: bool = True, clicks: int = 0):
    state = merge(WorldState(visit=decision_for("通用港口", target=target), enhance_clicks=clicks), obs, now=NOW)
    return next_step(state, profile("通用港口", enhance=enhance), now=NOW)


# ---------------------------------------------------------------- 读等级


def test_read_level_from_chinese_text() -> None:
    assert read_level(Observation(texts={"level": "等级4"})) == 4
    assert read_level(Observation(texts={"level": "等级 12"})) == 12
    assert read_level(Observation(texts={"level": "max"})) is None
    assert read_level(Observation()) is None


# ---------------------------------------------------------------- 按钮上的字


def test_accel_button_is_never_clicked() -> None:
    """建筑正在建造时左边按钮变成「加速」，点它就是白耗动员令。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("加速"))

    step = step_for(obs)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert "加速" in step.reason


def test_unreadable_button_label_is_not_clicked() -> None:
    """字读不出就是"不知道是不是加速"，宁可不升。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on(""))

    step = step_for(obs)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert "没读出来" in step.reason


def test_build_label_is_accepted() -> None:
    """新建筑那颗按钮写「建造」，也是升级的一种。"""
    obs = detail(level="等级1", btn_enhance=off(), btn_level=on("建造"))

    step = step_for(obs)

    assert step.action is not None and step.action.target == "btn_level"


def test_upgrade_allowed_reports_why_not() -> None:
    allowed, why = upgrade_allowed(detail(level="等级2", btn_level=on("强化")))
    assert allowed is False and "强化" in why

    allowed, _ = upgrade_allowed(detail(level="等级2", btn_level=on("升级")))
    assert allowed is True


# ---------------------------------------------------------------- 资源够不够


def test_red_cost_stops_before_the_dialog() -> None:
    """资源行是红字就别点：点了只会弹「资源不足」，然后卡在详情页。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("升级"), cost_red=0.0046)

    step = step_for(obs)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.error == "资源不足"


def test_unmeasured_cost_is_conservative() -> None:
    """没量到红字占比 = 不知道够不够，宁可这一轮不升。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("升级"), cost_red=None)

    step = step_for(obs)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.error == "资源读数不明"


def test_cost_sufficient_reads_red_ratio() -> None:
    enough, _ = cost_sufficient(Observation(colors={"cost_red": 0.0}))
    short, why = cost_sufficient(Observation(colors={"cost_red": 0.003}))
    unknown, _ = cost_sufficient(Observation())

    assert enough is True
    assert short is False and "红字" in why
    assert unknown is None


# ---------------------------------------------------------------- 动作顺序


def test_detail_enhances_before_upgrading() -> None:
    obs = detail(level="等级2", btn_enhance=enhance_on(), btn_level=on())

    step = step_for(obs)

    assert step.goal == "enhance"
    assert step.action is not None and step.action.target == "btn_enhance"
    assert step.enhance_clicks == 1


def test_detail_upgrades_when_enhance_is_grey() -> None:
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on())

    step = step_for(obs)

    assert step.action is not None and step.action.target == "btn_level"
    assert step.cooldown == ("通用港口", NOW + BUILD_COOLDOWN_S)
    # 队列刚被改过：下一轮必须回基地主界面重读，不许接着选下一张卡
    assert step.dirty_queue is True


def test_detail_respects_enhance_false() -> None:
    obs = detail(level="等级2", btn_enhance=enhance_on(), btn_level=on())

    step = step_for(obs, enhance=False)

    assert step.action is not None and step.action.target == "btn_level"


def test_level_reached_records_done_and_leaves() -> None:
    obs = detail(level="等级5", btn_enhance=enhance_on(), btn_level=on())

    step = step_for(obs, target=5)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.done_key == "通用港口@5"
    assert step.clear_visit is True


def test_max_level_records_done() -> None:
    obs = detail(level="等级8", maxed=True, btn_level=on())
    # 路线图写 9、卡片满级是 8：`select_card` 把目标夹到 8（配置写错不该白点）
    step = step_for(obs, target=9)

    assert step.done_key == "通用港口@8"
    assert step.action is not None and step.action.target == "back_to_cards"


def test_without_level_and_buttons_backs_out_without_clicking() -> None:
    obs = detail(level=None, btn_enhance=off(), btn_level=off())

    step = step_for(obs)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.error == "详情页等级读不出"


def test_without_plan_backs_out() -> None:
    """恢复误入详情页：没有计划就退，不许在详情页瞎点。"""
    step = step_of(detail(level="等级2", btn_enhance=enhance_on(), btn_level=on()), profile("通用港口"))

    assert step.action is not None and step.action.target == "back_to_cards"


def test_enhance_click_guard_stops_the_loop() -> None:
    obs = detail(level="等级2", btn_enhance=enhance_on(), btn_level=off())

    step = step_for(obs, clicks=MAX_ENHANCE_CLICKS)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.error == "强化次数超上限"


def test_accel_dialog_only_closes_never_confirms() -> None:
    obs = detail(level="等级2", modal=MODAL_ACCEL)

    step = step_of(obs, profile("通用港口"))

    assert step.action is not None
    assert step.action.target == "btn_accel_close"
    assert "confirm" not in step.action.target


def test_no_resource_dialog_is_closed_not_confirmed() -> None:
    from ilafk.ui.observation import MODAL_NO_RES

    obs = detail(level="等级2", modal=MODAL_NO_RES)
    state = merge(WorldState(visit=decision_for("通用港口")), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.goal == "settle_panel"
    assert step.action is not None and step.action.target == "back_to_cards"
    # 刚证明升不动的楼要冷却，否则关掉弹窗又点同一张卡，来回切页面
    assert step.cooldown == ("通用港口", NOW + SKIP_COOLDOWN_S)
    assert step.clear_visit is True


def test_skipped_card_goes_on_cooldown_so_it_is_not_clicked_again() -> None:
    """资源不够退出详情后，同一张卡 10 分钟内不再选：否则一秒来回切页面。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("升级"), cost_red=0.0046)
    state = merge(WorldState(visit=decision_for("通用港口")), obs, now=NOW)
    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.cooldown == ("通用港口", NOW + SKIP_COOLDOWN_S)

    after = apply_step(state, step, now=NOW).copy(queue=(1, 2), queue_ts=NOW)
    build = merge(after, base_build(cards=(card("通用港口"),)), now=NOW)
    again = next_step(build, profile("通用港口"), now=NOW)

    assert again.action is not None and again.action.point is None


@pytest.mark.parametrize("label", ["升级", "建造"])
def test_upgrade_words_are_both_accepted(label: str) -> None:
    obs = detail(level="等级1", btn_enhance=off(), btn_level=on(label))

    step = step_for(obs)

    assert step.action is not None and step.action.target == "btn_level"

# ---------------------------------------------------------------- 动员令加速
# 用户 2026-12-14 定：点完「升级」按钮会变成「加速」，必升建筑直接烧动员令。


def must_profile(*names: str, target: int = 5) -> Profile:
    return Profile(
        order=tuple(Target(name=name, target_level=target, must_level=5) for name in names)
    )


def after_upgrade(name: str = "通用港口", target: int = 5) -> WorldState:
    """刚点完「升级」、还留在详情页的状态（`accel_after` 那几轮）。"""
    return WorldState(visit=decision_for(name, target=target), accel_after=3)


def test_must_building_is_accelerated_after_upgrade() -> None:
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("加速"))
    state = merge(after_upgrade(), obs, now=NOW)

    step = next_step(state, must_profile("通用港口"), now=NOW)

    assert step.action is not None and step.action.target == "btn_level"
    assert step.accel_pending is True and step.accel_after == 0
    assert step.expect is not None and step.expect.modal == MODAL_ACCEL


def test_plain_building_is_not_accelerated() -> None:
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("加速"))
    state = merge(after_upgrade(), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.action is not None and step.action.target == "back_to_cards"
    assert step.cooldown is not None


def test_accel_waits_for_the_button_to_flip() -> None:
    """按钮还没从「升级」翻成「加速」：只等，绝不点第二次升级。"""
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("升级"))
    state = merge(after_upgrade(), obs, now=NOW)

    step = next_step(state, must_profile("通用港口"), now=NOW)

    assert step.action is None and step.wait_s == 1.0
    assert step.accel_after == 2


def test_accel_can_be_disabled_by_config() -> None:
    obs = detail(level="等级2", btn_enhance=off(), btn_level=on("加速"))
    state = merge(after_upgrade(), obs, now=NOW)

    step = next_step(
        state, must_profile("通用港口"), now=NOW, accel=AccelPolicy(enabled=False)
    )

    assert step.action is not None and step.action.target == "back_to_cards"


def test_our_accel_dialog_is_confirmed() -> None:
    """我们自己点开的加速弹窗：点「确认」，并把队列标记成要重读。"""
    obs = detail(level="等级2", modal=MODAL_ACCEL)
    state = merge(WorldState(visit=decision_for("通用港口"), accel_pending=True), obs, now=NOW)

    step = next_step(state, profile("通用港口"), now=NOW)

    assert step.action is not None and step.action.target == "btn_accel_confirm"
    assert step.accel_pending is False and step.dirty_queue is True
    assert step.expect is not None and step.expect.gone == "btn_accel_confirm"
def test_must_level_already_met_is_not_accelerated() -> None:
    """must_level 已到的普通升级：不烧动员令。"""
    obs = detail(level="等级5", btn_enhance=off(), btn_level=on("加速"))
    state = merge(after_upgrade(target=6), obs, now=NOW)

    step = next_step(state, must_profile("通用港口", target=6), now=NOW)

    assert step.action is not None and step.action.target == "back_to_cards"