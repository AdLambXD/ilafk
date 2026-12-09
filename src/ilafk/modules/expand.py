"""基地扩建（几本）流程。

真机实测（2560x1600，2026-12-09，截图见 reports/ 与校准时的现场图）：

    常态        左下角徽章是一张数字（几本），底部是建筑卡片
      ↓ 从徽章中心按住左键向上拖 600px
    拉起态      徽章变成「扩建」按钮，底部列表换成下一级可建建筑
      ↓ 点一下徽章
    扩建面板    「基地扩建」弹窗：
                  扩建后繁荣度提升 / 该等级收益
                  扩建条件  → 通用港口3 0/4、主力舰生产线 0/5
                  资源 12万/28.89万、预计耗时 05:30:00
                  [扩建] 按钮
      ↓ 条件满足且资源够，点「扩建」
    开始建造    扣资源 + 真正开始 5 小时 30 分的扩建

**「扩建条件未全部满足」** 这条横条是权威信号：它出现就说明必升建筑没到位，
此时「扩建」按钮是灰的，点了也没用。必升清单只在这里给，不写死在代码里。

铁律（无人值守时错一次就是白费几小时）：

  1. 只点「自己打开的面板」：armed 标记由本模块亲手打开才置位。
  2. 条件没读清 / 资源不够，绝不点「扩建」——点灰按钮没意义，还容易误判。
  3. 任何一步画面不符预期 → 拖回原位 / 关面板 + 退避 + 上报，不猜、不连点。
  4. 一个 tick 只做一个动作，中间等动画。
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from enum import StrEnum

from ..core.digits import DigitReader
from ..core.uimap import CardRow, PageMap

log = logging.getLogger(__name__)

PAGE = "基地建设"

# 「基地扩建」弹窗标题的模板分（实测：面板开 1.000，没开 ≤ 0.60）
MODAL_THRESHOLD = 0.90
# 左侧「扩建效果」面板标题的模板分（实测：预览态 1.000，其它画面 ≤ 0.58）
PREVIEW_THRESHOLD = 0.90
# 扩建条件里「当前等级」不满足时是红字：这一小块红色像素就是最可靠的"没满足"信号
# （实测：不满足 0.37%、满足 0，非面板画面 0）
CONDITION_RED_MIN = 0.0008
# 资源行「现有」不够时变红（实测：不够 4.1%、够 0）
COST_RED_MIN = 0.01

_COUNTDOWN_RE = re.compile(r"(\d{1,3}):(\d{2}):(\d{2})")
# 「需要/现有」：两边各自可能带 万/亿，也可能不带（不足 1 万时游戏显示原始数字）。
_COST_RE = re.compile(r"([\d.]+)\s*(万|亿)?\s*[/／]\s*([\d.]+)\s*(万|亿)?")


def parse_countdown(text: str) -> int | None:
    """「05:30:00」→ 19800 秒。认不出或数不合理返回 None。"""
    normalized = (text or "").replace("：", ":")
    match = _COUNTDOWN_RE.search(normalized)
    if not match:
        return None
    hours, minutes, seconds = (int(group) for group in match.groups())
    if minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds


def format_seconds(seconds: int | None) -> str:
    if seconds is None:
        return "未知"
    hours, rest = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _cost_value(number: str, unit: str | None) -> float:
    value = float(number)
    if unit == "亿":
        return value * 1e8
    if unit == "万":
        return value * 1e4
    return value


def parse_cost(text: str) -> tuple[float, float] | None:
    """扩建面板的资源行：**「需要 / 现有」** → (120000, 37390)。

    注意顺序和「资源不足」弹窗相反（弹窗是「现有/需要」）。真机实测：
      需要 12万、现有 20.1万 → 「12万/20.1万」，两段都是白色（够）
      需要 12万、现有 3.739万 → 「12万/3.739万」，后面那段变红（不够）
    两边各自按单位换算（万 ×1e4、亿 ×1e8、无单位按原值），返回原始单位。
    """
    match = _COST_RE.search(text or "")
    if not match:
        return None
    try:
        need = _cost_value(match.group(1), match.group(2))
        have = _cost_value(match.group(3), match.group(4))
    except ValueError:  # pragma: no cover - 正则已保证是数字
        return None
    return need, have


class ExpandState(StrEnum):
    """扩建界面处在哪一步。"""

    MODAL_UNMET = "扩建条件未满足"
    MODAL_READY = "可扩建"
    MODAL_READING = "扩建面板(条件读不出)"
    MODAL_BUILDING = "扩建进行中"   # 已经点过扩建：面板变成倒计时 + 「加速」
    READY = "徽章已拉起"
    NORMAL = "常态"
    UNKNOWN = "未知"


class ExpandAction(StrEnum):
    """这一轮该做什么（和实际点击分开，方便离线单测）。"""

    WAIT = "等"
    DRAG_UP = "拉起徽章"
    OPEN_MODAL = "打开扩建面板"
    CLOSE_MODAL = "关掉扩建面板"
    SUBMIT = "点扩建"
    CANCEL = "拖回原状"
    BACKOFF = "刚失败，先不碰"


@dataclass
class Condition:
    """扩建条件里的一栋必升建筑。"""

    name: str
    cur: int | None = None
    need: int | None = None

    @property
    def satisfied(self) -> bool:
        if self.cur is None or self.need is None:
            return False
        return self.cur >= self.need

    @property
    def label(self) -> str:
        if self.cur is None or self.need is None:
            return self.name
        return f"{self.name} {self.cur}/{self.need}"


@dataclass
class ExpandSnapshot:
    state: ExpandState = ExpandState.UNKNOWN
    level: int | None = None
    conditions: list[Condition] = field(default_factory=list)
    warn: bool = False              # 看到「扩建条件未全部满足」横条（一闪而过，不可靠）
    conditions_red: float = 0.0     # 条件里红字（当前等级不满足）的像素占比
    duration_s: int | None = None   # 扩建预计耗时
    cost_have: float | None = None
    cost_need: float | None = None
    cost_red: float = 0.0           # 资源行「现有」那段的红字占比（不够时变红）
    submit_label: str = ""          # 面板底部按钮：「扩建」= 可点，「加速」= 正在建
    modal_score: float = 0.0

    @property
    def unmet_signal(self) -> bool:
        """有没有"条件没满足"的硬证据：横条、红字、或某条明确不满足。"""
        if self.warn or self.conditions_red >= CONDITION_RED_MIN:
            return True
        return any(not item.satisfied for item in self.conditions)

    @property
    def missing(self) -> list[str]:
        # 数字能指出具体缺哪栋就只补那栋（等级文字已由 parse_card_level 纠偏，
        # 0/5 不会再被读成 10/5）；若红字/横条说"没满足"、数字却读成全部满足，
        # 那说明数字本身不可信，这时宁可把清单里的都当没满足。
        unmet = [item.name for item in self.conditions if not item.satisfied]
        if self.warn or self.conditions_red >= CONDITION_RED_MIN:
            return unmet or [item.name for item in self.conditions]
        return unmet

    @property
    def conditions_ok(self) -> bool:
        if self.unmet_signal or not self.conditions:
            return False
        return all(item.satisfied for item in self.conditions)

    @property
    def cost_ok(self) -> bool | None:
        """None = 没读到资源，不代表够。

        「现有」那一段变红 = 不够（实测 4.1% 红 vs 够 0%），红字优先于数字：
        数字 OCR 一旦读反/读错，红字还能兜底，避免点出「资源不足」弹窗。
        """
        if self.cost_red >= COST_RED_MIN:
            return False
        if self.cost_have is None or self.cost_need is None:
            return None
        return self.cost_have >= self.cost_need

    @property
    def label(self) -> str:
        level = f"{self.level} 本" if self.level is not None else "本数未知"
        if self.state is ExpandState.MODAL_BUILDING:
            return f"扩建进行中（剩余 {format_seconds(self.duration_s)}）"
        if self.state in (ExpandState.MODAL_UNMET, ExpandState.MODAL_READY, ExpandState.MODAL_READING):
            conds = "、".join(item.label for item in self.conditions) or "条件未读到"
            return f"扩建面板（{level}）：{conds}"
        return f"{self.state.value}（{level}）"


@dataclass
class ExpandResult:
    action: ExpandAction
    snapshot: ExpandSnapshot
    ok: bool = False
    message: str = ""
    hold_s: float | None = None

    @property
    def active(self) -> bool:
        """True = 这一轮扩建这边动了手（外部不该再去做别的事）。"""
        return self.action not in (ExpandAction.WAIT, ExpandAction.BACKOFF)


def decide(
    snapshot: ExpandSnapshot,
    *,
    armed: bool,
    allow: bool = True,
    max_level: int = 8,
) -> ExpandAction:
    """纯决策：看到什么状态 + 面板是不是自己打开的 → 下一步干什么。

    max_level = 0 表示不设上限（8 本以后继续扩）。
    """
    state = snapshot.state

    if state is ExpandState.MODAL_BUILDING:
        # 扩建已经在进行（面板变成倒计时 + 「加速」）：关掉面板就行，绝不点加速
        return ExpandAction.CLOSE_MODAL

    if state is ExpandState.MODAL_UNMET:
        # 必升没到位（或资源不够）：关面板，让上层去补建筑
        return ExpandAction.CLOSE_MODAL

    if state is ExpandState.MODAL_READY:
        # 条件齐了：只点自己打开的面板；别人开的就原样关掉
        if not armed:
            return ExpandAction.CLOSE_MODAL
        # 资源必须确认够才点：读不出/不够都先关面板去攒资源。
        # 点了不够的扩建会弹「资源不足」，那个弹窗会卡住整局（真机踩过）。
        return ExpandAction.SUBMIT if snapshot.cost_ok is True else ExpandAction.CLOSE_MODAL

    if state is ExpandState.MODAL_READING:
        # 条件没读清：绝不点扩建，关掉重来
        return ExpandAction.CLOSE_MODAL

    if state is ExpandState.READY:
        return ExpandAction.OPEN_MODAL if allow else ExpandAction.CANCEL

    if state is ExpandState.NORMAL:
        if not allow:
            return ExpandAction.WAIT
        level = snapshot.level
        if max_level > 0 and level is not None and level >= max_level:
            return ExpandAction.WAIT
        return ExpandAction.DRAG_UP

    return ExpandAction.WAIT


class Expander:
    """扩建的画面读取 + 动作执行。

    run() 每次只做一个动作，返回结果；调用方按 ExpandResult.active 决定
    这一轮还要不要去做别的事。
    """

    def __init__(
        self,
        ctx,
        *,
        dry_run: bool = True,
        allow: bool = True,
        max_level: int = 8,
        settle_s: float = 2.5,
        submit_wait_s: float = 2.5,
        retry_s: float = 900.0,
    ) -> None:
        self.ctx = ctx
        self.dry_run = dry_run
        self.allow = allow
        self.max_level = max_level
        self.settle_s = settle_s
        self.submit_wait_s = submit_wait_s
        self.retry_s = retry_s
        self.digits = DigitReader()
        self.armed = False
        self.level: int | None = None
        # 扩建面板给出的必升清单（升级模块会优先补这些）
        self.missing: list[str] = []
        self.last_snapshot = ExpandSnapshot()
        self._blocked_until = 0.0
        self._last_label = ""
        self._logged = ""
        self._warned_digit_at = 0.0
        # 扩建进行中的截止时间（墙上时间）：建完前不再去拉徽章
        self._expand_until = 0.0

        store = getattr(ctx, "state", None)
        try:
            saved = store.get("base_level") if store is not None else None
            if isinstance(saved, int) and saved > 0:
                self.level = saved
            saved_missing = store.get("must_build") if store is not None else None
            if isinstance(saved_missing, list):
                self.missing = [str(name) for name in saved_missing if name]
            started = store.get("expand_submitted_at") if store is not None else None
            duration = store.get("expand_duration_s") if store is not None else None
            if started is not None and duration is not None:
                self._expand_until = float(started) + float(duration)
        except Exception:  # pragma: no cover - 状态文件坏掉不影响识别
            pass

    # ---------------- 读画面 ----------------
    @property
    def uimap(self):
        return getattr(self.ctx, "uimap", None)

    def badge_raised(self) -> bool:
        """徽章是否还立着（拉起态/面板态）。立着时底部建筑列表不是常态布局。"""
        return self.last_snapshot.state in (
            ExpandState.READY,
            ExpandState.MODAL_UNMET,
            ExpandState.MODAL_READY,
            ExpandState.MODAL_READING,
            ExpandState.MODAL_BUILDING,
        )

    def _page(self) -> PageMap | None:
        uimap = self.uimap
        return uimap.page(PAGE) if uimap is not None else None

    def read_level(self, frame, *, remember: bool = True) -> int | None:
        """徽章上的「几本」= 模板匹配（美术字，OCR 认不出）。

        remember=False 用于「拉起/预览/面板」态：那时候徽章显示的是**下一级**数字，
        记进 self.level 会让 8 本门槛判断整体偏移一级。
        """
        page = self._page()
        element = page.find("base_level") if page else None
        if element is None or frame is None:
            return None
        box = element.px(frame.width, frame.height)
        number, score = self.digits.read(frame.image, box)
        if number is not None and remember:
            self.level = number
            log.debug("基地等级 %s（模板分 %.3f）", number, score)
        return number

    def _read_conditions(self, page: PageMap, frame) -> list[Condition]:
        element = page.find("expand_conditions")
        if element is None or self.uimap is None:
            return []
        rows: list[CardRow] = self.uimap.read_cards(
            frame, element, self.ctx.ocr, scale=2.0, row_tol=45
        )
        return [Condition(row.name, row.cur, row.total) for row in rows]

    def _text_ok(self, page: PageMap, frame, name: str) -> tuple[bool, str]:
        element = page.find(name)
        if element is None or self.uimap is None:
            return False, ""
        texts, ok = self.uimap.read_text(frame, element, self.ctx.ocr, min_score=0.35)
        return ok, "".join(texts)

    def _on_build_page(self, frame) -> bool:
        """画面还是「基地建设」页（标题模板命中）。

        扩建点完后基地到 4 本、但数字模板还没抓时，inspect() 会因为读不出
        等级而报 UNKNOWN；用标题判断"扩建确实成功了"，别把它当成资源不足。
        """
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page(PAGE) if uimap is not None else None
        title = page.find("anchor_title") if page else None
        if title is None or frame is None:
            return False
        return uimap.match_element(frame.image, title) >= 0.85

    def _red_ratio(self, page: PageMap, frame, name: str) -> float:
        """区域内红色像素占比。扩建条件里"当前等级不够"那几个数字是红的。"""
        import cv2
        import numpy as np

        element = page.find(name)
        if element is None or frame is None:
            return 0.0
        x0, y0, x1, y1 = element.px(frame.width, frame.height)
        roi = frame.image[y0:y1, x0:x1]
        if roi.size == 0:
            return 0.0
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array((0, 140, 110), np.uint8), np.array((8, 255, 255), np.uint8))
        mask |= cv2.inRange(
            hsv, np.array((172, 140, 110), np.uint8), np.array((180, 255, 255), np.uint8)
        )
        return float(np.count_nonzero(mask)) / float(mask.size)

    def inspect(self, frame) -> ExpandSnapshot:
        """看画面：扩建面板打开 / 徽章已拉起 / 常态。"""
        page = self._page()
        if page is None or frame is None or self.uimap is None:
            return ExpandSnapshot()

        snapshot = ExpandSnapshot()

        # 1) 「基地扩建」面板：模板 20ms 就能判，打开时优先认它
        #    （面板一开整个背景会被压暗，不能靠标题再确认页面）
        modal_el = page.find("expand_modal")
        score = self.uimap.match_element(frame.image, modal_el) if modal_el else 0.0
        snapshot.modal_score = score
        modal_open = score >= MODAL_THRESHOLD

        # 2) 面板没开时先确认真的在「基地建设」页：标题模板 20ms
        if not modal_open:
            title = page.find("anchor_title")
            if title is None or self.uimap.match_element(frame.image, title) < 0.85:
                return snapshot  # 不确定在建设页：只等不动，绝不拖徽章

        if modal_open:
            snapshot.level = self.read_level(frame, remember=False)
            snapshot.conditions = self._read_conditions(page, frame)
            snapshot.conditions_red = self._red_ratio(page, frame, "expand_conditions")
            warned, _text = self._text_ok(page, frame, "expand_cond_warn")
            snapshot.warn = warned
            _ok, duration = self._text_ok(page, frame, "expand_duration")
            snapshot.duration_s = parse_countdown(duration)
            _ok, cost = self._text_ok(page, frame, "expand_cost")
            parsed = parse_cost(cost)
            if parsed is not None:
                # 面板的顺序是「需要 / 现有」
                snapshot.cost_need, snapshot.cost_have = parsed
            snapshot.cost_red = self._red_ratio(page, frame, "expand_cost")
            # 面板底部按钮：扩建中会变成「加速」，用它区分"还没点"和"已经在建"
            _ok, submit_label = self._text_ok(page, frame, "expand_submit")
            snapshot.submit_label = submit_label.strip()
            if "加速" in snapshot.submit_label:
                snapshot.state = ExpandState.MODAL_BUILDING
            elif snapshot.unmet_signal:
                snapshot.state = ExpandState.MODAL_UNMET
            elif snapshot.conditions_ok:
                snapshot.state = ExpandState.MODAL_READY
            else:
                snapshot.state = ExpandState.MODAL_READING
            return snapshot

        # 3) 左侧「扩建效果」面板 = 徽章已经拉到位的预览态
        preview_el = page.find("expand_preview")
        preview_score = self.uimap.match_element(frame.image, preview_el) if preview_el else 0.0
        if preview_score >= PREVIEW_THRESHOLD:
            snapshot.level = self.read_level(frame, remember=False)
            snapshot.state = ExpandState.READY
            return snapshot

        # 4) 徽章文字「扩建」= 已经拉起来了
        if self._badge_says_expand(page, frame):
            snapshot.level = self.read_level(frame, remember=False)
            snapshot.state = ExpandState.READY
            return snapshot

        # 5) 徽章数字 = 常态
        level = self.read_level(frame)
        snapshot.level = level
        if level is not None:
            snapshot.state = ExpandState.NORMAL
            return snapshot

        # 其它都对不上：多半是徽章数字缺模板（升到 7 本还没抓 digit_7 之类）。
        # 按「常态 + 上次读到的等级」处理，拉起徽章后还有 OCR 兜一层。
        self._warn_missing_digit()
        snapshot.level = self.level
        snapshot.state = ExpandState.NORMAL
        return snapshot

    def _badge_says_expand(self, page: PageMap, frame) -> bool:
        ok, _text = self._text_ok(page, frame, "expand_badge")
        return ok

    def _warn_missing_digit(self) -> None:
        now = time.monotonic()
        if now - self._warned_digit_at < 600.0:
            return
        self._warned_digit_at = now
        log.warning(
            "基地等级读不出（缺数字模板？）：校准中心 → 基地建设 → base_level → 抓当前数字。"
            "当前按「上次读到 %s 本」处理",
            self.level,
        )

    # ---------------- 动作 ----------------
    def run(self, window, frame, snapshot: ExpandSnapshot | None = None) -> ExpandResult:
        """看画面 → 决定 → 最多做一个动作。"""
        if time.monotonic() < self._blocked_until:
            left = self._blocked_until - time.monotonic()
            return ExpandResult(
                ExpandAction.BACKOFF,
                self.last_snapshot,
                message=f"扩建刚失败，{left:.0f} 秒后再试",
            )

        snapshot = snapshot or self.inspect(frame)
        self.last_snapshot = snapshot
        left = self._expand_until - time.time()
        if left > 0 and snapshot.state is not ExpandState.MODAL_BUILDING:
            # 扩建正在建（5.5 小时那种）：别再去拉徽章/开面板，等它建完
            return ExpandResult(
                ExpandAction.WAIT,
                snapshot,
                message=f"扩建进行中，剩 {format_seconds(int(left))}，等它建完",
            )
        action = decide(snapshot, armed=self.armed, allow=self.allow, max_level=self.max_level)
        result = self._execute(action, snapshot, window, frame)
        self.last_snapshot = result.snapshot
        # 用独立的 _logged 去重：_block() 会顺手改 _last_label，拿它比较会把日志吞掉
        if result.message and result.message != self._logged:
            log.info("[扩建] %s", result.message)
            self._logged = result.message
        return result

    def _execute(self, action: ExpandAction, snapshot: ExpandSnapshot, window, frame) -> ExpandResult:
        if action is ExpandAction.WAIT:
            return ExpandResult(action, snapshot, message=snapshot.label)

        if action is ExpandAction.BACKOFF:  # pragma: no cover - run() 里已经拦下
            return ExpandResult(action, snapshot)

        if action is ExpandAction.DRAG_UP:
            if self.dry_run:
                return ExpandResult(
                    action, snapshot, message=f"dry-run：会拉起徽章（{snapshot.label}）", hold_s=60.0
                )
            if not self._drag_up("expand_drag"):
                return self._fail(action, snapshot, "没找到 expand_drag（徽章）元素")
            after = self._grab(window)
            state = self.inspect(after) if after is not None else ExpandSnapshot()
            if state.state not in (ExpandState.READY, ExpandState.MODAL_UNMET,
                                   ExpandState.MODAL_READY, ExpandState.MODAL_READING):
                self._collapse(window)
                return self._blocked(action, state, "拖起徽章后没出现「扩建」，已复位")
            return ExpandResult(action, state, ok=True, message=f"徽章已拉起（{state.label}）", hold_s=1.0)

        if action is ExpandAction.OPEN_MODAL:
            if self.dry_run:
                return ExpandResult(action, snapshot, message="dry-run：会点徽章打开扩建面板", hold_s=60.0)
            if not self._click_badge(window):
                return self._fail(action, snapshot, "没找到徽章点击点")
            after = self._grab(window)
            state = self.inspect(after) if after is not None else ExpandSnapshot()
            if state.state in (ExpandState.MODAL_UNMET, ExpandState.MODAL_READY,
                               ExpandState.MODAL_READING):
                self.armed = True
                return ExpandResult(
                    action, state, ok=True, message=f"扩建面板已打开（{state.label}）", hold_s=1.0
                )
            self._collapse(window)
            return self._blocked(action, state, f"点徽章后没出现扩建面板（{state.label}），已复位")

        if action is ExpandAction.CLOSE_MODAL:
            if snapshot.state is ExpandState.MODAL_BUILDING:
                # 扩建已经在建：记录剩余时间，关面板、收徽章，建完前不再碰
                remaining = snapshot.duration_s
                if self.dry_run:
                    return ExpandResult(
                        action, snapshot, message=f"dry-run：扩建进行中（{snapshot.label}）", hold_s=60.0
                    )
                if not self._close_modal(window):
                    return ExpandResult(
                        action, snapshot, message="扩建面板关不掉，重试中", hold_s=5.0
                    )
                self.armed = False
                self.missing = []
                self._remember_missing()
                self._remember(self.level, remaining)
                self._collapse(window)
                after = self._grab(window)
                still = self.inspect(after) if after is not None else ExpandSnapshot()
                self._block(
                    action,
                    f"扩建进行中（剩余 {format_seconds(remaining)}），等它建完",
                    seconds=max(60.0, float(remaining or 1800)),
                )
                return ExpandResult(action, still, ok=True, message=self._last_label, hold_s=30.0)
            missing = snapshot.missing
            if missing:
                self.missing = missing
                self._remember_missing()
            if self.dry_run:
                return ExpandResult(
                    action, snapshot, message=f"dry-run：会关掉扩建面板（{snapshot.label}）", hold_s=60.0
                )
            if not self._close_modal(window):
                # 面板关不掉时徽章还立着，底部也不是常态布局：几秒后重试，
                # 千万别拿长退避把面板晾在屏幕上（那样整轮都干不了活）
                return ExpandResult(
                    action, snapshot, message="扩建面板关不掉，重试中", hold_s=5.0
                )
            self.armed = False
            after = self._grab(window)
            still = self.inspect(after) if after is not None else ExpandSnapshot()
            # 面板是从"拉起态"点开的，关掉后徽章还立着，要拖回去才算收拾干净
            if still.state is ExpandState.READY:
                if not self._collapse(window):
                    return ExpandResult(
                        action, still, message="扩建面板关了，但徽章拖不回原位，重试中", hold_s=5.0
                    )
                after = self._grab(window)
                still = self.inspect(after) if after is not None else still
            if missing:
                self._block(action, f"必升没到位（{'、'.join(missing)}），先去补建筑")
            else:
                cost = ""
                if snapshot.cost_have is not None and snapshot.cost_need is not None:
                    cost = f"，资源 {snapshot.cost_have:.0f}/{snapshot.cost_need:.0f}"
                self._block(
                    action, f"扩建条件读不出或资源不够（{snapshot.label}{cost}），先不扩"
                )
            return ExpandResult(action, still, ok=True, message=self._last_label, hold_s=2.0)

        if action is ExpandAction.SUBMIT:
            if not self.armed:
                return ExpandResult(action, snapshot, message="面板不是本模块打开的，不点扩建")
            if self.dry_run:
                return ExpandResult(action, snapshot, message="dry-run：会点「扩建」（真的扣资源）", hold_s=60.0)
            if not self._click("expand_submit", window):
                return self._fail(action, snapshot, "没找到「扩建」按钮")
            time.sleep(self.submit_wait_s)
            # 点完可能：回建设页（成功）/ 面板还在（没点动）/ 弹出「资源不足」
            # 或不认识的东西。后两种绝不能当成功记进 state.json。
            after = None
            state = ExpandSnapshot()
            on_page = False
            for _ in range(3):
                after = self._grab(window)
                state = self.inspect(after) if after is not None else ExpandSnapshot()
                on_page = after is not None and self._on_build_page(after)
                if state.state is not ExpandState.UNKNOWN or on_page:
                    break
                time.sleep(1.5)
            self.armed = False
            if state.state is ExpandState.MODAL_BUILDING:
                # 成功：面板变成「扩建进行中」（倒计时 + 加速按钮）
                remaining = state.duration_s or snapshot.duration_s
                self.missing = []
                self._remember_missing()
                self._remember(self.level, remaining)
                self._close_modal(window)
                self._collapse(window)
                target = f"升 {self.level + 1} 本" if self.level is not None else "升级"
                return ExpandResult(
                    action,
                    state,
                    ok=True,
                    message=f"扩建已开始，剩余 {format_seconds(remaining)}（建完{target}）",
                    hold_s=30.0,
                )
            if state.state in (ExpandState.MODAL_UNMET, ExpandState.MODAL_READY, ExpandState.MODAL_READING):
                return self._blocked(action, state, f"点了「扩建」面板还开着（{state.label}）")
            if state.state is ExpandState.UNKNOWN and not on_page:
                return self._blocked(
                    action,
                    state,
                    "点了「扩建」后出现不认识的画面（可能是「资源不足」弹窗），本次没记录进度",
                )
            self.missing = []
            self._remember_missing()
            new_level = (self.level + 1) if self.level is not None else None
            if new_level is not None:
                self.level = new_level
            self._remember(self.level, snapshot.duration_s)
            return ExpandResult(
                action,
                state,
                ok=True,
                message=f"已点扩建，预计耗时 {format_seconds(snapshot.duration_s)}",
                hold_s=30.0,
            )

        # CANCEL：把拉起来的徽章拖回原位
        if self.dry_run:
            return ExpandResult(action, snapshot, message="dry-run：会把徽章拖回原位", hold_s=30.0)
        self.armed = False
        if not self._collapse(window):
            return ExpandResult(action, snapshot, message="徽章拖不回原位，重试中", hold_s=5.0)
        after = self._grab(window)
        state = self.inspect(after) if after is not None else ExpandSnapshot()
        return ExpandResult(action, state, ok=True, message=f"已把徽章拖回原位（{state.label}）", hold_s=1.0)

    # ---------------- 底层 ----------------
    def _drag_up(self, element_name: str) -> bool:
        page = self._page()
        element = page.find(element_name) if page else None
        window = self.ctx.window()
        if element is None or window is None:
            return False
        width, height = window.size
        (x1, y1), (x2, y2) = element.drag_points(width, height)
        self.ctx.input.drag(x1, y1, x2, y2)
        time.sleep(self.settle_s)
        return True

    def _collapse(self, window) -> bool:
        """把拉起的徽章拖回去。

        徽章在屏幕最下沿，往下拖 600px 会跑出客户区；先试"从中心往下拖到边界"，
        不行再从徽章顶部往下拖（可用距离更长）。
        """
        page = self._page()
        element = page.find("expand_drag") if page else None
        if element is None or window is None:
            return False
        width, height = window.size
        (cx, cy), _ = element.drag_points(width, height)
        _x0, y0, _x1, _y1 = element.px(width, height)
        bottom = height - 4
        attempts = [
            (cx, cy, cx, min(bottom, cy + abs(element.dy))),
            (cx, y0 + 4, cx, bottom),
        ]
        for start_x, start_y, end_x, end_y in attempts:
            if end_y - start_y < 60:
                continue
            self.ctx.input.drag(start_x, start_y, end_x, end_y)
            time.sleep(self.settle_s)
            after = self._grab(window)
            state = self.inspect(after) if after is not None else ExpandSnapshot()
            if state.state is not ExpandState.READY:
                return True
            log.debug("拖回徽章没生效，换个起点再试")
        return False

    def _click_badge(self, window) -> bool:
        page = self._page()
        element = page.find("expand_drag") if page else None
        if element is None:
            return False
        width, height = window.size
        x, y = element.center(width, height)
        self.ctx.input.click(x, y)
        time.sleep(self.settle_s)
        return True

    def _click(self, element_name: str, window) -> bool:
        page = self._page()
        element = page.find(element_name) if page else None
        if element is None:
            return False
        width, height = window.size
        x, y = element.center(width, height)
        self.ctx.input.click(x, y)
        time.sleep(self.settle_s)
        return True

    def _grab(self, window):
        return self.ctx.capturer.grab(window)

    def _modal_open(self, window) -> bool:
        page = self._page()
        element = page.find("expand_modal") if page else None
        frame = self._grab(window) if window is not None else None
        if element is None or frame is None or self.uimap is None:
            return False
        return self.uimap.match_element(frame.image, element) >= MODAL_THRESHOLD

    def _close_modal(self, window, attempts: int = 3) -> bool:
        """点 X 关面板。面板有开启动画，点早了会被吞掉，所以重试几次。"""
        page = self._page()
        element = page.find("expand_modal_close") if page else None
        if element is None or window is None:
            return False
        width, height = window.size
        x, y = element.center(width, height)
        for attempt in range(max(1, attempts)):
            self.ctx.input.click(x, y)
            time.sleep(1.5 if attempt else self.settle_s)
            if not self._modal_open(window):
                return True
            log.debug("第 %d 次点 X 没关掉扩建面板，再试", attempt + 1)
        return False

    def _remember(self, level: int | None, duration_s: int | None) -> None:
        store = getattr(self.ctx, "state", None)
        if store is None:
            return
        try:
            store.update(
                {
                    "base_level": level,
                    "expand_submitted_at": time.time(),
                    "expand_duration_s": duration_s,
                },
                flush=True,
            )
            self._expand_until = time.time() + float(duration_s or 0)
        except Exception as exc:  # pragma: no cover - 磁盘问题才走到
            log.debug("记扩建状态失败: %s", exc)

    def _remember_missing(self) -> None:
        """必升清单落到 state.json：重启后不用再开一次扩建面板才知道要补什么。"""
        store = getattr(self.ctx, "state", None)
        if store is None:
            return
        try:
            store.update({"must_build": list(self.missing)}, flush=True)
        except Exception as exc:  # pragma: no cover - 磁盘问题才走到
            log.debug("记必升清单失败: %s", exc)

    def _block(self, action: ExpandAction, message: str, seconds: float | None = None) -> None:
        delay = self.retry_s if seconds is None else float(seconds)
        self._blocked_until = time.monotonic() + delay
        self._last_label = f"{message}；{delay:.0f} 秒内不再试扩建"

    def _blocked(self, action: ExpandAction, snapshot: ExpandSnapshot, message: str) -> ExpandResult:
        self._block(action, message)
        return ExpandResult(action, snapshot, message=self._last_label)

    def _fail(self, action: ExpandAction, snapshot: ExpandSnapshot, message: str) -> ExpandResult:
        return self._blocked(action, snapshot, message)
