"""「基地主界面」「基地建设」读数函数：假 OCR + 合成小帧，不连真机、不读 reports/。

为什么要单测这一层：它把"画面上有什么"翻译成 `Observation`，上层 `agent`
全靠它做决定。这里最容易出的错不是崩溃，而是**静默地填一个看起来合理的值**
（把 `0/2` 当成"没读到"、把读不懂的队列当成 `None`、把缺模板的按钮当成"在"）。
所以每个用例都在钉住"读不到 → 中性值 + note"。

假数据的形状照抄 `core/ocr.py` 的 `OcrItem`（text / score / box / cx / cy）和
`core/uimap.py` 的元素定义；坐标都不用跟真机一致，只要落在对应元素框里、
相对位置（名字在时间左边、等级在名字右边）跟前端一致即可。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from ilafk.core.capture import Frame
from ilafk.core.uimap import Element, PageMap, UiMap, read_timers
from ilafk.ui import read_base
from ilafk.ui.observation import MODAL_EXPAND, PAGE_NAMES, PAGE_UNKNOWN

FRAME_W, FRAME_H = 400, 300
MAIN_PAGE = PAGE_NAMES["base_main"]
BUILD_PAGE = PAGE_NAMES["base_build"]

# 橙色实心块（HSV H≈16、S=255、V=255）：`buttons.button_state` 认得出可点按钮。
ORANGE = (0, 140, 255)
# 红色字（HSV H≈0）：扩建条件没满足时那几个数字就是这个颜色。
RED = (0, 0, 255)
BACKGROUND = 40


# ---------------------------------------------------------------- 假件


@dataclass
class FakeItem:
    """和 `core.ocr.OcrItem` 同形：`read_cards` 要 cx/cy，`read_timers` 要 box。"""

    text: str
    box: tuple[int, int, int, int]
    score: float = 0.9

    @property
    def cx(self) -> int:
        return (self.box[0] + self.box[2]) // 2

    @property
    def cy(self) -> int:
        return (self.box[1] + self.box[3]) // 2


class FakeOcr:
    """假 OCR：不跑模型，原样吐出预置的 (文字, 像素框)。

    真 OCR 一次只认传进去的那块 ROI，假 OCR 看不到区域偏移，只能按
    "这块图多大"来分：`by_size` 里的尺寸命中就用那一组，否则用 `items`。
    需要把"扩建固定框里的时间"和"药丸区里的时间"分开时用 `by_size`
    （不然固定框里的时间会被药丸区也算成一颗建筑药丸）。
    """

    def __init__(self, items=(), by_size: dict[tuple[int, int], list] | None = None) -> None:
        self.items = list(items)
        self.by_size = dict(by_size or {})

    def read(self, image, min_score: float = 0.0, **kwargs):
        height, width = image.shape[:2]
        raw = self.by_size.get((width, height), self.items)
        return [FakeItem(text, box) for text, box in raw]


class FakeDigits:
    """假数字模板读取器：`DigitReader.read` 的 (数字 | None, 分数)。"""

    def __init__(self, number: int | None, score: float = 1.0) -> None:
        self.number = number
        self.score = score
        self.calls: list[tuple[int, int, int, int]] = []

    def read(self, image, box):
        self.calls.append(box)
        return self.number, self.score


class FakeUiMap:
    """不过模板文件的 UiMap：页面由用例给，模板分由用例给。

    `read_text` / `read_cards` 直接复用真实现（它们不碰 self），
    这样被测的仍然是"切框、分行、名字配等级"这些真逻辑。
    """

    def __init__(self, pages: dict[str, PageMap] | None = None, scores: dict[str, float] | None = None) -> None:
        self.pages = dict(pages or {})
        self.scores = dict(scores or {})

    def page(self, name: str) -> PageMap | None:
        return self.pages.get(name)

    def read_text(self, frame, element, ocr, min_score: float = 0.45):
        return UiMap.read_text(self, frame, element, ocr, min_score=min_score)

    def read_cards(self, frame, element, ocr, scale: float = 1.6, row_tol: int = 24):
        return UiMap.read_cards(self, frame, element, ocr, scale=scale, row_tol=row_tol)

    def read_timers(self, frame, element, ocr, **kwargs):
        return read_timers(frame, element, ocr, **kwargs)

    def match_element(self, image, element) -> float:
        return self.scores.get(element.name, 0.0)


@pytest.fixture(autouse=True)
def _no_real_digit_templates(monkeypatch):
    """默认"读不出基地等级"：单测不依赖 assets/templates/digits 里存了哪些数字。"""

    monkeypatch.setattr(read_base, "_DIGITS", FakeDigits(None, 0.0))


# ---------------------------------------------------------------- 合成帧 / 元素


def _box(x0: int, y0: int, x1: int, y1: int) -> tuple[float, float, float, float]:
    """像素框 → 归一化框（和 `ui.toml` 同一个坐标系）。"""
    return (x0 / FRAME_W, y0 / FRAME_H, x1 / FRAME_W, y1 / FRAME_H)


def _frame(image=None) -> Frame:
    canvas = np.full((FRAME_H, FRAME_W, 3), BACKGROUND, np.uint8) if image is None else image
    return Frame(canvas, 0.0, (0, 0, FRAME_W, FRAME_H), "file")


def _main_elements() -> list[Element]:
    return [
        Element("text_queue_counter", "text", _box(180, 282, 230, 297), expect=r"\d+/\d+"),
        Element("timer_expand", "timer", _box(170, 240, 230, 275), optional=True),
        Element("timer_zone", "timers", _box(240, 270, 385, 297)),
        Element("btn_base_build", "button", _box(240, 282, 290, 297), template="tpl_base_build"),
        Element("btn_back_map", "back", _box(10, 282, 50, 297), template="tpl_back_map"),
    ]


def _build_elements() -> list[Element]:
    return [
        Element("cards", "list", _box(0, 235, 190, 297), rows=4, cols=3),
        Element("text_port_counter", "text", _box(230, 282, 262, 297), expect=r"\d+/\d+"),
        Element("base_level", "digit", _box(10, 250, 60, 290)),
        Element("expand_cost", "text", _box(300, 200, 380, 215), optional=True),
        Element("expand_duration", "text", _box(300, 218, 380, 233), optional=True),
        Element("expand_modal", "image", _box(130, 60, 170, 76), template="anchor_expand_modal", optional=True),
        Element("expand_modal_close", "button", _box(300, 60, 320, 76), optional=True),
        Element("expand_cond_warn", "text", _box(160, 140, 240, 155), expect="条件", optional=True),
        Element("expand_conditions", "list", _box(130, 170, 280, 200), rows=2, cols=2, optional=True),
        Element("expand_submit", "button", _box(130, 215, 270, 270), optional=True),
        Element("back", "back", _box(360, 20, 390, 40), template="tpl_back"),
    ]


def _main_map(scores: dict[str, float] | None = None) -> FakeUiMap:
    default = {"btn_base_build": 0.96, "btn_back_map": 0.93}
    page = PageMap(MAIN_PAGE, _main_elements())
    return FakeUiMap({MAIN_PAGE: page}, default if scores is None else scores)


def _build_map(scores: dict[str, float] | None = None) -> FakeUiMap:
    default = {"expand_modal": 0.0, "back": 0.95}
    page = PageMap(BUILD_PAGE, _build_elements())
    return FakeUiMap({BUILD_PAGE: page}, default if scores is None else scores)


def _element(uimap: FakeUiMap, page_name: str, name: str) -> Element:
    element = uimap.page(page_name).find(name)
    assert element is not None, f"{page_name} 缺少 {name}"
    return element


def _roi_size(uimap: FakeUiMap, page_name: str, name: str, scale: float) -> tuple[int, int]:
    """元素 ROI 放大 `scale` 倍后的 (宽, 高)：`FakeOcr.by_size` 的键。"""
    x0, y0, x1, y1 = _element(uimap, page_name, name).px(FRAME_W, FRAME_H)
    return (round((x1 - x0) * scale), round((y1 - y0) * scale))


# ---------------------------------------------------------------- 基地主界面：队列


def test_base_main_reads_queue_counter():
    """1/2 → (1, 2)：正常读数不产生任何 note。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr([("1/2", (0, 0, 20, 10))]))
    assert obs.queue == (1, 2)
    assert not any("队列计数" in note for note in obs.notes), obs.notes


def test_base_main_queue_zero_is_a_valid_reading():
    """0/2 是"两个槽都没在用"，不是"没读到"：必须是 (0, 2) 而不是 None。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr([("0/2", (0, 0, 20, 10))]))
    assert obs.queue == (0, 2)
    assert not any("队列计数" in note for note in obs.notes), obs.notes


def test_base_main_queue_garbage_is_none_with_note():
    """读不懂就 None + 原文进 note，绝不猜成 0/0。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr([("xx", (0, 0, 20, 10))]))
    assert obs.queue is None
    assert any("队列计数读不懂" in note and "xx" in note for note in obs.notes), obs.notes


def test_base_main_queue_rejects_used_over_total():
    """已用 3 > 总数 2 说明 OCR 读花了，按读不懂处理。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr([("3/2", (0, 0, 20, 10))]))
    assert obs.queue is None
    assert any("队列计数读不懂" in note for note in obs.notes), obs.notes


# ---------------------------------------------------------------- 基地主界面：计时


# 扩建固定框里只有一个时间；药丸区里每颗药丸 = 「名字 + 时间」两行，
# 两行纵向相接（真机实测间隙 0~1px），名字在时间左边。
EXPAND_TIMER_ITEMS = [("01:12:00", (10, 10, 100, 30))]
PILL_ITEMS = [
    ("仓库扩展", (0, 0, 60, 12)),
    ("01:09:13", (70, 0, 200, 12)),
    ("通用港口4", (0, 28, 60, 40)),
    ("01:14:06", (70, 28, 200, 40)),
]


def _timer_ocr(uimap: FakeUiMap) -> FakeOcr:
    """两块计时区域的字分开给：假 OCR 分不出区域偏移，只能按 ROI 尺寸分。"""
    return FakeOcr(
        by_size={
            _roi_size(uimap, MAIN_PAGE, "timer_expand", 2.0): EXPAND_TIMER_ITEMS,
            _roi_size(uimap, MAIN_PAGE, "timer_zone", 2.0): PILL_ITEMS,
        }
    )


def test_base_main_merges_expand_and_build_timers():
    """扩建计时 + 建筑药丸合进一个 tuple，expand 在前，区内的按横向位置排。"""
    uimap = _main_map()
    obs = read_base.read_base_main(uimap, _frame(), _timer_ocr(uimap))
    assert [timer.kind for timer in obs.timers] == ["expand", "build", "build"]
    assert [timer.id for timer in obs.timers] == ["expand", "build:仓库扩展", "build:通用港口4"]
    assert [timer.owner for timer in obs.timers] == [None, "仓库扩展", "通用港口4"]
    assert [timer.seconds for timer in obs.timers] == [4320, 4153, 4446]


def test_base_main_dedupes_timers_by_id():
    """OCR 把同一颗药丸读两遍时，只留一个（否则上层会以为有两栋在升级）。"""
    uimap = _main_map()
    ocr = FakeOcr(
        by_size={
            _roi_size(uimap, MAIN_PAGE, "timer_expand", 2.0): [],
            _roi_size(uimap, MAIN_PAGE, "timer_zone", 2.0): [
                ("仓库扩展", (0, 0, 60, 12)),
                ("01:09:13", (70, 0, 200, 12)),
                ("仓库扩展", (0, 0, 60, 12)),
                ("01:09:13", (70, 0, 200, 12)),
            ],
        }
    )
    obs = read_base.read_base_main(uimap, _frame(), ocr)
    assert [timer.kind for timer in obs.timers] == ["build"]
    assert [timer.id for timer in obs.timers] == ["build:仓库扩展"]


def test_base_main_without_timers_reports_empty_tuple():
    """没在扩建也没升级：空元组 + note，不是异常，也不是编出来的 0 秒。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr())
    assert obs.timers == ()
    assert any("没读到倒计时" in note for note in obs.notes), obs.notes


# ---------------------------------------------------------------- 基地主界面：按钮


def test_base_main_reads_button_presence():
    """模板命中就算在；这两个按钮不判灰亮，enabled 一律 None，框用标定框。"""
    uimap = _main_map()
    obs = read_base.read_base_main(uimap, _frame(), FakeOcr())
    for name in ("btn_base_build", "btn_back_map"):
        state = obs.buttons[name]
        assert state.present is True
        assert state.enabled is None
        assert state.box == _element(uimap, MAIN_PAGE, name).box


def test_base_main_buttons_below_threshold_are_absent():
    """模板分不够就是"不在"，并留一条 note 说明分数。"""
    obs = read_base.read_base_main(_main_map({"btn_base_build": 0.4}), _frame(), FakeOcr())
    assert obs.buttons["btn_base_build"].present is False
    assert obs.buttons["btn_base_build"].enabled is None
    assert any("btn_base_build" in note and "0.40" in note for note in obs.notes), obs.notes


def test_base_main_button_without_template_is_absent_not_guessed():
    """没有模板就永远判不出在不在：present=False + note，分数表里有值也不能认。"""
    page = PageMap(MAIN_PAGE, [Element("btn_base_build", "button", _box(240, 282, 290, 297))])
    uimap = FakeUiMap({MAIN_PAGE: page}, {"btn_base_build": 0.99})
    obs = read_base.read_base_main(uimap, _frame(), FakeOcr())
    assert obs.buttons["btn_base_build"].present is False
    assert any("没有模板" in note for note in obs.notes), obs.notes


# ---------------------------------------------------------------- 基地主界面：缺东西


def test_base_main_missing_page_is_neutral():
    """地图里整页都没有：中性值 + note，不抛异常。"""
    obs = read_base.read_base_main(FakeUiMap(), _frame(), FakeOcr())
    assert obs.queue is None
    assert obs.timers == ()
    assert obs.buttons == {}
    assert any("界面地图里没有" in note for note in obs.notes), obs.notes


def test_base_main_missing_elements_are_noted():
    """页面在、元素全缺：每一项都留一句中文，别静默。"""
    page = PageMap(MAIN_PAGE, [])
    obs = read_base.read_base_main(FakeUiMap({MAIN_PAGE: page}), _frame(), FakeOcr())
    assert obs.queue is None
    for name in ("text_queue_counter", "timer_expand", "timer_zone", "btn_base_build", "btn_back_map"):
        assert any(name in note for note in obs.notes), (name, obs.notes)


def test_base_main_empty_image_is_neutral():
    """空帧（抓帧失败）不能崩：只留一条 note。"""
    obs = read_base.read_base_main(_main_map(), _frame(np.zeros((0, 0, 3), np.uint8)), FakeOcr())
    assert obs.queue is None
    assert obs.timers == ()
    assert obs.notes


def test_base_main_leaves_page_score_and_ts_to_observer():
    """page / score / ts / blank 归 observer 填，读数函数不碰。"""
    obs = read_base.read_base_main(_main_map(), _frame(), FakeOcr([("1/2", (0, 0, 20, 10))]))
    assert obs.page == PAGE_UNKNOWN
    assert obs.score == 0.0
    assert obs.ts == 0.0
    assert obs.blank is False


# ---------------------------------------------------------------- 基地建设：卡片与文字


CARD_ITEMS = [
    ("通用港口3", (10, 10, 110, 30)),
    ("3/4", (120, 10, 160, 30)),
    ("仓库扩展", (170, 10, 270, 30)),
    ("2/5", (280, 10, 320, 30)),
]


def test_base_build_reads_cards():
    """卡片 = 名字 + 当前/满级，按视觉顺序（先 x 后 y）排成 tuple。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr(CARD_ITEMS))
    assert [(row.name, row.cur, row.total) for row in obs.cards] == [
        ("通用港口3", 3, 4),
        ("仓库扩展", 2, 5),
    ]


def test_base_build_reads_port_counter_text():
    """port_counter 保留 OCR 原文（解析是上层的事）。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr([("2/3", (0, 0, 20, 10))]))
    assert obs.texts["port_counter"] == "2/3"


def test_base_build_reads_expand_cost_and_duration():
    """扩建消耗 / 预计耗时照抄原文，不做数值解析。"""
    uimap = _build_map()
    cost = read_base.read_base_build(uimap, _frame(), FakeOcr([("1,200/2,000", (0, 0, 20, 10))]))
    assert cost.texts["expand_cost"] == "1,200/2,000"
    duration = read_base.read_base_build(uimap, _frame(), FakeOcr([("02:00:00", (0, 0, 20, 10))]))
    assert duration.texts["expand_duration"] == "02:00:00"


def test_base_build_base_level_is_a_string(monkeypatch):
    """基地等级读成字符串数字（模板匹配，不是 OCR）。"""
    digits = FakeDigits(4)
    monkeypatch.setattr(read_base, "_DIGITS", digits)
    uimap = _build_map()
    obs = read_base.read_base_build(uimap, _frame(), FakeOcr())
    assert obs.texts["base_level"] == "4"
    assert digits.calls == [_element(uimap, BUILD_PAGE, "base_level").px(FRAME_W, FRAME_H)]


def test_base_build_missing_digit_template_leaves_level_empty():
    """缺数字模板：不猜，texts 里没有 base_level，但有一条 note。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr())
    assert "base_level" not in obs.texts
    assert any("基地等级读不出" in note for note in obs.notes), obs.notes


# ---------------------------------------------------------------- 基地建设：浮层与按钮


def test_base_build_modal_open():
    """「基地扩建」标题模板命中 → modal = expand。"""
    obs = read_base.read_base_build(_build_map({"expand_modal": 0.99}), _frame(), FakeOcr())
    assert obs.modal == MODAL_EXPAND


def test_base_build_modal_closed():
    """没命中 → modal = None，并说明是因为没匹配到，而不是读崩了。"""
    obs = read_base.read_base_build(_build_map({"expand_modal": 0.3}), _frame(), FakeOcr())
    assert obs.modal is None
    assert any("expand_modal" in note and "0.30" in note for note in obs.notes), obs.notes


def test_base_build_reads_buttons():
    """expand_submit 是橙色实心块 → 可点；close 区域没橙色 → 不在；back 走模板匹配。"""
    image = np.full((FRAME_H, FRAME_W, 3), BACKGROUND, np.uint8)
    image[220:268, 135:265] = ORANGE
    obs = read_base.read_base_build(_build_map(), _frame(image), FakeOcr())

    submit = obs.buttons["expand_submit"]
    assert submit.present is True
    assert submit.enabled is True
    assert submit.box is not None

    close = obs.buttons["expand_modal_close"]
    assert close.present is False
    assert close.enabled is False
    assert close.box is not None

    back = obs.buttons["back"]
    assert back.present is True
    assert back.enabled is None


def test_base_build_cond_warn_red_ratio_and_text():
    """条件未满足的红字：red_ratio 进 colors，横条文字进 texts。"""
    image = np.full((FRAME_H, FRAME_W, 3), BACKGROUND, np.uint8)
    image[142:153, 164:236] = RED
    obs = read_base.read_base_build(
        _build_map(), _frame(image), FakeOcr([("扩建条件未全部满足", (0, 0, 20, 10))])
    )
    assert obs.colors["cond_warn_red"] > 0.2
    assert obs.texts["cond_warn"] == "扩建条件未全部满足"


def test_base_build_cond_warn_without_red():
    """没有红字时占比是 0.0（"读到了，没有红"），不是缺项。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr())
    assert obs.colors["cond_warn_red"] == 0.0


# ---------------------------------------------------------------- 基地建设：条件清单


CONDITION_ITEMS = [
    ("通用港口3", (10, 5, 100, 25)),
    ("3/4", (120, 5, 160, 25)),
    ("主力舰生产线", (180, 5, 260, 25)),
    ("1/4", (270, 5, 310, 25)),
]


def test_base_build_conditions_joined_with_pipe():
    """条件清单每行「建筑 当前/要求」，用 " | " 拼成一条文字。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr(CONDITION_ITEMS))
    assert obs.texts["expand_conditions"] == "通用港口3 3/4 | 主力舰生产线 1/4"


def test_base_build_missing_conditions_are_noted():
    """条件区没读到（面板没开）：不写这一项，只 note。"""
    obs = read_base.read_base_build(_build_map(), _frame(), FakeOcr())
    assert "expand_conditions" not in obs.texts
    assert any("扩建条件" in note for note in obs.notes), obs.notes


# ---------------------------------------------------------------- 基地建设：缺东西


def test_base_build_missing_page_is_neutral():
    """整页缺失：卡片空、texts 空、modal=None，且每项都有 note。"""
    obs = read_base.read_base_build(FakeUiMap(), _frame(), FakeOcr())
    assert obs.cards == ()
    assert obs.texts == {}
    assert obs.modal is None
    assert any("界面地图里没有" in note for note in obs.notes), obs.notes


def test_base_build_empty_image_is_neutral():
    """空帧不能崩。"""
    obs = read_base.read_base_build(_build_map(), _frame(np.zeros((0, 0, 3), np.uint8)), FakeOcr())
    assert obs.cards == ()
    assert obs.modal is None
    assert obs.notes


def test_base_build_does_not_decide_expandability():
    """读数层不判断"能不能扩建"：条件没满足也不设任何决策字段。"""
    obs = read_base.read_base_build(_build_map({"expand_modal": 0.99}), _frame(), FakeOcr())
    assert obs.modal == MODAL_EXPAND
    assert obs.cards == ()
    assert obs.texts.get("expand_conditions") is None
