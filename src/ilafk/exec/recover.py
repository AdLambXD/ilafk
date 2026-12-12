"""从"不知道自己在哪"回到"能决策的地方"：一次只出一小步。

规范 §0：失败是可恢复事件，不是终止条件。旧代码的两种死法都在这里堵掉：

1. 认不出页面 → 什么都不做，一直转圈（一天 30 次"检测到真人操作，让行"里
   有一大半其实是它自己卡住了）。
2. 弹窗开着 → 还在点背后的东西，越点越乱。

恢复不自己做循环：每次只返回**一步**动作，动作做完重新观测，下一轮再决定。
这样恢复也受"一轮一个动作、动作后必须重观测"的约束，不会连着盲点三下。

恢复顺序（一次只做第一条成立的）：
    浮层 > 黑帧 > 建筑详情 > 基地建设 > 星图/星系列表/认不出 > 已在基地主界面
"""

from __future__ import annotations

from ..ui.observation import (
    MODAL_ACCEL,
    MODAL_EXPAND,
    MODAL_NO_RES,
    MODAL_ONEKEY,
    PAGE_BASE_BUILD,
    PAGE_BASE_MAIN,
    PAGE_BUILDING_DETAIL,
    PAGE_ONEKEY_PANEL,
    PAGE_RECOVER,
    PAGE_STAR_MAP,
    PAGE_UNKNOWN,
    Observation,
)
from .actions import Action, click, click_box, wait

# 左下角「基地 / 返回地图」（归一化，真机 2560x1600 实测）。
# 星图和基地建设页这里是"回基地"，基地主界面这里是"去星图"：点两下等于原地转圈，
# 但既不会点错东西也不会卡死，所以够用。
HOME_BOX = (0.008, 0.895, 0.075, 0.975)

# 黑帧先等一会儿：窗口最小化、过场动画、抓帧失败都会是一帧纯黑，
# 立刻盲点只会在过场动画上乱点。
BLANK_WAIT_S = 3.0

# 这些页面点左下角「基地」都能回到基地主界面。
_SAME_CORNER = (PAGE_STAR_MAP, PAGE_RECOVER, PAGE_UNKNOWN)

# 「动员令加速」弹窗会盖住页面锚点，底下的页面可能被认成这几个之一
# （2026-12-12 真机实测：详情页被认成 base_build，0.769）。
# X 在这三页的 `ui.toml` 里都登记了同一坐标，按当前读数选页，执行器的页面闸门才放行。
_ACCEL_PAGES = (PAGE_BASE_MAIN, PAGE_BASE_BUILD, PAGE_BUILDING_DETAIL)


def recover_action(obs: Observation) -> Action | None:
    """当前画面需要恢复吗？需要就返回这一步动作，不需要返回 None。"""
    if obs.modal == MODAL_EXPAND:
        return click(PAGE_BASE_BUILD, "expand_modal_close")
    if obs.modal == MODAL_ACCEL:
        # 「动员令加速」是误开的：只点 X，永远不点确认。
        # 弹窗盖住详情页右侧时，页面锚点会被挡住、整帧被认成别的页（真机实测 0.769 认成
        # 基地建设），所以 X 在 `_ACCEL_PAGES` 里都登记了，按读数选页；否则执行器的页面闸门
        # 会拦下这一步，弹窗永远关不掉（活着但卡死）。
        page = obs.page if obs.page in _ACCEL_PAGES else PAGE_BUILDING_DETAIL
        return click(page, "btn_accel_close")
    if obs.modal == MODAL_ONEKEY:
        # 面板盖在基地建设页上：`page` 仍是 base_build，X 必须从那一页找得到，
        # 否则执行器的页面闸门会拦下这个动作，面板永远关不掉（活着但卡死）。
        page = PAGE_ONEKEY_PANEL if obs.page == PAGE_ONEKEY_PANEL else PAGE_BASE_BUILD
        return click(page, "btn_panel_close")
    if obs.modal == MODAL_NO_RES:
        # 「资源不足」这类白底提示：先按右上角收起关掉它。
        # 2034 帧实测这块白底亮度 134.4、普通详情页 43.0，认出得稳；关不关得掉只能靠真机验证：
        # 关不掉时下一步会再来一次，主循环的"同一个动作没进展"保险丝会把它变成退避，而不是狂点。
        return click(PAGE_BUILDING_DETAIL, "back_to_cards")

    if obs.blank:
        return wait(BLANK_WAIT_S)

    if obs.page == PAGE_BUILDING_DETAIL:
        return click(PAGE_BUILDING_DETAIL, "back_to_cards")
    if obs.page == PAGE_BASE_BUILD:
        return click(PAGE_BASE_BUILD, "back")
    if obs.page in _SAME_CORNER:
        return click_box(HOME_BOX)
    return None


def is_home(obs: Observation) -> bool:
    """已经在基地主界面：队列和倒计时都读得到，可以正常决策。"""
    return obs.page == PAGE_BASE_MAIN and obs.modal is None
