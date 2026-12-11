"""「建筑详情」「一键升级面板」两页的读数。

这一层只回答"屏幕上有什么"：

- 不判断"该升级还是该强化"，也不决定点哪里 —— 那是 `agent/` 的事。
- 读不到就 `note` 一句，值保持中性（`None` / 不写这个键），绝不填默认值假装读到。
- `page` / `score` / `ts` 由 `observer` 统一填，这里不碰，也不设 `blank`。

按钮位置不固定：详情页左侧信息面板的行数随建筑变化（主力舰生产线 2 行、
通用港口3 3 行），面板一高，橙色按钮就整体往下挪一行，固定框会落在按钮下面。
所以两颗橙色按钮一律交给 `buttons.button_state` 在搜索区里按颜色找，
`ui.toml` 的标定框只在"找不到实心橙色块"时当量橙色占比的退路：
灰按钮（点不动）正好落在退路上 → `enabled=False`，而不是"看不出来"。

模板匹配（`uimap.match_element`）只判"在不在"，给出的 `ButtonState.enabled`
保持 `None`：在不在说明不了能不能点。`ui.toml` 里暂时没有模板图的按钮
（`back_to_cards`、勾选框、面板 X、加速弹窗的两颗）匹配分恒为 0，`present`
就是 `False`；补上模板图之后无需改这里的代码。
"""

from __future__ import annotations

from ..core.uimap import Element, PageMap, UiMap
from .buttons import ENHANCE_SEARCH, LEVEL_SEARCH, button_state, orange_ratio
from .observation import MODAL_ACCEL, ButtonState, Observation

PAGE_DETAIL = "建筑详情"
PAGE_ONEKEY = "一键升级面板"

# 模板匹配分 ≥ 它才算"这个东西在画面上"。
# 实测「动员令加速」标题在弹窗里是 1.000、其它帧 ≤0.36；页面认定阈值也是
# 0.85（`uimap.PAGE_THRESHOLD`），这里跟它保持一致，免得两套阈值互相打架。
MATCH_MIN_SCORE = 0.85


# ---------------------------------------------------------------- 小工具


def _page(uimap: UiMap, name: str, obs: Observation) -> PageMap | None:
    """取一页；`ui.toml` 里没有这一页就记 note 并返回 None。"""
    page = uimap.page(name)
    if page is None:
        obs.note(f"ui.toml 里没有「{name}」页")
    return page


def _element(page: PageMap, name: str, obs: Observation) -> Element | None:
    """取一个元素；没标定就记 note（这一项读不了，但不能让整页读崩）。"""
    element = page.find(name)
    if element is None:
        obs.note(f"「{page.name}」没标定「{name}」，这一项读不了")
    return element


def _read_text(
    uimap: UiMap, frame, ocr, element: Element, obs: Observation, *, optional: bool
) -> tuple[str | None, bool]:
    """OCR 一个 text 元素，返回 (原文拼串, expect 是否匹配)。

    拼串而不是只留第一行：资源行会被 OCR 拆成「75万」「/70.2万」两段。
    """
    try:
        texts, matched = uimap.read_text(frame, element, ocr)
    except Exception as exc:  # OCR 是外部依赖，读崩了只是这一项没读到
        obs.note(f"读「{element.name}」失败：{exc}")
        return None, False
    joined = "".join(text.strip() for text in texts)
    if not joined and not optional:
        obs.note(f"没读到「{element.name}」的文字")
    return joined or None, matched


def _match(uimap: UiMap, image, element: Element, obs: Observation) -> float:
    """模板匹配分；匹配本身失败也只是这一项读不到，不抛异常。"""
    try:
        return float(uimap.match_element(image, element))
    except Exception as exc:
        obs.note(f"匹配「{element.name}」失败：{exc}")
        return 0.0


def _presence(
    uimap: UiMap, image, element: Element, obs: Observation, *, warn_absent: bool
) -> ButtonState:
    """只判在不在（模板匹配）；`enabled` 留 None —— 在不在说明不了能不能点。"""
    score = _match(uimap, image, element, obs)
    present = score >= MATCH_MIN_SCORE
    if warn_absent and not present:
        if element.template:
            obs.note(f"没看到「{element.name}」（匹配 {score:.2f}）")
        else:
            # 没有模板图的元素 match_element 恒为 0：说清是"没标定"而不是"不见了"
            obs.note(f"「{element.name}」没有模板图，判不出在不在（先按不在处理）")
    return ButtonState(present=present, box=element.box)


def _orange_in(image, box: tuple[float, float, float, float] | None) -> float:
    """归一化框内的橙色占比；没有框就是 0.0（不能假装量到了）。"""
    if box is None:
        return 0.0
    height, width = image.shape[:2]
    px = (int(box[0] * width), int(box[1] * height), int(box[2] * width), int(box[3] * height))
    return orange_ratio(image, px)


def _orange_button(
    image, element: Element, search: tuple[float, float, float, float], obs: Observation
) -> tuple[ButtonState, float]:
    """按颜色读一颗橙色按钮 + 它框里的橙色占比。

    占比用 `button_state` 实际找到的框量：按钮下移了，固定框量出来会是 0。
    """
    state = button_state(image, search, fallback_box=element.box)
    if not state.present:
        obs.note(f"「{element.name}」没找到亮橙色（灰的或在画面外），现在点不动")
    return state, _orange_in(image, state.box or element.box)


# ---------------------------------------------------------------- 建筑详情


def read_building_detail(uimap: UiMap, frame, ocr) -> Observation:
    """读「建筑详情」：等级、下一等级、资源行、升级/强化按钮、加速弹窗。"""
    obs = Observation()
    page = _page(uimap, PAGE_DETAIL, obs)
    if page is None:
        return obs
    image = frame.image

    # 文字：原文照抄，不做解析（"75万/70.2万" 够不够是上层的事）
    for name, key, optional in (
        ("text_level", "level", False),
        ("text_level_next", "level_next", True),
        ("detail_cost", "cost", True),
    ):
        element = _element(page, name, obs)
        if element is None:
            continue
        text, _matched = _read_text(uimap, frame, ocr, element, obs, optional=optional)
        if text is not None:
            obs.texts[key] = text

    # 「等级达到上限」：read_text 的 expect 命中了才记，没命中只说明不是满级
    element = _element(page, "text_level_max", obs)
    if element is not None:
        _text, matched = _read_text(uimap, frame, ocr, element, obs, optional=True)
        if matched:
            obs.texts["level_max"] = "max"

    # 两颗橙色按钮：搜索区按颜色找，不靠固定框
    for name, search, ratio_key in (
        ("btn_level", LEVEL_SEARCH, "level_ratio"),
        ("btn_enhance", ENHANCE_SEARCH, "enhance_ratio"),
    ):
        element = _element(page, name, obs)
        if element is None:
            continue
        state, ratio = _orange_button(image, element, search, obs)
        obs.buttons[name] = state
        obs.colors[ratio_key] = ratio

    element = _element(page, "back_to_cards", obs)
    if element is not None:
        obs.buttons["back_to_cards"] = _presence(uimap, image, element, obs, warn_absent=True)

    # 建筑升级中再点左边的按钮会弹出「动员令加速」：属于误开，必须先关
    anchor = _element(page, "anchor_accel_dialog", obs)
    if anchor is not None and _match(uimap, image, anchor, obs) >= MATCH_MIN_SCORE:
        obs.modal = MODAL_ACCEL
        obs.note("「动员令加速」弹窗开着（误开，先关，别点确认）")

    for name in ("btn_accel_close", "btn_accel_confirm"):
        element = _element(page, name, obs)
        if element is not None:
            # 关按钮只在弹窗开着时有意义；不在是常态，不记 note
            obs.buttons[name] = _presence(uimap, image, element, obs, warn_absent=False)

    return obs


# ---------------------------------------------------------------- 一键升级面板


def read_onekey_panel(uimap: UiMap, frame, ocr) -> Observation:
    """读「一键升级面板」：升级按钮亮不亮、勾选框勾没勾、面板 X 在不在。"""
    obs = Observation()
    page = _page(uimap, PAGE_ONEKEY, obs)
    if page is None:
        return obs
    image = frame.image

    anchor = _element(page, "anchor_base_first", obs)
    marker = 0.0 if anchor is None else _match(uimap, image, anchor, obs)
    # 面板认没认对：锚点分数进日志，排查"面板明明开着却没认出来"
    obs.texts["panel_marker"] = f"{marker:.3f}"

    element = _element(page, "btn_upgrade", obs)
    if element is not None:
        # 面板里的「升级」位置固定，但灰掉时没有实心橙色块：search 与 fallback 同框
        state = button_state(image, search=element.box, fallback_box=element.box)
        obs.buttons["btn_upgrade"] = state
        if not state.present:
            obs.note("「一键升级面板」的「升级」是灰的（现在点不动）")

    element = _element(page, "chk_base_first", obs)
    if element is not None:
        obs.buttons["chk_base_first"] = _presence(uimap, image, element, obs, warn_absent=False)
        # 勾上才是橙色：框里的橙色占比就是"勾没勾"
        obs.colors["base_first"] = _orange_in(image, element.box)

    element = _element(page, "btn_panel_close", obs)
    if element is not None:
        obs.buttons["btn_panel_close"] = _presence(uimap, image, element, obs, warn_absent=True)

    return obs
