"""「基地主界面」「基地建设」两页的读数。

观测层只回答"屏幕上有什么"，不做业务判断：这里不判断能不能扩建、谁该先升，
也不产生任何点击（倒计时只是读数，点不点、拖不拖是 `agent` 的事）。
`page` / `score` / `ts` 由 `observer` 统一填，这里不碰，也不设 `blank`。

几条硬规矩（`observation.py` 的契约）：

- 读不到 → `None` / `False` / 空元组 + 一句中文 `note` 说明为什么没读到，
  绝不填一个看起来合理的默认值。
- 队列 `0/2` 是有效读数（两个槽都没在用），不是"没读到"；`3/2` 这种
  已用比总数还大的才是读花了。
- `match_element` 需要模板：`ui.toml` 里没配 `template` 的元素永远判不出
  在不在，这时只记 note、`present=False`，不猜。
"""

from __future__ import annotations

import re

from ..core.digits import DigitReader
from ..core.uimap import CardRow, Element, PageMap, Timer
from .buttons import button_state, red_ratio
from .observation import MODAL_EXPAND, PAGE_NAMES, ButtonState, Observation

# 队列计数：OCR 会把「1 / 2」拆开或带空格，两边都容忍。
QUEUE_RE = re.compile(r"(\d+)\s*/\s*(\d+)")

# 模板匹配判"在不在"的默认下限。实测同一个控件 1.000、别的画面 ≤0.60；取
# 页面认定阈值 `uimap.PAGE_THRESHOLD`（0.85），和 `read_detail` 用同一个值。
# `Element` 目前没有 threshold 字段，将来加上了就用元素自己的。
MATCH_MIN = 0.85

# 卡片列表：名字和等级数字算同一行的最大纵向像素差（`ui.toml` 的 4x3 卡片栏）。
CARD_ROW_TOL = 24
# 扩建条件清单是「名字在上、等级在下」的两行布局，容差要放宽
# （来源：`core/uimap.read_cards` 的 docstring + 扩建面板真机实测 45px）。
COND_ROW_TOL = 45

# 基地等级的数字模板读取器：模板在 assets/templates/digits，只加载一次。
# 缺模板时 `read` 返回 (None, 0.0)，这里不猜"几本"。
_DIGITS: DigitReader | None = None


def _digits() -> DigitReader:
    global _DIGITS
    if _DIGITS is None:
        _DIGITS = DigitReader()
    return _DIGITS


# ---------------------------------------------------------------- 小工具


def _page(uimap, name: str, out: Observation) -> PageMap | None:
    """取页面；地图里没有这一页就记 note，返回 None。"""
    getter = getattr(uimap, "page", None)
    page = getter(name) if getter is not None else None
    if page is None:
        out.note(f"界面地图里没有「{name}」页")
    return page


def _find(page: PageMap | None, name: str, out: Observation) -> Element | None:
    """取元素；缺元素只 note，调用方按中性值处理。"""
    element = page.find(name) if page is not None else None
    if element is None:
        out.note(f"界面地图里缺少元素「{name}」")
    return element


def _match_min(element: Element) -> float:
    """元素自带 threshold 优先（`ui.toml` 里 `threshold = ...`），否则用全局值。"""
    value = getattr(element, "threshold", None)
    try:
        return float(value) if value is not None else MATCH_MIN
    except (TypeError, ValueError):
        return MATCH_MIN


def _texts(uimap, frame, element: Element, ocr, out: Observation) -> list[str]:
    """OCR 读一个 text 元素；OCR 坏了只是这一项读不到，不抛异常。"""
    try:
        texts, _ok = uimap.read_text(frame, element, ocr)
    except Exception as exc:  # OCR 是外部依赖，读崩了不能拖垮整帧
        out.note(f"读「{element.name}」失败：{exc}")
        return []
    return [str(text) for text in texts]


def _cards(
    uimap, frame, element: Element, ocr, out: Observation, row_tol: int
) -> list[CardRow]:
    try:
        rows = uimap.read_cards(frame, element, ocr, row_tol=row_tol)
    except Exception as exc:
        out.note(f"读「{element.name}」失败：{exc}")
        return []
    return list(rows)


def _timers_of(uimap, frame, element: Element, ocr, out: Observation) -> list[Timer]:
    try:
        timers = uimap.read_timers(frame, element, ocr)
    except Exception as exc:
        out.note(f"读「{element.name}」失败：{exc}")
        return []
    return list(timers)


def _score(uimap, image, element: Element, out: Observation) -> float | None:
    """模板分；没有模板或匹配崩了返回 None（= 判不出，调用方必须按不确定处理）。"""
    if not getattr(element, "template", None):
        out.note(f"「{element.name}」没有模板，判不出在不在（需要在校准中心存一张）")
        return None
    try:
        return float(uimap.match_element(image, element))
    except Exception as exc:
        out.note(f"匹配「{element.name}」失败：{exc}")
        return None


def _parse_queue(raw: str, out: Observation) -> tuple[int, int] | None:
    """「1/2」→ (1, 2)；读不懂就 None + note。已用 > 总数算读花了。"""
    match = QUEUE_RE.search(raw or "")
    if match is None:
        out.note(f"队列计数读不懂：{raw or '（没读到文字）'}")
        return None
    used, total = int(match.group(1)), int(match.group(2))
    if used > total:
        out.note(f"队列计数读不懂：{raw}")
        return None
    return used, total


def _text(uimap, frame, ocr, page: PageMap | None, name: str, out: Observation) -> str | None:
    """读一个 text 元素的原文（多块文字按 OCR 顺序拼起来）。"""
    element = _find(page, name, out)
    if element is None:
        return None
    raw = "".join(_texts(uimap, frame, element, ocr, out)).strip()
    if not raw:
        out.note(f"没读到「{name}」的文字")
        return None
    return raw


def _presence(uimap, image, element: Element, out: Observation) -> ButtonState:
    """模板匹配判"在不在"；灰/亮一律 None（这类按钮不判灰亮）。"""
    score = _score(uimap, image, element, out)
    present = score is not None and score >= _match_min(element)
    if score is not None and not present:
        out.note(f"没匹配到「{element.name}」（{score:.2f}）")
    return ButtonState(present=present, enabled=None, box=element.box)


def _presence_quiet(uimap, image, element: Element, out: Observation) -> ButtonState:
    """同上，但"不在"时不记 note：加速弹窗平时就是不开的，别每帧刷一条。"""
    score = _score(uimap, image, element, out)
    present = score is not None and score >= _match_min(element)
    return ButtonState(present=present, enabled=None, box=element.box)


# ---------------------------------------------------------------- 基地主界面


def read_base_main(uimap, frame, ocr) -> Observation:
    """读「基地主界面」：建造队列、倒计时药丸、两个按钮的在不在。"""
    out = Observation()
    image = getattr(frame, "image", None)
    if image is None or getattr(image, "size", 0) == 0:
        out.note("基地主界面：没有画面，什么都没读")
        return out

    page = _page(uimap, PAGE_NAMES["base_main"], out)

    element = _find(page, "text_queue_counter", out)
    if element is not None:
        out.queue = _parse_queue("".join(_texts(uimap, frame, element, ocr, out)), out)

    out.timers = _read_base_timers(uimap, frame, ocr, page, out)

    for name in ("btn_base_build", "btn_back_map"):
        element = _find(page, name, out)
        if element is not None:
            out.buttons[name] = _presence(uimap, image, element, out)
    # 「动员令加速」弹窗盖在这一页上时，X 和「确认」都得找得到（点不点由 agent 定）
    for name in ("btn_accel_close", "btn_accel_confirm"):
        element = _find(page, name, out)
        if element is not None:
            out.buttons[name] = _presence_quiet(uimap, image, element, out)
    return out


def _read_base_timers(uimap, frame, ocr, page: PageMap | None, out: Observation) -> tuple[Timer, ...]:
    """扩建计时固定框 + 建筑升级药丸区，expand 在前，按 `Timer.id` 去重。

    只读：`ui.toml` 里这两个元素没有 `to`，这里也不产生任何点击。
    """
    merged: list[Timer] = []
    seen: set[str] = set()
    for name in ("timer_expand", "timer_zone"):
        element = _find(page, name, out)
        if element is None:
            continue
        for timer in _timers_of(uimap, frame, element, ocr, out):
            if timer.id in seen:
                continue
            seen.add(timer.id)
            merged.append(timer)
    if not merged:
        out.note("没读到倒计时（没在扩建/升级时这是正常的）")
    return tuple(merged)


# ---------------------------------------------------------------- 基地建设


def read_base_build(uimap, frame, ocr) -> Observation:
    """读「基地建设」：建筑卡片、面板文字、扩建浮层、按钮与条件红字。

    这里**不判断**"能不能扩建"：只把条件清单、红字占比、面板按钮灰亮报上去，
    判不判、点不点是 `agent` 的事。
    """
    out = Observation()
    image = getattr(frame, "image", None)
    if image is None or getattr(image, "size", 0) == 0:
        out.note("基地建设：没有画面，什么都没读")
        return out

    page = _page(uimap, PAGE_NAMES["base_build"], out)

    # 1) 底部建筑卡片
    element = _find(page, "cards", out)
    if element is not None:
        out.cards = tuple(_cards(uimap, frame, element, ocr, out, CARD_ROW_TOL))
        if not out.cards:
            out.note("没读到建筑卡片")

    # 2) 文字读数（原文照抄，解析交给上层）
    for name, key in (
        ("text_port_counter", "port_counter"),
        ("expand_cost", "expand_cost"),
        ("expand_duration", "expand_duration"),
    ):
        value = _text(uimap, frame, ocr, page, name, out)
        if value is not None:
            out.texts[key] = value

    _read_base_level(frame, page, out)

    # 3) 扩建面板浮层
    out.modal = _read_modal(uimap, image, page, out)

    # 4) 按钮
    for name in ("expand_submit", "expand_modal_close"):
        element = _find(page, name, out)
        if element is not None:
            out.buttons[name] = _read_button(image, element, out)
    element = _find(page, "back", out)
    if element is not None:
        out.buttons["back"] = _presence(uimap, image, element, out)
    # 「动员令加速」弹窗盖在这一页上时，X 和「确认」都得找得到（点不点由 agent 定）
    for name in ("btn_accel_close", "btn_accel_confirm"):
        element = _find(page, name, out)
        if element is not None:
            out.buttons[name] = _presence_quiet(uimap, image, element, out)

    # 5) 条件红字 + 条件清单
    _read_cond_warn(uimap, image, frame, ocr, page, out)
    _read_conditions(uimap, frame, ocr, page, out)
    return out


def _read_base_level(frame, page: PageMap | None, out: Observation) -> None:
    """徽章上的「几本」：DigitReader 模板匹配，读不出就 note 且不写这一项。"""
    element = _find(page, "base_level", out)
    if element is None:
        return
    image = frame.image
    height, width = image.shape[:2]
    try:
        number, score = _digits().read(image, element.px(width, height))
    except Exception as exc:
        out.note(f"读基地等级失败：{exc}")
        return
    if number is None:
        out.note(f"基地等级读不出（模板分 {score:.2f}，缺数字模板？）")
        return
    out.texts["base_level"] = str(number)


def _read_modal(uimap, image, page: PageMap | None, out: Observation) -> str | None:
    """「基地扩建」面板打开没有：命中模板就 modal=expand，否则 None。"""
    element = _find(page, "expand_modal", out)
    if element is None:
        return None
    score = _score(uimap, image, element, out)
    if score is None:
        return None
    if score >= _match_min(element):
        return MODAL_EXPAND
    out.note(f"没匹配到「{element.name}」（{score:.2f}）：扩建面板没开")
    return None


def _read_button(image, element: Element, out: Observation) -> ButtonState:
    """橙色块判灰亮：搜索区 = 标定框，找不到实心块再用标定框量橙色占比。"""
    try:
        state = button_state(image, search=element.box, fallback_box=element.box)
    except Exception as exc:
        out.note(f"读按钮「{element.name}」失败：{exc}")
        return ButtonState(present=False, enabled=None, box=element.box)
    if not state.present:
        out.note(f"没找到按钮「{element.name}」")
    return ButtonState(
        present=state.present,
        enabled=state.enabled,
        text=state.text,
        box=state.box or element.box,
    )


def _read_cond_warn(uimap, image, frame, ocr, page: PageMap | None, out: Observation) -> None:
    """「扩建条件未全部满足」横条：红字占比 + 文字匹配（面板没开时是空的）。"""
    element = _find(page, "expand_cond_warn", out)
    if element is None:
        return
    height, width = image.shape[:2]
    try:
        out.colors["cond_warn_red"] = red_ratio(image, element.px(width, height))
    except Exception as exc:
        out.note(f"读「{element.name}」红字占比失败：{exc}")
    value = _text(uimap, frame, ocr, page, "expand_cond_warn", out)
    if value is not None:
        out.texts["cond_warn"] = value


def _read_conditions(uimap, frame, ocr, page: PageMap | None, out: Observation) -> None:
    """扩建条件清单：每行「建筑 当前/要求」，用 " | " 拼成一条文字。"""
    element = _find(page, "expand_conditions", out)
    if element is None:
        return
    rows = _cards(uimap, frame, element, ocr, out, COND_ROW_TOL)
    if not rows:
        out.note("没读到扩建条件清单")
        return
    out.texts["expand_conditions"] = " | ".join(row.label for row in rows)
