"""界面地图：页面、区域、按钮跳转全部来自 assets/ui.toml。

设计目标：**界面知识不再散落在代码里**。
每个页面由若干「元素」描述：

    anchor  识别基准：模板匹配命中就算在这一页（可多个，任一命中即可）
    text    数据区：OCR 读文字，可带正则校验（如队列 1/2）
    image   状态图：模板匹配读"亮/灰、勾没勾"
    list    列表区：整块框选，按 y 分行、按 x 分列，给卡片识别用
    button  点击区：点了会到 to 指定的页面
    back    返回区：同上，语义上表示"回上一页"
    timer   单框倒计时：固定位置只有一个计时（扩建）
    timers  倒计时区域：区域内发现若干"药丸"，只读、永不点击
    drag    拖拽区：按住左键拖 (dx, dy)
    digit   数字区：模板匹配读数字（基地等级）

文件由校准中心生成，也可以手改。坐标全部是归一化（0~1，相对游戏客户区），
换分辨率不用重标。
"""

from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

from .ocr import parse_seconds
from .paths import TEMPLATES, UI_MAP_FILE
from .vision import TemplateCache, find_best

log = logging.getLogger(__name__)

ELEMENT_TYPES = (
    "anchor",
    "text",
    "image",
    "list",
    "button",
    "back",
    "drag",
    "digit",
    "timer",
    "timers",
)

# 倒计时文字只有十几像素高，OCR 的置信度普遍偏低，卡太严会把真实计时漏掉
TIMER_MIN_SCORE = 0.3
# 区域发现时建筑名必须在时间左边这个距离内，超出就是隔壁药丸的名字
TIMER_OWNER_MAX_DX = 200
# 建筑名和下面的时间在纵向上"相接"的容差（OCR 两框实测间隙 0~1px）
TIMER_ROW_TOL = 6
# 区域发现出来的都是建筑升级药丸，扩建走 timer 固定框
TIMER_KIND_BUILD = "build"
TIMER_PREFIX = "timer_"

# 页面认定的最低分（锚点模板分）
PAGE_THRESHOLD = 0.85

HEADER = (
    "# 界面地图：由 `uv run ilafk calibrate` 生成，也可以手改。\n"
    "# 坐标是归一化 0~1（相对游戏客户区），换分辨率不用重标。\n"
    "# type: anchor / text / image / list / button / back / drag / digit / timer / timers\n"
    "#   anchor 识别基准；text 数据区(可配 expect 正则)；image 状态图；\n"
    "#   list 列表区(rows/cols)；button 点击区(to=目标页)；back 返回区\n"
    "#   timer 单框倒计时；timers 倒计时区域(只读，永不点击)\n"
)


class UiMapError(Exception):
    """地图结构不合法。"""


@dataclass
class Element:
    name: str
    type: str
    box: tuple[float, float, float, float]
    template: str | None = None
    expect: str | None = None
    to: str | None = None
    rows: int | None = None
    cols: int | None = None
    note: str | None = None
    optional: bool = False
    # timer/timers 的倒计时形态提示（"hms" / "dhms"）：只做日志与 HUD 展示，
    # 真正的解析一律交给 parse_seconds，配置写错也不会读出错误秒数
    format: str = "hms"
    # drag 类型：从框中心按住左键拖 (dx, dy) 像素（屏幕像素，dy 负数=向上）
    dx: int = 0
    dy: int = 0
    # anchor 专用：这个锚点自己的认定阈值，None = 用全局 PAGE_THRESHOLD。
    # 有的锚点天生分数就低（星图底部页签选中时 0.62~0.71），拿全局 0.85 卡它
    # 等于永远认不出来；有的锚点反过来要抬到 0.90 才不会和别的页面混。
    threshold: float | None = None

    # ---------------- 坐标 ----------------
    def px(self, width: int, height: int) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = self.box
        return (
            int(x0 * width),
            int(y0 * height),
            int(x1 * width),
            int(y1 * height),
        )

    def center(self, width: int, height: int) -> tuple[int, int]:
        x0, y0, x1, y1 = self.px(width, height)
        return (x0 + x1) // 2, (y0 + y1) // 2

    def expanded(self, width: int, height: int, pad: float = 0.12) -> tuple[int, int, int, int]:
        """搜索区：把框放大一点，容忍轻微偏移。"""
        x0, y0, x1, y1 = self.box
        pad_x = (x1 - x0) * pad
        pad_y = (y1 - y0) * pad
        return (
            int(max(0.0, x0 - pad_x) * width),
            int(max(0.0, y0 - pad_y) * height),
            int(min(1.0, x1 + pad_x) * width),
            int(min(1.0, y1 + pad_y) * height),
        )

    @property
    def clickable(self) -> bool:
        return self.type in ("button", "back")

    def drag_points(self, width: int, height: int) -> tuple[tuple[int, int], tuple[int, int]]:
        """drag 元素：返回 (起点, 终点) 客户区像素坐标。"""
        start = self.center(width, height)
        return start, (start[0] + self.dx, start[1] + self.dy)

    @property
    def needs_template(self) -> bool:
        return self.type in ("anchor", "image")


@dataclass
class PageMap:
    name: str
    elements: list[Element] = field(default_factory=list)
    # 页面分数并列时用它分胜负：数字大的优先（比如「建筑详情」要压过「基地建设」）
    priority: int = 0

    def of_type(self, *kinds: str) -> list[Element]:
        return [element for element in self.elements if element.type in kinds]

    def find(self, name: str) -> Element | None:
        for element in self.elements:
            if element.name == name:
                return element
        return None

    @property
    def anchors(self) -> list[Element]:
        return self.of_type("anchor")

    def read_timers(
        self,
        frame,
        element: Element,
        ocr,
        scale: float = 2.0,
        owner_max_dx: int = TIMER_OWNER_MAX_DX,
        row_tol: int = TIMER_ROW_TOL,
    ) -> list[Timer]:
        """读本页某个 timer/timers 元素的倒计时（只读，读不到就是空列表）。"""
        return read_timers(
            frame, element, ocr, scale=scale, owner_max_dx=owner_max_dx, row_tol=row_tol
        )


@dataclass
class ElementHit:
    page: str
    element: Element
    score: float


@dataclass
class CardRow:
    """列表区里的一行建筑卡片。"""

    name: str
    cx: int
    cy: int
    cur: int | None = None
    total: int | None = None
    # 卡片上的升级倒计时（秒）；读不出/没有就是 None，不是 0
    remaining_s: int | None = None

    @property
    def label(self) -> str:
        if self.cur is None or self.total is None:
            return self.name
        return f"{self.name} {self.cur}/{self.total}"


@dataclass
class Timer:
    """画面上读到的一个倒计时（等待的唯一数据来源）。

    seconds=None 是"读到了文字但没解析出来"，不是"已到期"；0 才是确认到期。
    owner 只用于 HUD/日志与"必升补位"提示，读不到名字照样返回这个计时。
    """

    id: str
    kind: str
    owner: str | None
    raw: str
    seconds: int | None
    box: tuple[float, float, float, float]


def parse_card_level(text: str) -> tuple[int, int] | None:
    """从「3/4」「10/5」「113/4」这种 OCR 文字里抠出 (当前, 满级)。

    等级条那几个竖杠会被 OCR 读成 1（0/5 → 10/5，3/4 → 113/4），
    所以「当前」比「满级」大时，从右往左截一段能塞进满级的数字。
    """
    match = re.search(r"(\d{1,3})\s*[/／]\s*(\d{1,3})", text or "")
    if not match:
        return None
    digits, total = match.group(1), int(match.group(2))
    if total <= 0 or total > 30:
        return None
    if int(digits) <= total:
        return int(digits), total
    # 当前比满级大 → 前面的 1 是等级条竖杠，从右往左截到能塞进满级
    for length in range(len(digits) - 1, 0, -1):
        candidate = int(digits[-length:])
        if candidate <= total:
            return candidate, total
    return None


def clean_card_name(text: str) -> str:
    """OCR 常在名字前后粘上边框（「主力舰生产线l」）：只留汉字和数字。"""
    return re.sub(r"^[^\u4e00-\u9fff\d]+|[^\u4e00-\u9fff\d]+$", "", text or "")


# 卡片上的升级倒计时：`⏱ 00:59:43` / `12:34` / `1:02:03:04`。
# 用冒号分隔至少两段数字来认，前后不许紧贴别的数字（避免把 113/4 这类等级读法当时间）。
_CARD_TIMER_RE = re.compile(r"(?<![\d/／])(\d{1,3}(?:\s*[:：]\s*\d{1,2}){1,3})(?![\d])")


def parse_card_timer(text: str) -> int | None:
    """从卡片上的倒计时文字抠出剩余秒数；不是倒计时就给 `None`。

    卡片正在升级时名字旁边/下面会出现「⏱ 8:15:41」。读得到它，选卡阶段就能跳过
    这栋楼，不用点进去看到按钮写着「加速」再退出来（真机白跑过好几趟）。

    2 段的按 `分:秒`，3 段按 `时:分:秒`，4 段按 `天:时:分:秒`。分/秒超出范围
    一律不认——宁可当"没有倒计时"，也不要把别的数字凑成时间。
    """
    match = _CARD_TIMER_RE.search(text or "")
    if not match:
        return None
    parts = [int(piece) for piece in re.split(r"[:：]", match.group(1))]
    if len(parts) == 2:
        minutes, seconds = parts
        if minutes > 999 or seconds > 59:
            return None
        return minutes * 60 + seconds
    if len(parts) == 3:
        hours, minutes, seconds = parts
        if hours > 999 or minutes > 59 or seconds > 59:
            return None
        return hours * 3600 + minutes * 60 + seconds
    days, hours, minutes, seconds = parts
    if days > 999 or hours > 23 or minutes > 59 or seconds > 59:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _attach_card_timers(
    rows: list[CardRow],
    timers: list[tuple[int, int, int]],
    row_tol: int,
    max_dx: int = 460,
) -> None:
    """把读到的倒计时贴到最近的那张卡片上（同一行、名字右方不太远）。

    贴错比不贴更坏：贴到隔壁卡片会让我们跳过一栋其实能升的楼。所以只认
    「纵向差够小 + 在名字右边 + 最近」的那一张，一卡最多一个时间。
    """
    for cx, cy, seconds in timers:
        best: CardRow | None = None
        best_key: tuple[int, int] | None = None
        for row in rows:
            if row.remaining_s is not None:
                continue
            dy = abs(row.cy - cy)
            if dy > row_tol:
                continue
            dx = cx - row.cx
            if dx < -40 or dx > max_dx:
                continue
            key = (dy, abs(dx))
            if best_key is None or key < best_key:
                best_key, best = key, row
        if best is not None:
            best.remaining_s = seconds


# ---------------- 倒计时 ----------------
_TIMER_TAIL_RE = re.compile(r"\d{1,3}\s*[:：]\s*\d")


def _has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text or "")


def _label_of(text: str) -> str:
    """药丸上的建筑名：切掉粘在后面的时间，去边框、去空格，只剩汉字和尾巴数字。"""
    head = _TIMER_TAIL_RE.split(text or "", maxsplit=1)[0]
    return clean_card_name(head).replace(" ", "")


def _timer_kind(element: Element) -> str:
    """timer_expand → "expand"；timers 区域发现出来的都是建筑药丸 → "build"。"""
    if element.type == "timers":
        return TIMER_KIND_BUILD
    if element.name.startswith(TIMER_PREFIX):
        return element.name[len(TIMER_PREFIX):]
    return element.name


def _timer_id(kind: str, owner: str | None, px: tuple[int, int, int, int]) -> str:
    """稳定 key：有名字用名字，没有名字用横向位置（同一颗药丸跨帧不变）。"""
    if owner:
        return f"{kind}:{owner}"
    if kind == TIMER_KIND_BUILD:
        return f"{kind}@{int((px[0] + px[2]) / 2)}px"
    return kind


def _frame_px_box(
    box: tuple[int, int, int, int], scale: float, x0: int, y0: int
) -> tuple[int, int, int, int]:
    """ROI 放大后的像素框 → 整帧原始像素框。"""
    return (
        int(box[0] / scale) + x0,
        int(box[1] / scale) + y0,
        int(box[2] / scale) + x0,
        int(box[3] / scale) + y0,
    )


def _normalized_box(
    px: tuple[int, int, int, int], width: int, height: int
) -> tuple[float, float, float, float]:
    """像素框 → 整帧归一化框（归一时夹在 0~1，越界越不出屏幕）。"""

    def fix(value: float) -> float:
        return round(min(1.0, max(0.0, value)), 6)

    return (fix(px[0] / width), fix(px[1] / height), fix(px[2] / width), fix(px[3] / height))


def _same_pill(
    owner_px: tuple[int, int, int, int], time_px: tuple[int, int, int, int], row_tol: int
) -> bool:
    """名字和这个时间是不是同一颗药丸：纵向相接或重叠。

    OCR 把药丸拆成「名字一行 + 时间一行」两框，实测两框纵向相接
    （名字底边 1522 / 时间顶边 1521）。所以不能只比中心 y，
    否则同一颗药丸的名字永远差 20 多像素，owner 永远读不到。
    """
    return owner_px[3] >= time_px[1] - row_tol and owner_px[1] <= time_px[3] + row_tol


def _find_owner(
    items: list,
    boxes: list[tuple[int, int, int, int]],
    time_px: tuple[int, int, int, int],
    max_dx: int,
    row_tol: int,
) -> str | None:
    """在时间左边同一颗药丸里找最近的建筑名；找不到就返回 None（宁可少名字）。

    横向按「左边缘」比，不按中心：药丸上名字和时间左对齐，名字更宽，
    中心反而在时间右边（实测名字中心 1675、时间中心 1651），
    用中心差会把同一颗药丸的名字判成"在右边"而漏掉。
    """
    best: tuple[float, str] | None = None
    for item, px in zip(items, boxes, strict=True):
        if parse_seconds(item.text) is not None:
            continue
        label = _label_of(item.text)
        if len(label) < 2 or not _has_chinese(label):
            continue
        dx = time_px[0] - px[0]
        if dx < 0 or dx >= max_dx:
            continue
        if not _same_pill(px, time_px, row_tol):
            continue
        if best is None or dx < best[0]:
            best = (dx, label)
    return best[1] if best else None


def read_timers(
    frame,
    element: Element,
    ocr,
    scale: float = 2.0,
    owner_max_dx: int = TIMER_OWNER_MAX_DX,
    row_tol: int = TIMER_ROW_TOL,
) -> list[Timer]:
    """读 timer/timers 元素里的倒计时；读不到返回 []，绝不抛异常、绝不猜。

    timer  固定框（扩建）：位置恒定，只有一个计时，取第一个解析得出的文字。
    timers 区域发现（建筑药丸）：药丸跟着图标横向移动，固定框必然错位，
           所以整块区域 OCR 一遍，再把时间左边那颗药丸上的中文认成建筑名。
    只读：不产生点击，也不写 to。
    """
    if element.type not in ("timer", "timers"):
        return []
    image = getattr(frame, "image", None)
    if image is None or getattr(image, "size", 0) == 0:
        return []
    height, width = image.shape[:2]
    x0, y0, x1, y1 = element.px(width, height)
    roi = image[y0:y1, x0:x1]
    if roi.size == 0:
        return []
    import cv2

    # 药丸上的字只有十几像素高，原尺寸 OCR 基本是噪声，放大 2x 才读得准
    big = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    try:
        items = list(ocr.read(big, min_score=TIMER_MIN_SCORE))
    except Exception as exc:  # OCR 是外部依赖，坏了只是这一轮读不到
        log.warning("读计时器失败（%s）：%s", element.name, exc)
        return []

    boxes = [_frame_px_box(item.box, scale, x0, y0) for item in items]
    kind = _timer_kind(element)
    timers: list[Timer] = []
    for item, px in zip(items, boxes, strict=True):
        seconds = parse_seconds(item.text)
        if seconds is None:
            continue
        owner: str | None = None
        if element.type == "timers":
            owner = _find_owner(items, boxes, px, owner_max_dx, row_tol)
            if owner is None and _has_chinese(item.text):
                # OCR 偶发把「名字 + 时间」并成一行，名字就在自己身上
                owner = _label_of(item.text) or None
        timers.append(
            Timer(
                id=_timer_id(kind, owner, px),
                kind=kind,
                owner=owner,
                raw=item.text,
                seconds=seconds,
                box=_normalized_box(px, width, height),
            )
        )
        if element.type == "timer":
            break  # 固定框只可能存在一个计时
    timers.sort(key=lambda timer: timer.box[0])
    return timers


class UiMap:
    """ui.toml 的读写 + 页面识别。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or UI_MAP_FILE
        self.pages: dict[str, PageMap] = {}
        self.cache = TemplateCache(TEMPLATES)
        self.threshold = PAGE_THRESHOLD
        self._mtime = 0.0

    # ---------------- 读写 ----------------
    def load(self, force: bool = False) -> None:
        if not self.path.exists():
            self.pages = {}
            return
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if not force and mtime == self._mtime:
            return
        with self.path.open("rb") as fh:
            data = tomllib.load(fh)
        pages: dict[str, PageMap] = {}
        for page_name, page_data in (data.get("pages") or {}).items():
            page = PageMap(name=str(page_name), priority=int(page_data.get("priority", 0) or 0))
            for raw in page_data.get("elements") or []:
                try:
                    page.elements.append(self._element_from_dict(raw))
                except (KeyError, TypeError, ValueError) as exc:
                    raise UiMapError(f"页面「{page_name}」有元素不合法: {exc}") from exc
            pages[str(page_name)] = page
        self.pages = pages
        self._mtime = mtime

    def save(self) -> None:
        data: dict = {"version": 1, "pages": {}}
        for page in self.pages.values():
            entries = []
            for element in page.elements:
                entry: dict = {
                    "name": element.name,
                    "type": element.type,
                    "box": [round(v, 6) for v in element.box],
                }
                if element.template:
                    entry["template"] = element.template
                if element.expect:
                    entry["expect"] = element.expect
                if element.to:
                    entry["to"] = element.to
                if element.rows:
                    entry["rows"] = int(element.rows)
                if element.cols:
                    entry["cols"] = int(element.cols)
                if element.note:
                    entry["note"] = element.note
                if element.optional:
                    entry["optional"] = True
                if element.format and element.format != "hms":
                    entry["format"] = element.format
                if element.dx or element.dy:
                    entry["dx"] = int(element.dx)
                    entry["dy"] = int(element.dy)
                if element.threshold is not None:
                    entry["threshold"] = float(element.threshold)
                entries.append(entry)
            page_data: dict = {"elements": entries}
            if page.priority:
                page_data["priority"] = int(page.priority)
            data["pages"][page.name] = page_data
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("wb") as fh:
            tomli_w.dump(data, fh)
        # tomli_w 不写注释，手动补一段头注释，方便手改
        body = self.path.read_text(encoding="utf-8")
        self.path.write_text(HEADER + "\n" + body, encoding="utf-8")
        self._mtime = self.path.stat().st_mtime

    def _element_from_dict(self, raw: dict) -> Element:
        name = str(raw["name"])
        kind = str(raw["type"])
        if kind not in ELEMENT_TYPES:
            raise ValueError(f"未知类型 {kind}（可选 {', '.join(ELEMENT_TYPES)}）")
        box = tuple(float(v) for v in raw["box"])
        if len(box) != 4:
            raise ValueError(f"box 需要 4 个数字: {raw['box']}")
        x0, y0, x1, y1 = box
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError(f"box 超出 0~1 或顺序不对: {raw['box']}")
        return Element(
            name=name,
            type=kind,
            box=(x0, y0, x1, y1),  # type: ignore[arg-type]
            template=raw.get("template"),
            expect=raw.get("expect"),
            to=raw.get("to"),
            rows=int(raw["rows"]) if raw.get("rows") else None,
            cols=int(raw["cols"]) if raw.get("cols") else None,
            note=raw.get("note"),
            optional=bool(raw.get("optional", False)),
            format=str(raw.get("format") or "hms"),
            dx=int(raw.get("dx", 0) or 0),
            dy=int(raw.get("dy", 0) or 0),
            threshold=float(raw["threshold"]) if raw.get("threshold") is not None else None,
        )

    # ---------------- 编辑辅助 ----------------
    def page(self, name: str, create: bool = False) -> PageMap | None:
        if name not in self.pages and create:
            self.pages[name] = PageMap(name=name)
        return self.pages.get(name)

    def rename_page(self, old: str, new: str) -> None:
        if old not in self.pages or old == new or not new.strip():
            return
        page = self.pages.pop(old)
        page.name = new
        self.pages[new] = page

    def delete_page(self, name: str) -> None:
        self.pages.pop(name, None)

    def unique_element_name(self, page_name: str, base: str, ignore: str | None = None) -> str:
        page = self.page(page_name)
        if page is None:
            return base
        names = {element.name for element in page.elements if element.name != ignore}
        if base not in names:
            return base
        index = 2
        while f"{base}_{index}" in names:
            index += 1
        return f"{base}_{index}"

    # ---------------- 识别 ----------------
    def _page_scores(self, image) -> list[tuple[PageMap, float, float]]:
        """每个页面 `(页面, 锚点最高分, 那个锚点自己的阈值)`，按分数降序。

        阈值跟着"评分最高的那个锚点"走：一个页面只要有锚点达到了它自己的
        阈值就算认出来。细调过的锚点（比如星图 0.70）不会被全局 0.85 卡死。
        """
        results: list[tuple[PageMap, float, float]] = []
        for page in self.pages.values():
            best = 0.0
            need = self.threshold
            for anchor in page.anchors:
                score = self.match_element(image, anchor)
                if score > best:
                    best = score
                    need = anchor.threshold if anchor.threshold is not None else self.threshold
            results.append((page, best, need))
        # 分数相同时按 priority 决胜负，避免「基地建设」和「建筑详情」同为 1.000 时选错
        results.sort(key=lambda item: (item[1], item[0].priority), reverse=True)
        return results

    def match_pages(self, image) -> list[tuple[PageMap, float]]:
        """每个页面的分数 = 锚点最高分；按分数降序。"""
        return [(page, score) for page, score, _need in self._page_scores(image)]

    def detect(self, image) -> tuple[PageMap | None, float]:
        """命中阈值以上的页面里，先比 priority，再比分数。

        为什么不是"分数最高优先"：建筑详情页上「基地建设」的标题依然可见，
        两个页面的分数都接近 1.000（0.9997 vs 0.9994），分数差纯属噪声。
        用 priority 表达"更具体的页面优先"才稳定。
        """
        qualified = [(page, score) for page, score, need in self._page_scores(image) if score >= need]
        if not qualified:
            return None, 0.0
        qualified.sort(key=lambda item: (item[0].priority, item[1]), reverse=True)
        return qualified[0]

    def match_element(self, image, element: Element) -> float:
        """锚点/状态图的模板匹配分；没有模板就是 0。"""
        if not element.template:
            return 0.0
        template = self.cache.get(element.template, 0.5)
        if template is None:
            return 0.0
        height, width = image.shape[:2]
        box = element.expanded(width, height, pad=0.15)
        match = find_best(image, template.image, 0.3, region=box)
        return match.score if match else 0.0

    # ---------------- 页面内的元素 ----------------
    def read_text(self, frame, element: Element, ocr, min_score: float = 0.45):
        """OCR 读一个 text 元素，返回 (文字列表, 是否匹配 expect)。"""
        height, width = frame.image.shape[:2]
        x0, y0, x1, y1 = element.px(width, height)
        roi = frame.image[y0:y1, x0:x1]
        if roi.size == 0:
            return [], False
        import cv2

        big = cv2.resize(roi, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        items = ocr.read(big, min_score=min_score)
        texts = [item.text for item in items]
        if not element.expect:
            return texts, bool(texts)
        pattern = re.compile(element.expect)
        joined = "".join(texts)
        ok = bool(pattern.search(joined)) or any(pattern.search(text) for text in texts)
        return texts, ok

    def buttons(self, page_name: str) -> list[Element]:
        page = self.page(page_name)
        return page.of_type("button", "back") if page else []

    def read_timers(
        self,
        frame,
        element: Element,
        ocr,
        scale: float = 2.0,
        owner_max_dx: int = TIMER_OWNER_MAX_DX,
        row_tol: int = TIMER_ROW_TOL,
    ) -> list[Timer]:
        """和 read_text / read_cards 一样从 UiMap 进；读计时不需要页面状态。"""
        return read_timers(
            frame, element, ocr, scale=scale, owner_max_dx=owner_max_dx, row_tol=row_tol
        )

    def read_cards(self, frame, element: Element, ocr, scale: float = 1.6, row_tol: int = 24) -> list[CardRow]:
        """读 list 元素里的建筑卡片：名字 + 当前/满级 + 点击坐标。

        视觉顺序 = 先按行（y 分带）再按列（x），和 OCR 返回顺序无关。
        row_tol 是「等级数字和名字算同一张卡片」的最大纵向像素差：
        建设页底部卡片 24px 够用，扩建面板里名字在上、等级在下要放宽容差。
        """
        import cv2

        height, width = frame.image.shape[:2]
        x0, y0, x1, y1 = element.px(width, height)
        roi = frame.image[y0:y1, x0:x1]
        if roi.size == 0:
            return []
        big = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        items = ocr.read(big, min_score=0.5)

        names: list[tuple[str, int, int]] = []
        levels: list[tuple[int, int, int, int]] = []
        timers: list[tuple[int, int, int]] = []
        for item in items:
            text = item.text.strip()
            cx = int(item.cx / scale) + x0
            cy = int(item.cy / scale) + y0
            remaining = parse_card_timer(text)
            if remaining is not None:
                timers.append((cx, cy, remaining))
                continue
            level = parse_card_level(text)
            if level is not None:
                levels.append((cx, cy, level[0], level[1]))
                continue
            text = clean_card_name(text)
            if not 2 <= len(text) <= 12:
                continue
            if text in ("中央区", "港区", "工业区"):
                continue
            if not all("\u4e00" <= ch <= "\u9fff" or ch.isdigit() for ch in text):
                continue
            names.append((text, cx, cy))

        rows: list[CardRow] = []
        for text, cx, cy in names:
            best: tuple[int, int, int] | None = None
            for level_x, level_y, cur, total in levels:
                if abs(level_y - cy) > row_tol or level_x < cx:
                    continue
                distance = level_x - cx
                if distance > 420:
                    continue
                if best is None or distance < best[0]:
                    best = (distance, cur, total)
            rows.append(
                CardRow(
                    name=text,
                    cx=cx,
                    cy=cy,
                    cur=best[1] if best else None,
                    total=best[2] if best else None,
                )
            )
        rows.sort(key=lambda row: (round(row.cy / 40), row.cx))
        _attach_card_timers(rows, timers, row_tol * 3)
        return rows
