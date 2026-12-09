"""自动升本。

真实界面（2560x1600 实测，2026-12-07 ~ 12-08）：

    基地主界面（3D 基地 + 底部「基地建设」页签）
        └─ 点底部「基地建设」页签
              ├─ 有「一键升级」的账号
              │     右上「一键升级」→ 面板 → 橙色「升级」
              │     （右上那个位置在全景视图里是分享，只有列表视图才是它）
              └─ 没有「一键升级」的账号（本账号）
                    底部「中央区 / 港区 / 工业区」建筑卡片
                    └─ 点卡片 → 建筑详情
                          ├─ 左侧橙色「升级 / 建造」→ 开始升一级（长计时）
                          ├─ 底部橙色「强化」→ 把这一级的强化点满
                          └─ 都没有（「等级达到上限」）→ 退出，换下一个

**升级 与 强化 的区别（2026-12-08 用户确认）**：
    升级 = 真正升一级，花资源 + 长时间计时；
    强化 = 只加属性，把当前这一级的进度填满。升级计时结束后，新等级要重新点满强化。
    详情里两个按钮不会同时亮：能升级时强化按钮不出现，反之亦然。

判定链全部以画面为依据，不读内存：
    - 在哪个视图 = 模板匹配（一键升级 / 区域卡片 / 详情面板 / 页签 / 标题）
    - 队列占几格 = 底部计数条 OCR（0/2、1/2、2/2）；读不到就是"未知"，绝不猜成空位
    - 能进面板吗 = 点完重新抓帧看面板标记
    - 能点哪个   = 橙色按钮像素占比（升级 0.64 / 强化 0.65 可点，0~0.03 不可点）

铁律：绝不按 Esc（会弹退出确认），绝不点「加速」「直播挂件」这类付费入口，
认不出的页面只等不动。
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from enum import StrEnum

from ..core.pages import PageKind
from ..core.paths import REPORT_DIR
from ..core.safety import ActionBlocked
from ..core.schedule import Ticker
from ..core.vision import find_best, save_png
from .base import Module
from .expand import ExpandAction, Expander, ExpandState

ORANGE_LO = (10, 120, 150)
ORANGE_HI = (30, 255, 255)

TMPL_PANEL = "anchor_base_first"   # 面板底部「基地升级优先」
TMPL_ONEKEY = "anchor_onekey_btn"  # 右上「一键升级」：只在建筑列表视图出现
TMPL_DISTRICT = "anchor_district"  # 底部「中央区」标题：区域建筑卡片布局独有
TMPL_DETAIL = "anchor_detail_info"  # 详情面板右上那个 i：建筑详情独有

R_ONEKEY = "btn_onekey"
R_TAB = "btn_base_tab"
R_BASE_HOME = "btn_base_home"      # 星图左下角「基地」
R_COLLAPSE = "btn_collapse"
R_QUEUE = "queue_counter"          # 底部队列计数（0/2、1/2、2/2），需真机标定
R_DISTRICTS = "district_strip"     # 底部「中央区/港区/工业区」标题条
R_CARDS = "card_area"              # 底部建筑卡片（名字 + 等级）
R_LEVEL = "btn_level"              # 建筑详情左侧的橙色「升级 / 建造」
R_ENHANCE = "btn_enhance"          # 建筑详情底部的橙色「强化」
R_DETAIL_PANEL = "detail_panel"    # 建筑详情左侧信息面板（标题/等级/属性）

DISTRICT_WORDS = ("中央区", "港区", "工业区")

# 底部卡片区会混进按钮文字（真机踩过：把「参与寻宝加速基地升级」「装备生效中」
# 当成建筑点了一下）。这些一律不当建筑卡片。
IGNORE_CARD_WORDS = ("任务", "装备生效", "寻宝", "加速", "领取", "前往", "一键", "建造队列")

PANEL_THRESHOLD = 0.80
ONEKEY_THRESHOLD = 0.85
ANCHOR_THRESHOLD = 0.85

# 建筑详情里两个橙色按钮的判定阈值（橙色像素占比）。
# 实测：可点时长这样 —— 升级/建造 0.64，强化 0.65；不可点 0~0.03。
LEVEL_RATIO_MIN = 0.15
ENHANCE_RATIO_MIN = 0.15

# 建筑详情里橙色按钮是「按颜色找」的，不再死记一个框：
# 信息面板的属性行数不一样（主力舰生产线 2 行、通用港口3 3 行），
# 面板一高，「升级」按钮就整体往下挪，固定框会正好落在按钮下面一行。
# 搜索范围（归一化）：左边信息面板下方的按钮 / 底部中间的强化按钮。
LEVEL_SEARCH = (0.10, 0.30, 0.36, 0.80)
ENHANCE_SEARCH = (0.34, 0.80, 0.78, 0.995)
BUTTON_MIN_AREA = 3000          # 按钮橙色实心块的最小像素面积
BUTTON_MIN_W = 80
BUTTON_MIN_H = 30
BUTTON_RATIO = (1.8, 9.0)       # 宽/高：圆角长条按钮；单个字块 ratio≈1 被滤掉
BUTTON_MIN_FILL = 0.55          # 橙色面积 / 外框面积：实心按钮 >0.85，文字很低


def pick_button_box(
    stats: list[tuple[int, int, int, int, int]],
) -> tuple[int, int, int, int] | None:
    """从橙色连通域里挑「实心宽按钮」，返回相对坐标 (x, y, w, h)。

    stats 是 (x, y, w, h, area)，来自 cv2.connectedComponentsWithStats。
    按钮是圆角长条：宽高比 2~9、橙色占外框 60%+；「等级达到上限」这类
    文字是单个字块（宽高比≈1、填充率低），都会被滤掉。
    """
    best: tuple[int, int, int, int, int] | None = None
    for x, y, w, h, area in stats:
        if area < BUTTON_MIN_AREA or w < BUTTON_MIN_W or h < BUTTON_MIN_H:
            continue
        ratio = w / max(1, h)
        fill = area / float(w * h)
        if not BUTTON_RATIO[0] <= ratio <= BUTTON_RATIO[1] or fill < BUTTON_MIN_FILL:
            continue
        if best is None or area > best[4]:
            best = (x, y, w, h, area)
    return None if best is None else best[:4]


def detail_action(level_ratio: float, enhance_ratio: float) -> str:
    """建筑详情里该点哪个按钮：level / enhance / none。

    升级优先：升级按钮出现时，说明这一级的强化已经点满了。
    """
    if level_ratio >= LEVEL_RATIO_MIN:
        return "level"
    if enhance_ratio >= ENHANCE_RATIO_MIN:
        return "enhance"
    return "none"


class View(StrEnum):
    """基地建设页面的子视图。"""

    PANEL = "面板"
    BUILD_LIST = "建筑列表"        # 右上「一键升级」
    LIST_NO_ONEKEY = "建筑列表(无一键升级)"  # 只有底部区域卡片：本账号的布局
    DETAIL = "建筑详情"            # 点卡片进去的那一屏，底部有「强化」
    BASE_3D = "基地全景"           # 3D 基地 + 底部区域条，显示队列倒计时
    BASE_MAIN = "基地主界面"       # 只有底部页签
    OTHER = "其它"


class Step(StrEnum):
    """这一轮该干什么。决策与执行分开，方便离线单测。"""

    HANDLE_PANEL = "处理面板"
    OPEN_PANEL = "点一键升级"
    EXPAND_LIST = "展开建筑列表"
    COLLAPSE = "收起回全景"
    OPEN_BUILDING = "点建筑卡片"
    DETAIL_ACTION = "处理建筑详情"
    LEAVE_DETAIL = "退出建筑详情"
    WAIT_FULL = "队列满，等"
    WAIT_NO_ONEKEY = "本账号没有一键升级，不动"
    WAIT = "等"


@dataclass
class Card:
    """底部区域条里的一张建筑卡片。"""

    name: str
    cx: int
    cy: int
    cur: int | None = None       # 当前等级
    total: int | None = None     # 满级

    @property
    def upgradable(self) -> bool:
        # 读不到等级时按"能升"处理：宁可点进去看一眼，也别把能升的漏掉
        if self.cur is None or self.total is None:
            return True
        return self.cur < self.total

    @property
    def label(self) -> str:
        if self.cur is None or self.total is None:
            return self.name
        return f"{self.name} {self.cur}/{self.total}"


_QUEUE_RE = re.compile(r"(\d{1,2})\s*[/／|]\s*(\d{1,2})")


def parse_queue_text(text: str) -> tuple[int, int] | None:
    """从 OCR 文字里抠出 (已占用, 总数)。认不出或数不合理就返回 None。"""
    match = _QUEUE_RE.search(text or "")
    if not match:
        return None
    used, total = int(match.group(1)), int(match.group(2))
    if total <= 0 or total > 8 or used < 0 or used > total:
        return None
    return used, total


def queue_is_full(queue: tuple[int, int] | None) -> bool | None:
    """None = 没读到，不代表空位。"""
    if queue is None:
        return None
    return queue[0] >= queue[1]


def strict_must_build(
    must_build: list[str] | tuple[str, ...],
    queue: tuple[int, int] | None,
) -> bool:
    """有必升清单时，本轮是否只许点必升。

    用户要求：一栋必升在建造、队列还有空位时，空闲的那一格按路线图升非必升；
    只有队列满（2/2）或读不出队列时才严格只点必升。
    """
    if not must_build:
        return False
    return queue_is_full(queue) is not False


def queue_watch_step(
    queue: tuple[int, int] | None,
    unknown_reads: int = 0,
    *,
    max_unknown: int = 3,
) -> str:
    """在主界面盯队列时这一轮干什么。

    wait = 继续等（队列满，或还没读出来）；
    back_to_build = 队列有空位（或实在读不出来），回建设页干活。
    """
    if queue is None:
        return "back_to_build" if unknown_reads >= max_unknown else "wait"
    return "wait" if queue[0] >= queue[1] else "back_to_build"


def is_building_card(name: str) -> bool:
    """底部卡片 OCR 的文字是不是建筑。

    卡片区覆盖底部整条，会读到「任务」「装备生效中」「参与寻宝加速基地升级」
    这些按钮文字；点它们不会进详情，还可能打开活动页，必须先过滤。
    """
    text = (name or "").strip()
    if not text:
        return False
    return not any(word in text for word in IGNORE_CARD_WORDS)


def normal_name(name: str) -> str:
    """建筑名归一化：去空格，把结尾的罗马数字 I 当成 1。

    游戏里「主力舰生产线I」的卡片 OCR 通常只读到「主力舰生产线」，
    归一化之后两种写法能对上；但阿拉伯数字 2/3 是不同建筑，不能抹掉。
    """
    text = (name or "").strip().replace(" ", "")
    if text and text[-1] in ("I", "Ⅰ", "ⅰ", "l"):
        text = text[:-1] + "1"
    return text


def names_match(a: str, b: str) -> bool:
    """两个建筑名是不是同一栋。

    先精确匹配（忽略结尾罗马数字），再允许「只差一个字」的包含：
    「主力舰生产线」vs「主力舰生产线I」算同一栋；
    「居住区」vs「小型居住区」差两个字，不能算 —— 否则路线图里的
    「小型居住区」会把卡片「居住区」匹配走，升错建筑。
    """
    left, right = normal_name(a), normal_name(b)
    if not left or not right:
        return False
    if left == right:
        return True
    if left in right or right in left:
        return abs(len(left) - len(right)) <= 1
    return False


def choose_card(
    cards: list[Card],
    order: list[str] | tuple[str, ...] = (),
    locked: list[str] | tuple[str, ...] = (),
    skip: set[str] | None = None,
    strict: bool = False,
    targets: dict[str, int] | None = None,
) -> Card | None:
    """从卡片里挑这一轮要点的那张。

    - order 有内容时按顺序优先（names_match：忽略结尾罗马数字 I）
    - locked 里的建筑永不点
    - skip 是本轮已经试过打不动的建筑（建造中 / 没资源）
    - targets 是「名字 -> 目标等级」，到了目标等级的卡片不再点（0 = 不限）
    - strict=True 时 order 没命中就不点；默认 strict=False 回退到「第一张能升的」
    """
    skip = skip or set()
    targets = targets or {}

    def reached_target(card: Card) -> bool:
        for want, level in targets.items():
            if not names_match(want, card.name):
                continue
            if level > 0 and card.cur is not None and card.cur >= level:
                return True
        return False

    usable = [
        card
        for card in cards
        if card.name not in skip
        and not any(word in card.name or card.name in word for word in locked)
        and not reached_target(card)
    ]
    if order:
        for want in order:
            for card in usable:
                if not card.upgradable:
                    continue
                if names_match(want, card.name):
                    return card
        if strict:
            return None

    # 等级读得到的优先（读不到的可能是满级建筑，比如贸易管理中心 1/1 的
    # 小字 OCR 经常认不出），这样不会一开始就点进满级建筑里空转。
    known = [card for card in usable if card.cur is not None and card.total is not None and card.upgradable]
    if known:
        return known[0]
    unknown = [card for card in usable if card.cur is None or card.total is None]
    if unknown:
        return unknown[0]
    return None


def decide(view: View, queue: tuple[int, int] | None, *, enhance: bool = True) -> Step:
    """纯决策：知道视图和队列占用后，这一轮该做什么。

    队列读不到（None）时按「不空」处理：先去列表视图试一次，
    试不出结果再退避——宁可少升一次，也不空转点按钮。
    enhance=False 时不会点任何建筑。
    """
    full = queue_is_full(queue)
    if view is View.PANEL:
        return Step.HANDLE_PANEL
    if view is View.BUILD_LIST:
        return Step.COLLAPSE if full else Step.OPEN_PANEL
    if view is View.LIST_NO_ONEKEY:
        # 只有「区域建筑卡片」的布局：底部那个坐标是建筑卡片，
        # 点下去会进建筑详情，绝不能当成「展开列表」的页签。
        return Step.OPEN_BUILDING if enhance else Step.WAIT_NO_ONEKEY
    if view is View.DETAIL:
        return Step.DETAIL_ACTION if enhance else Step.LEAVE_DETAIL
    if view is View.BASE_3D:
        return Step.WAIT_FULL if full else Step.EXPAND_LIST
    if view is View.BASE_MAIN:
        return Step.EXPAND_LIST
    return Step.WAIT


@dataclass
class Outcome:
    """一轮的结果：算不算"有进展"，以及要不要压住下一次检查。"""

    progress: bool = False
    hold_s: float | None = None
    # 等资源 / 等建造计时这类"游戏不来进度就只能等"的情况：
    # 不受 hold_cap_s（默认 8 秒）限制。其它情况一律最多等 8 秒就做下一件事。
    deliberate_wait: bool = False


class UpgradeModule(Module):
    id = "upgrade"
    name = "自动升本"
    hotkey_action = "upgrade"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        cfg = ctx.config.upgrade or {}
        module_cfg = cfg.get("module", {})
        self.interval = float(module_cfg.get("interval_s", 20))
        self.dry_run = bool(module_cfg.get("dry_run", True))
        self.max_per_hour = int(module_cfg.get("max_upgrades_per_hour", 6))
        # 每轮最多提交几次。实测：升级后按钮会有一段时间没反应，
        # 所以每轮只点一次，剩下的交给下一轮。
        self.max_per_cycle = int(module_cfg.get("max_per_cycle", 1))
        # 队列满时等多久再看。没有倒计时 OCR 之前先按固定值等，带随机抖动。
        self.wait_full_s = float(module_cfg.get("wait_full_s", 90))
        # 一次操作做完，最多等这么久就做下一件（用户要求：不要为了等而等）
        self.hold_cap_s = float(module_cfg.get("hold_cap_s", 8.0))
        # 队列满 → 回基地主界面，每这么久看一眼队列计数
        self.queue_poll_s = float(module_cfg.get("queue_poll_s", 5.0))
        self.fail_snapshot = bool(module_cfg.get("fail_snapshot", True))
        self.snapshot_cooldown_s = float(module_cfg.get("snapshot_cooldown_s", 300))
        # 点完必须等动画走完再判页面，否则会把"还在转场"当成"没进去"
        self.action_settle_s = float(module_cfg.get("action_settle_s", 3.0))
        # 连点强化时不用等满 3 秒，只要按钮状态稳定下来
        self.enhance_settle_s = float(module_cfg.get("enhance_settle_s", 1.2))

        # 逐建筑「强化」策略（没有一键升级的账号用）
        strategy = cfg.get("strategy", {})
        self.enhance = bool(strategy.get("enhance", True))
        self.enhance_max_per_cycle = int(strategy.get("enhance_max_per_cycle", 12))
        self.enhance_idle_buildings = int(strategy.get("enhance_idle_buildings", 3))
        self.enhance_wait_s = float(strategy.get("enhance_wait_s", 300))
        # 队列有空位但资源不够时的等待（金属/晶体慢慢涨，比 300 秒跟得紧一点）
        self.resource_wait_s = float(strategy.get("resource_wait_s", 60))
        # 「没有可点的按钮」（资源不够/在建造）隔这么久再回来看这个建筑
        self.resource_retry_s = float(strategy.get("resource_retry_s", 90))
        self.skip_ttl_s = float(strategy.get("skip_ttl_s", 3600))
        self._skip: dict[str, float] = {}
        self._idle_streak = 0
        self._last_card: str | None = None
        self._enhance_count = 0
        self._level_count = 0
        # 必升建筑允许用动员令「加速」（其它建筑一律不碰加速）
        self.accel_must_build = bool(strategy.get("accel_must_build", True))
        # 必升建筑点完「升级」后，趁按钮变成「加速」当场烧动员令
        self.accel_after_upgrade = bool(strategy.get("accel_after_upgrade", True))
        self.accel_max_per_hour = int(strategy.get("accel_max_per_hour", 12))
        self._accel_clicks: list[float] = []
        # 点完升级后的建造要跑很久，这段时间先去干别的
        self.level_wait_s = float(strategy.get("level_wait_s", 600))

        # 基地扩建（几本）：见 modules/expand.py 顶部的流程图
        expand_cfg = cfg.get("expand") or {}
        self._expand_state = ""
        self.expander: Expander | None = None
        if bool(expand_cfg.get("enabled", True)) and getattr(ctx, "uimap", None) is not None:
            self.expander = Expander(
                ctx,
                dry_run=self.dry_run,
                allow=True,
                max_level=int(expand_cfg.get("max_level", 8) or 0),
                settle_s=self.action_settle_s,
                submit_wait_s=float(expand_cfg.get("submit_wait_s", 2.5)),
                retry_s=float(expand_cfg.get("retry_s", 900.0)),
            )

        self.ticker = Ticker(self.interval, jitter=0.35, backoff_factor=1.7, backoff_max=180.0)
        self._rng = random.Random()
        self._clicks: list[float] = []
        self._panel_open = False
        self._view = View.OTHER
        self._queue: tuple[int, int] | None = None
        # 上次读到队列的时间：队列计数只有基地主界面读得到，回到建设页后
        # 不能每轮都把它清成未知（否则"队列有空位"就永远用不上）。
        self._queue_at = 0.0
        self.queue_ttl_s = float(strategy.get("queue_ttl_s", 180))
        # 队列满时：回基地主界面盯队列（每 queue_poll_s 秒看一次）
        self._queue_watch = False
        # 队列刚空出来、还是没建筑可点 = 资源不够（不是队列满），别在两边反复跳
        self._queue_free = False
        self._queue_unknown = 0
        self._last_snapshot = 0.0
        self._set_state("未检查")

    # ---------------- 主循环 ----------------
    def tick(self) -> None:
        if not self.ticker.due():
            return
        try:
            outcome = self._step() or Outcome()
        except Exception as exc:
            self.note_error(f"升本异常: {exc}")
            self.ticker.reset(success=False)
            return
        if outcome.hold_s is not None:
            # 队列满 / 刚收起：按自己的节奏等，不让指数退避覆盖。
            # 除了"等资源/等建造计时"，一次操作之后最多等 hold_cap_s 秒就做下一件。
            hold = outcome.hold_s
            if not outcome.deliberate_wait:
                hold = min(hold, self.hold_cap_s)
            self.ticker.skip(hold)
        else:
            if outcome.progress:
                # 有进展就别按 20 秒的基础节奏歇着：等动画落定就做下一件
                self.ticker.skip(min(self.hold_cap_s, 2.0))
            else:
                self.ticker.reset(success=False)
        if outcome.progress:
            self.ctx.safety.mark_progress()

    def _step(self) -> Outcome:
        window = self.ctx.window()
        if window is None:
            self._set_state("找不到游戏窗口")
            return Outcome()
        frame = self.ctx.capturer.grab(window)
        if frame is None:
            self._set_state("抓帧失败")
            return Outcome()

        # 面板优先：面板开着时底下的页面依然可见，不能只靠页面识别
        self._panel_open = self._panel_visible(frame)
        if self._panel_open:
            self._view = View.PANEL
            return Outcome(progress=self._handle_panel(frame))

        # 误开的「动员令加速」弹窗：只关不确认（点「确认」会白耗动员令）
        if self._accel_dialog_open(frame):
            return self._close_accel_dialog(window)

        # 扩建面板一开，背景会被压暗，页面识别就不认识了 —— 所以扩建优先。
        # 拉起态/面板态都属于"扩建这边正在做一件事"，这一轮不再看别的。
        expand_snapshot = None
        if self.expander is not None:
            expand_snapshot = self.expander.inspect(frame)
            if expand_snapshot.state in (
                ExpandState.MODAL_UNMET,
                ExpandState.MODAL_READY,
                ExpandState.MODAL_READING,
                ExpandState.MODAL_BUILDING,
                ExpandState.READY,
            ):
                expanded = self._expand_round(window, frame, expand_snapshot)
                # None = 扩建这边只是"等/退避"，让给下面的升建筑流程
                if expanded is not None:
                    return expanded

        self._view, kind = self._detect_view(frame)
        if self._view is View.OTHER:
            if kind is PageKind.GALAXY_LIST:
                self._set_state("客户端停在选服界面（星系列表），需要人工登录")
                self.note_error("在选服界面：自动升本暂停，等人处理")
                return Outcome()
            if kind is PageKind.STAR_MAP:
                return self._go_base(window)
            self._snapshot(frame, "unknown_page")
            self._set_state(f"当前页面「{kind.value}」，不认识（只等不动，已存现场图）")
            return Outcome()

        # 队列满的时候人都在主界面看队列：这里也照做，别在建设页瞎点
        if self._queue_watch:
            if self._view is View.BASE_MAIN:
                return self._poll_queue(window, frame)
            if self._view in (View.DETAIL, View.LIST_NO_ONEKEY, View.BUILD_LIST):
                return self._back_to_overview(window, frame)

        # 队列计数只在基地主界面底部显示；建设页同位置是港区计数，不能拿来当队列。
        # 读到了就记住（建设页读不到时保留上一次的值，超过 queue_ttl_s 才作废）。
        if self._view is View.BASE_MAIN:
            queue = self._read_queue(frame, page="基地主界面")
            if queue is not None:
                self._set_queue(queue)

        # 建设页先看扩建：计时中/到上限就照常去升建筑，可扩就先扩
        if (
            self.expander is not None
            and not self._queue_watch
            and kind is PageKind.BASE_BUILD
            and self._view is View.LIST_NO_ONEKEY
        ):
            outcome = self._expand_round(window, frame, expand_snapshot)
            if outcome is not None:
                return outcome

        step = decide(self._view, self._known_queue(), enhance=self.enhance)
        return self._run_step(step, window, frame)

    # ---------------- 视图判断 ----------------
    def _matches(self, frame, template_name: str, region_name: str, threshold: float) -> bool:
        template = self.ctx.pages.cache.get(template_name, threshold)
        if template is None:
            return False
        box = self.region_px(region_name, frame.width, frame.height)
        return find_best(frame.image, template.image, threshold, region=box) is not None

    def _panel_visible(self, frame) -> bool:
        return self._matches(frame, TMPL_PANEL, "panel_search", PANEL_THRESHOLD)

    def _detect_view(self, frame) -> tuple[View, PageKind]:
        """返回 (子视图, 页面种类)。页面种类只用于日志和兜底判断。

        用模板而不是 OCR 区分四个子视图：模板 20ms，OCR 单次 1.6~2.5 秒，
        每轮都要判好几次，OCR 会把一轮拖到 20 秒。
        """
        if self._matches(frame, TMPL_ONEKEY, R_ONEKEY, ONEKEY_THRESHOLD):
            return View.BUILD_LIST, PageKind.BASE_BUILD
        kind = self.ctx.pages.detect(frame).kind
        if kind is PageKind.BASE_BUILD:
            # 建筑详情：左侧面板右上角的 i 按钮
            if self._matches(frame, TMPL_DETAIL, R_DETAIL_PANEL, ANCHOR_THRESHOLD):
                return View.DETAIL, kind
            # 区域建筑卡片：底部「中央区」标题
            if self._matches(frame, TMPL_DISTRICT, R_DISTRICTS, ANCHOR_THRESHOLD):
                return View.LIST_NO_ONEKEY, kind
            # 都认不出：按"底部坐标可能是卡片"处理，绝不点它
            return View.LIST_NO_ONEKEY, kind
        if kind is PageKind.BASE_MAIN:
            return View.BASE_MAIN, kind
        return View.OTHER, kind

    def _ocr_region(self, frame, region_name: str, scale: float = 1.6):
        box = self.region_px(region_name, frame.width, frame.height)
        if box is None:
            return None
        import cv2

        x1, y1, x2, y2 = box
        roi = frame.image[y1:y2, x1:x2]
        if roi.size == 0:
            return None
        big = cv2.resize(roi, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        return (x1, y1, scale, self.ctx.ocr.read(big, min_score=0.5))

    # ---------------- 执行 ----------------
    def _run_step(self, step: Step, window, frame) -> Outcome:
        if step is Step.WAIT_FULL:
            return self._watch_queue(window, frame, f"建造队列已满（{self._queue_text()}）")

        if step is Step.WAIT_NO_ONEKEY:
            # 没有「一键升级」，且逐建筑强化被配置关掉了：只报状态，不点。
            self._set_state("本账号没有「一键升级」，逐建筑强化已关闭（strategy.enhance = false）")
            return Outcome(hold_s=300.0, deliberate_wait=True)

        if step is Step.OPEN_BUILDING:
            return self._open_building(window, frame)

        if step is Step.DETAIL_ACTION:
            return self._detail_round(window, frame)

        if step is Step.LEAVE_DETAIL:
            self._leave_detail(window)
            return Outcome(hold_s=5.0)

        if step is Step.EXPAND_LIST:
            return Outcome(progress=self._expand_list(window))

        if step is Step.OPEN_PANEL:
            return self._open_and_submit(window, frame)

        if step is Step.COLLAPSE:
            # 列表视图看不到队列，收起回全景，然后按队列满的节奏去主界面盯队列
            return self._watch_queue(window, frame, f"队列已满（{self._queue_text()}），收起回全景")

        self._set_state(f"在「{self._view.value}」，这一轮不动")
        return Outcome()

    def _expand_round(self, window, frame, snapshot=None) -> Outcome | None:
        """扩建优先：返回 None 表示扩建这边没事，这一轮照常去升建筑。"""
        if self.expander is None:
            return None
        result = self.expander.run(window, frame, snapshot)
        self._expand_state = result.message
        if result.action is ExpandAction.WAIT:
            # 扩建计时中 / 已到上限：让给"升建筑"
            return None
        if result.action is ExpandAction.BACKOFF:
            if self.expander.badge_raised():
                # 徽章还立着 = 底部不是常态的建筑列表，这时候点卡片会点错
                self._set_state(f"[扩建] {result.message}（徽章还立着，这一轮不动）")
                return Outcome(hold_s=60.0)
            return None
        if self.dry_run:
            self._set_state(f"扩建（dry-run）：{result.message}")
            return None
        self._set_state(f"[扩建] {result.message}")
        if result.ok:
            return Outcome(progress=True, hold_s=result.hold_s)
        return Outcome(hold_s=result.hold_s)

    def _expand_list(self, window) -> bool:
        """基地主界面 / 全景视图 → 点底部「基地建设」页签。"""
        if self.dry_run:
            self._set_state(f"在{self._view.value}（dry-run 不点「基地建设」页签）")
            self.log.info("[dry-run] 本该点底部「基地建设」页签")
            return False
        center = self.region_center(R_TAB, *window.size)
        if center is None:
            self.note_error("未校准 btn_base_tab")
            return False
        self.ctx.input.click(*center)
        self._settle()
        frame = self.ctx.capturer.grab(window)
        if frame is not None:
            view, kind = self._detect_view(frame)
            # 只要页面已经是「基地建设」就算进去了，子视图下一轮再细分
            if kind is PageKind.BASE_BUILD:
                self._set_state(f"已进入建设页（{view.value}）")
                self.log.info("已从「%s」进入建设页", self._view.value)
                return True
        self._set_state("点了「基地建设」页签但没进建设页，等下一轮")
        self._snapshot(frame, "enter_build_failed")
        return False

    def _go_base(self, window) -> Outcome:
        """星图 → 点左下角「基地」，回到基地主界面。"""
        if self.dry_run:
            self._set_state("在星图，会点左下角「基地」（dry-run 不点）")
            return Outcome()
        center = self.region_center(R_BASE_HOME, *window.size)
        if center is None:
            self.note_error("未校准 btn_base_home")
            return Outcome()
        self.ctx.input.click(*center)
        self._settle()
        frame = self.ctx.capturer.grab(window)
        if frame is not None:
            kind = self.ctx.pages.detect(frame).kind
            if kind in (PageKind.BASE_MAIN, PageKind.BASE_BUILD):
                self._set_state(f"已从星图回到基地（{kind.value}）")
                return Outcome(progress=True)
        self._set_state("点了左下角「基地」但没回到基地，等下一轮")
        self._snapshot(frame, "go_base_failed")
        return Outcome()

    def _collapse(self, window) -> bool:
        if self.dry_run:
            self._set_state("建筑列表（dry-run 不收起重试）")
            return False
        center = self.region_center(R_COLLAPSE, *window.size)
        if center is None:
            self.note_error("未校准 btn_collapse")
            return False
        self.ctx.input.click(*center)
        self._settle()
        return True

    # ---------------- 逐建筑强化（没有一键升级的账号） ----------------
    def _active_profile(self) -> dict:
        profiles = self.ctx.config.profiles or {}
        name = str(profiles.get("active") or "")
        if not name:
            return {}
        return (profiles.get("profiles") or {}).get(name) or {}

    def _build_order(self) -> list[str]:
        entries = self._active_profile().get("build_order") or []
        order = [str(entry.get("name", "")) for entry in entries if entry.get("name")]
        if self.expander is not None:
            # 扩建面板给出的必升建筑排最前面（清单由游戏给，代码里不写死）
            missing = [name for name in self.expander.missing if name]
            if missing:
                rest = [
                    name
                    for name in order
                    if not any(names_match(name, need) for need in missing)
                ]
                order = missing + rest
        return order

    def _target_levels(self) -> dict[str, int]:
        entries = self._active_profile().get("build_order") or []
        targets: dict[str, int] = {}
        for entry in entries:
            name = str(entry.get("name", ""))
            if name:
                targets[name] = int(entry.get("target_level", 0) or 0)
        return targets

    def _locked_buildings(self) -> list[str]:
        locked = list(self._active_profile().get("locked_buildings") or [])
        locked += list(((self.ctx.config.upgrade or {}).get("upgrades") or {}).get("locked_buildings") or [])
        return [str(word) for word in locked]

    def _active_skip(self) -> set[str]:
        now = time.time()
        self._skip = {name: until for name, until in self._skip.items() if until > now}
        return set(self._skip)

    def _skip_card(self, name: str, ttl: float | None = None) -> None:
        """记下「这个建筑先别碰」，默认 1 小时；升级计时期间用更短的 TTL。"""
        if name:
            self._skip[name] = time.time() + float(self.skip_ttl_s if ttl is None else ttl)

    def _scan_cards(self, frame) -> list[Card]:
        """OCR 底部区域条，得到「名字 + 当前/满级 + 点击坐标」。

        优先用 ui_map 里「基地建设」的 cards 列表区（实测覆盖三行卡片），
        没标定才退回老的 regions.toml card_area。
        """
        rows = self._uimap_cards(frame)
        if rows is not None:
            return [
                Card(name=row.name, cx=row.cx, cy=row.cy, cur=row.cur, total=row.total)
                for row in rows
                if is_building_card(row.name)
            ]
        return [card for card in self._scan_cards_legacy(frame) if is_building_card(card.name)]

    def _uimap_cards(self, frame):
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("基地建设") if uimap is not None else None
        element = page.find("cards") if page else None
        if element is None or frame is None or uimap is None:
            return None
        return uimap.read_cards(frame, element, self.ctx.ocr)

    def _scan_cards_legacy(self, frame) -> list[Card]:
        got = self._ocr_region(frame, R_CARDS, scale=1.6)
        if got is None:
            return []
        x0, y0, scale, items = got
        names: list[tuple[str, int, int]] = []
        levels: list[tuple[int, int, int, int]] = []
        for item in items:
            text = item.text.strip()
            match = re.fullmatch(r"(\d{1,2})\s*[/／]\s*(\d{1,2})", text)
            cx = int(item.cx / scale) + x0
            cy = int(item.cy / scale) + y0
            if match:
                levels.append((cx, cy, int(match.group(1)), int(match.group(2))))
                continue
            if not 2 <= len(text) <= 12 or text in DISTRICT_WORDS:
                continue
            if not all("\u4e00" <= ch <= "\u9fff" or ch.isdigit() for ch in text):
                continue
            names.append((text, cx, cy))

        cards: list[Card] = []
        for text, cx, cy in names:
            best: tuple[int, int, int] | None = None
            for level_x, level_y, cur, total in levels:
                if abs(level_y - cy) > 24 or level_x < cx:
                    continue
                distance = level_x - cx
                if distance > 420:
                    continue
                if best is None or distance < best[0]:
                    best = (distance, cur, total)
            cards.append(
                Card(
                    name=text,
                    cx=cx,
                    cy=cy,
                    cur=best[1] if best else None,
                    total=best[2] if best else None,
                )
            )
        # 先按行、再按列：视觉顺序和 OCR 返回顺序无关
        cards.sort(key=lambda card: (round(card.cy / 40), card.cx))
        return cards

    def _open_building(self, window, frame) -> Outcome:
        cards = self._scan_cards(frame)
        if not cards:
            self._set_state("底部没扫到建筑卡片，5 秒后重扫")
            return Outcome(hold_s=5.0)
        missing = self._must_build_names()
        # 队列有空位时允许按路线图升非必升（一栋必升在建造，另一格别空着）；
        # 队列满或读不出时才严格只点必升。
        strict = strict_must_build(missing, self._known_queue())
        order = self._build_order()
        if strict:
            # 严格模式只认必升清单：_build_order 里还带着路线图建筑，
            # 不砍掉的话"严格"其实挡不住它们。
            order = list(missing)
        card = choose_card(
            cards,
            order=order,
            locked=self._locked_buildings(),
            skip=self._active_skip(),
            targets=self._target_levels(),
            strict=strict or bool(self._active_profile().get("strict")),
        )
        if card is None:
            queue_free = queue_is_full(self._known_queue()) is False
            if missing and not queue_free:
                blocked = (
                    f"必升建筑暂时升不动（{'、'.join(missing)} 在建造队列或资源不够），"
                    "队列满/未知，先不点其它建筑"
                )
            elif missing:
                blocked = (
                    "必升和路线图上的建筑这会儿都点不动"
                    f"（{len(cards)} 张卡片：队列/资源/等级）"
                )
            else:
                blocked = f"没有可点建筑（{len(cards)} 张卡片：已到目标等级/休整中）"
            if self._queue_free:
                # 队列刚空出来还是没得点 —— 那是资源不够（金属/晶体），等一会儿再来
                self._queue_free = False
                self._set_state(
                    f"{blocked}；队列有余位但资源不够，{self.resource_wait_s:.0f} 秒后再看"
                )
                return Outcome(hold_s=self.resource_wait_s, deliberate_wait=True)
            return self._watch_queue(window, frame, blocked)
        if self.dry_run:
            self._set_state(f"建筑列表，会点「{card.label}」（dry-run 不点）")
            return Outcome()
        try:
            self.ctx.input.click(card.cx, card.cy)
        except ActionBlocked as exc:
            text = str(exc)
            if "禁点" in text:
                # 卡片坐标撞上禁点区（比如 OCR 偏了一点点）：跳过这张
                self._skip_card(card.name, 300)
                self._set_state(f"「{card.label}」坐标落在禁点区（{text}），跳过")
            else:
                # 真人操作 / 不在前台：不跳卡片，下一轮再来
                self._set_state(f"这一轮先不动（{text}）")
            return Outcome(hold_s=5.0)
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is not None and self._detect_view(after)[0] is View.DETAIL:
            self._last_card = card.name
            extra = bool(missing) and not any(
                names_match(name, card.name) for name in missing
            )
            prefix = "必升正在队列里，空闲队列位按路线图升" if extra else "已进入"
            self._set_state(f"{prefix}「{card.label}」详情")
            return Outcome(progress=True)
        self._set_state(f"点「{card.label}」没进详情，先跳过它")
        self._skip_card(card.name)
        return Outcome(hold_s=10.0)

    def _orange(self, region_name: str, frame) -> float:
        box = self.region_px(region_name, frame.width, frame.height)
        if box is None:
            return 0.0
        x1, y1, x2, y2 = box
        return self._ratio(frame.image[y1:y2, x1:x2])

    def _find_orange_button(self, frame, search: tuple[float, float, float, float]):
        """在归一化搜索区里按颜色找实心橙色按钮，返回 (bbox, center)，单位像素。

        按钮会随信息面板行数上下移动，所以不能用一个固定框去量橙色占比。
        """
        import cv2

        width, height = frame.width, frame.height
        x0, y0 = int(search[0] * width), int(search[1] * height)
        x1, y1 = int(search[2] * width), int(search[3] * height)
        roi = frame.image[y0:y1, x0:x1]
        if roi.size == 0:
            return None
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, ORANGE_LO, ORANGE_HI)
        count, _labels, stats, _centers = cv2.connectedComponentsWithStats(mask, 8)
        boxes = [tuple(int(v) for v in stats[i]) for i in range(1, count)]
        box = pick_button_box(boxes)
        if box is None:
            return None
        bx, by, bw, bh = box
        abs_box = (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)
        center = (abs_box[0] + bw // 2, abs_box[1] + bh // 2)
        return abs_box, center

    def _locate_button(self, frame, search, region_name: str):
        """先按颜色动态找按钮；实在找不到再退回旧标定框（兼容老标定）。"""
        found = self._find_orange_button(frame, search)
        if found is not None:
            return found
        if self._orange(region_name, frame) < LEVEL_RATIO_MIN:
            return None
        box = self.region_px(region_name, frame.width, frame.height)
        if box is None:
            return None
        x1, y1, x2, y2 = box
        return (x1, y1, x2, y2), ((x1 + x2) // 2, (y1 + y2) // 2)

    def _label_in_box(self, frame, box: tuple[int, int, int, int]) -> str:
        """OCR 一个按钮框里的字（升级/建造/加速/强化）。"""
        import cv2

        x1, y1, x2, y2 = box
        pad = 4
        y1, x1 = max(0, y1 - pad), max(0, x1 - pad)
        y2, x2 = min(frame.height, y2 + pad), min(frame.width, x2 + pad)
        roi = frame.image[y1:y2, x1:x2]
        if roi.size == 0:
            return ""
        big = cv2.resize(roi, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        items = self.ctx.ocr.read(big, min_score=0.3, use_cache=False)
        return "".join(item.text.strip() for item in items)

    def _accel_dialog_open(self, frame) -> bool:
        """误开的「动员令加速」弹窗（建筑升级中再点左边按钮就会弹）。"""
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("建筑详情") if uimap is not None else None
        element = page.find("anchor_accel_dialog") if page else None
        if element is None or frame is None:
            return False
        return uimap.match_element(frame.image, element) >= 0.90

    def _close_accel_dialog(self, window) -> Outcome:
        """只点右上角 X，绝不点「确认」。"""
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("建筑详情") if uimap is not None else None
        element = page.find("btn_accel_close") if page else None
        if element is None:
            self.note_error("没标定「动员令加速」弹窗的关闭按钮（校准中心 → 建筑详情 → btn_accel_close）")
            return Outcome(hold_s=30.0)
        if self.dry_run:
            self._set_state("出现了「动员令加速」弹窗（dry-run 不点关闭）")
            return Outcome(hold_s=30.0)
        width, height = window.size
        x, y = element.center(width, height)
        self.ctx.input.click(x, y)
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is not None and self._accel_dialog_open(after):
            self._set_state("「动员令加速」弹窗关不掉，这一轮不动")
            return Outcome(hold_s=30.0)
        self._set_state("关掉了误开的「动员令加速」弹窗（没有消耗动员令）")
        return Outcome(progress=True, hold_s=3.0)

    @staticmethod
    def _clean_label(label: str) -> str:
        import re

        return re.sub(r"[^\u4e00-\u9fff]", "", label or "")

    @classmethod
    def _is_upgrade_label(cls, label: str) -> bool:
        """只有确认写着「升级 / 建造」才点。

        宁可漏掉一次升级（下一秒还会再来），也不能把「加速」点下去——
        那会开「动员令加速」弹窗。只有必升建筑才允许加速（见 _accel_round）。
        """
        clean = cls._clean_label(label)
        if any(bad in clean for bad in ("加速", "强化", "在建造", "建造中", "已满")):
            return False
        # OCR 有时会在前面多认一个字（口升级），所以只看最后两个字
        return clean[-2:] in ("升级", "建造")

    @classmethod
    def _is_accel_label(cls, label: str) -> bool:
        return "加速" in cls._clean_label(label)

    def _detail_cost(self, frame) -> tuple[bool | None, str]:
        """读建筑详情资源行（需要/现有）：(够不够, 原文)。None = 没读到。

        真机踩过：资源不够时点「升级」会弹「资源不足」窗口；右上角 X 只能关
        这个窗口、退不出详情，于是每 11 秒重复点一次升级，永远出不来。
        现有不够时数字是红字（实测 0.46% vs 够 0%），红字和数字都用来判断。
        """
        import cv2
        import numpy as np

        from .expand import parse_cost

        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("建筑详情") if uimap is not None else None
        element = page.find("detail_cost") if page else None
        if element is None or frame is None:
            return None, ""
        x1, y1, x2, y2 = element.px(frame.width, frame.height)
        roi = frame.image[y1:y2, x1:x2]
        if roi.size == 0:
            return None, ""
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        red = cv2.inRange(hsv, (0, 140, 110), (8, 255, 255))
        red |= cv2.inRange(hsv, (172, 140, 110), (180, 255, 255))
        red_ratio = float(np.count_nonzero(red)) / float(red.size)
        big = cv2.resize(roi, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        items = self.ctx.ocr.read(big, min_score=0.3, use_cache=False)
        text = "".join(item.text.strip() for item in items)
        if red_ratio >= 0.002:
            # 「现有」是红字 = 不够（数字 OCR 可能有误，红字兜底）
            return False, text
        parsed = parse_cost(text)
        if parsed is None:
            return None, text
        need, have = parsed
        return have >= need, text

    def _bright_dialog(self, frame) -> bool:
        """详情上方有没有弹出白底提示框（「资源不足」这类）。

        真机：白条标题区亮度 ~143，正常详情页 ≤42。点完升级如果出现它，
        说明升级没开始（资源不足），不能再当成"已点升级"。
        """
        import cv2

        if frame is None:
            return False
        h, w = frame.image.shape[:2]
        x0, y0 = int(0.30 * w), int(0.295 * h)
        x1, y1 = int(0.50 * w), int(0.330 * h)
        roi = frame.image[y0:y1, x0:x1]
        if roi.size == 0:
            return False
        value = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 2]
        return float(value.mean()) > 100.0

    def _detail_round(self, window, frame) -> Outcome:
        """建筑详情里按优先级做事：能升级就先升级，否则把强化点满。

        橙色像素分不出「升级」和「加速」：建筑一开始升级，左边那颗按钮就变成
        橙色的「加速」（点开会弹「动员令加速」，白耗动员令）。
        所以真点之前先 OCR 按钮上的字，只认「升级 / 建造 / 强化」。

        按钮位置不固定（信息面板行数一变就上下移动），按颜色动态找。
        """
        if not self._last_card:
            # 重启时可能正停在某个建筑详情上，这时候不知道是哪栋——
            # 不能闭着眼睛点「升级」（可能不是必升建筑），退回列表重新挑。
            self._set_state("不知道当前详情是哪栋建筑（重启时停在详情页），先退回建筑列表")
            self._leave_detail(window)
            return Outcome(hold_s=3.0)
        level_button = self._locate_button(frame, LEVEL_SEARCH, R_LEVEL)
        enhance_button = self._locate_button(frame, ENHANCE_SEARCH, R_ENHANCE)
        action = "level" if level_button else ("enhance" if enhance_button else "none")

        if action == "level":
            label = self._label_in_box(frame, level_button[0])
            if self._is_accel_label(label):
                # 建筑正在建造，左边按钮变成「加速」
                return self._accel_round(window, frame)
            if not self._is_upgrade_label(label):
                self._skip_card(self._last_card or "", self.level_wait_s)
                self._set_state(
                    f"「{self._last_card or '?'}」左边按钮是「{label or '读不出'}」，不是升级，换下一个"
                )
                self._leave_detail(window)
                return Outcome(hold_s=5.0)
            affordable, cost_text = self._detail_cost(frame)
            if affordable is False:
                self._skip_card(self._last_card or "", self.level_wait_s)
                self._set_state(
                    f"「{self._last_card or '?'}」资源不够（{cost_text or '现有是红字'}），"
                    "先不点升级，换下一个"
                )
                self._leave_detail(window)
                return Outcome(hold_s=5.0)
            if self.dry_run:
                self._set_state(
                    f"「{self._last_card or '?'}」可以升级（按钮 {level_button[0]}），dry-run 不点"
                )
                return Outcome()
            self.ctx.input.click(*level_button[1])
            time.sleep(1.6)
            after = self.ctx.capturer.grab(window)
            still = self._locate_button(after, LEVEL_SEARCH, R_LEVEL) if after is not None else None
            dialog = self._bright_dialog(after)
            stuck = still is not None and self._is_upgrade_label(self._label_in_box(after, still[0]))
            if dialog or stuck:
                # 点了没反应 = 弹了「资源不足」：X 先关弹窗、再点一次才退详情
                self._skip_card(self._last_card or "", self.level_wait_s)
                self._leave_detail(window)
                if dialog:
                    self._leave_detail(window)
                self._set_state(
                    f"「{self._last_card or '?'}」点了升级没反应（资源不足？），先跳过它"
                )
                return Outcome(hold_s=5.0)
            self._level_count += 1
            self._idle_streak = 0
            self._queue_free = False
            self._bump_queue()
            accel_note = self._accel_after_upgrade(window)
            self._set_state(
                f"已点「升级」：{self._last_card or '?'}{accel_note}（累计 {self._level_count} 次）"
            )
            # 升级是长计时：先退回列表去点别的建筑，这个建筑过 level_wait_s 再回来
            self._skip_card(self._last_card or "", self.level_wait_s)
            self._leave_detail(window)
            return Outcome(progress=True)

        if action == "enhance":
            label = self._label_in_box(frame, enhance_button[0])
            if "强化" not in label:
                self._set_state(
                    f"「{self._last_card or '?'}」底部按钮是「{label or '读不出'}」，不是强化，换下一个"
                )
                return self._give_up_card(window)
            if self.dry_run:
                self._set_state(
                    f"「{self._last_card or '?'}」可以强化（按钮 {enhance_button[0]}），dry-run 不点"
                )
                return Outcome()
            clicks = 0
            for _ in range(max(1, self.enhance_max_per_cycle)):
                found = self._locate_button(frame, ENHANCE_SEARCH, R_ENHANCE)
                if found is None:
                    break
                if "强化" not in self._label_in_box(frame, found[0]):
                    break
                self.ctx.input.click(*found[1])
                clicks += 1
                self._settle("enhance")
                frame = self.ctx.capturer.grab(window) or frame
            if clicks:
                self._enhance_count += clicks
                self._idle_streak = 0
                self._set_state(f"已点「强化」{clicks} 次（本次运行累计 {self._enhance_count}）")
                return Outcome(progress=True)
            return self._give_up_card(window)

        return self._give_up_card(window)

    # ---------------- 加速（只给必升建筑用） ----------------
    def _must_build_names(self) -> list[str]:
        if self.expander is None:
            return []
        return [name for name in self.expander.missing if name]

    def _may_accel(self, name: str) -> bool:
        """只有扩建面板「扩建条件」里列出的必升建筑，才允许烧动员令加速。"""
        if not self.accel_must_build or not name:
            return False
        return any(names_match(need, name) for need in self._must_build_names())

    def _accel_rate_ok(self) -> bool:
        cutoff = time.time() - 3600
        self._accel_clicks = [t for t in self._accel_clicks if t > cutoff]
        return len(self._accel_clicks) < self.accel_max_per_hour

    def _set_queue(self, queue: tuple[int, int] | None) -> None:
        """记录队列读数（同时刷新时间戳）。"""
        if queue is not None:
            self._queue = queue
            self._queue_at = time.time()

    def _known_queue(self) -> tuple[int, int] | None:
        """还没过期的队列读数；过期就当没读到（宁可保守只点必升）。"""
        if self._queue is None:
            return None
        if time.time() - self._queue_at > self.queue_ttl_s:
            return None
        return self._queue

    def _bump_queue(self) -> None:
        """本节点了一次升级：本地的队列占用 +1（总数不变，回主界面会再校准）。"""
        if self._queue is not None and self._queue[0] < self._queue[1]:
            self._queue = (self._queue[0] + 1, self._queue[1])
            self._queue_at = time.time()

    def _accel_after_upgrade(self, window) -> str:
        """必升建筑刚点完「升级」：等左边按钮变「加速」就当场烧动员令。

        返回给日志用的后缀；不是必升 / 已达加速上限 / 按钮没变，返回空串，
        交给后面的常规流程（下次进详情看到「加速」也会处理）。
        """
        if not self.accel_after_upgrade:
            return ""
        name = self._last_card or ""
        if not self._may_accel(name) or not self._accel_rate_ok():
            return ""
        time.sleep(self.enhance_settle_s)
        after = self.ctx.capturer.grab(window)
        if after is None:
            return ""
        button = self._locate_button(after, LEVEL_SEARCH, R_LEVEL)
        if button is None or not self._is_accel_label(self._label_in_box(after, button[0])):
            return ""
        before = len(self._accel_clicks)
        self._accel_round(window, after)
        return "；已用动员令加速" if len(self._accel_clicks) > before else ""

    def _accel_round(self, window, frame) -> Outcome:
        """建筑在建造中（左边按钮是「加速」）：必升建筑才点，点了要确认。"""
        name = self._last_card or "?"
        if not self._may_accel(name):
            self._skip_card(name, self.level_wait_s)
            self._leave_detail(window)
            self._set_state(f"「{name}」在建造中（不是必升建筑），不用加速，换下一个")
            return Outcome(hold_s=5.0)
        if not self._accel_rate_ok():
            self._skip_card(name, self.level_wait_s)
            self._leave_detail(window)
            self._set_state(f"加速已达每小时 {self.accel_max_per_hour} 次上限，「{name}」先等")
            return Outcome(hold_s=10.0)
        if self.dry_run:
            self._set_state(f"「{name}」是必升建筑，会点「加速」（dry-run 不点）")
            return Outcome()
        button = self._locate_button(frame, LEVEL_SEARCH, R_LEVEL)
        if button is None:
            self.note_error("建筑详情里找不到橙色「加速」按钮")
            return Outcome(hold_s=5.0)
        self.ctx.input.click(*button[1])
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is None or not self._accel_dialog_open(after):
            self._set_state("点了「加速」但没弹「动员令加速」窗口，先退避")
            return Outcome(hold_s=10.0)
        return self._confirm_accel(window)

    def _confirm_accel(self, window) -> Outcome:
        """弹窗里只点底部橙色「确认」（按默认最大可用动员令）。"""
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("建筑详情") if uimap is not None else None
        element = page.find("btn_accel_confirm") if page else None
        if element is None:
            self.note_error("没标定「动员令加速」的确认按钮（btn_accel_confirm）")
            return self._close_accel_dialog(window)
        width, height = window.size
        x, y = element.center(width, height)
        self.ctx.input.click(x, y)
        self._accel_clicks.append(time.time())
        self._queue_free = False
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is not None and self._accel_dialog_open(after):
            self._close_accel_dialog(window)
            self._skip_card(self._last_card or "", self.level_wait_s)
            self._set_state("加速确认后窗口没关（可能动员令不够），先跳过这个建筑")
            return Outcome(hold_s=10.0)
        self._set_state(f"已用动员令加速「{self._last_card or '?'}」")
        return Outcome(progress=True, hold_s=5.0)

    def _give_up_card(self, window) -> Outcome:
        name = self._last_card or "?"
        # 「没有可点的按钮」多半是资源不够 / 队列刚被占：短退避，金属一到就回来
        self._skip_card(name, self.resource_retry_s)
        self._idle_streak += 1
        self._leave_detail(window)
        if self._idle_streak >= max(1, self.enhance_idle_buildings):
            self._idle_streak = 0
            self._set_state(
                f"连续 {self.enhance_idle_buildings} 个建筑都没有可点的按钮（升级中/满级/没资源），"
                f"歇 {self.enhance_wait_s:.0f} 秒"
            )
            return Outcome(hold_s=self.enhance_wait_s, deliberate_wait=True)
        self._set_state(f"「{name}」现在没有可点的按钮（升级计时中/满级/没资源），换下一个")
        return Outcome(hold_s=5.0)

    # ---------------- 队列满：回主界面盯队列 ----------------
    def _watch_queue(self, window, frame, reason: str) -> Outcome:
        """队列满：回基地主界面，每 queue_poll_s 秒看一眼队列，有空位再回建设页。

        用户要求：队列满了就回主界面，每 5 秒看队列；有一个空闲就回升级界面。
        主界面底部「基地建设」页签下面就是「1/2」这个计数。
        """
        self._queue_watch = True
        self._queue_free = False
        self._queue_unknown = 0
        if self._view is View.BASE_MAIN:
            self._set_state(f"{reason}；在主界面每 {self.queue_poll_s:.0f} 秒看一次队列")
            return self._poll_queue(window, frame)
        self._set_state(f"{reason}；先回基地主界面盯着队列")
        return self._back_to_overview(window, frame)

    def _back_to_overview(self, window, frame) -> Outcome:
        """建设页 / 建筑详情 → 点右上角 X 退回基地主界面。

        X 是「退一层」：详情开着先关详情，再点一次才离开建设页，
        所以每次只点一下，下一轮再看自己在哪。
        """
        if self.dry_run:
            self._set_state("队列满（dry-run 不回主界面）")
            return Outcome(hold_s=self.queue_poll_s)
        uimap = getattr(self.ctx, "uimap", None)
        page = uimap.page("基地建设") if uimap is not None else None
        element = page.find("back") if page else None
        if element is not None:
            width, height = window.size
            point = element.center(width, height)
        else:
            point = self.region_center(R_COLLAPSE, *window.size)
        if point is None:
            self.note_error("没标定建设页右上角返回（校准中心 → 基地建设 → back）")
            return Outcome(hold_s=self.queue_poll_s)
        self.ctx.input.click(*point)
        self._settle()
        after = self.ctx.capturer.grab(window)
        view = self._detect_view(after)[0] if after is not None else View.OTHER
        if view is View.BASE_MAIN:
            self._set_state(f"已回基地主界面，每 {self.queue_poll_s:.0f} 秒看一次队列")
            return self._poll_queue(window, after)
        if view is View.DETAIL:
            self._set_state("先关掉建筑详情，再回主界面看队列")
        return Outcome(hold_s=self.queue_poll_s)

    def _poll_queue(self, window, frame) -> Outcome:
        queue = self._read_queue(frame, page="基地主界面")
        if queue is None:
            self._queue_unknown += 1
        else:
            self._queue_unknown = 0
            self._set_queue(queue)
        going = queue_watch_step(self._known_queue(), self._queue_unknown)
        if going == "back_to_build":
            if queue is None:
                self._set_state("主界面读不出队列计数，回建设页直接看")
            else:
                self._queue_free = True
                self._set_state(f"队列空出（{queue[0]}/{queue[1]}），回建设页继续升级")
            self._queue_watch = False
            return self._back_to_build(window, frame)
        self._set_state(f"队列已满（{self._queue_text()}），{self.queue_poll_s:.0f} 秒后再看")
        return Outcome(hold_s=self.queue_poll_s)

    def _back_to_build(self, window, frame) -> Outcome:
        """回建设页：点底部「基地建设」页签。"""
        if self.dry_run:
            self._set_state("队列空出（dry-run 不回建设页）")
            return Outcome()
        point = self.region_center(R_TAB, *window.size)
        if point is None:
            self.note_error("未校准 btn_base_tab")
            return Outcome(hold_s=self.queue_poll_s)
        self.ctx.input.click(*point)
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is not None and self.ctx.pages.detect(after).kind is PageKind.BASE_BUILD:
            self._set_state("已回建设页，接着升级")
            return Outcome(progress=True, hold_s=1.0)
        self._set_state("点了「基地建设」页签但没进建设页，马上再试")
        return Outcome(hold_s=2.0)

    def _leave_detail(self, window) -> bool:
        center = self.region_center(R_COLLAPSE, *window.size)
        if center is None:
            self.note_error("未校准 btn_collapse")
            return False
        self.ctx.input.click(*center)
        self._settle()
        after = self.ctx.capturer.grab(window)
        if after is None:
            return False
        return self._detect_view(after)[0] in (View.LIST_NO_ONEKEY, View.BUILD_LIST)

    # ---------------- 开面板 + 提交 ----------------
    def _open_and_submit(self, window, frame) -> Outcome:
        if self.dry_run:
            self._set_state("基地建设页，一键升级可点（dry-run 不点）")
            self.log.info("[dry-run] 本该点「一键升级」")
            return Outcome()

        submitted = 0
        for _ in range(max(1, self.max_per_cycle)):
            if not self._try_open(window):
                return self._explain_open_failure(window, frame)
            panel = self.ctx.capturer.grab(window)
            if panel is None:
                break
            if not self._handle_panel(panel):
                break
            submitted += 1
            self._settle()

        if submitted:
            self._set_state(f"本轮已提交 {submitted} 次升级")
            return Outcome(progress=True)
        return Outcome()

    def _try_open(self, window) -> bool:
        """点「一键升级」并确认面板真的开了。"""
        center = self.region_center(R_ONEKEY, *window.size)
        if center is None:
            self.note_error("未校准 btn_onekey（先运行 uv run ilafk calibrate）")
            return False
        for attempt in range(2):
            self.ctx.input.click(*center)
            self._settle()
            frame = self.ctx.capturer.grab(window)
            if frame is not None and self._panel_visible(frame):
                return True
            self.log.debug("一键升级第 %d 次没打开面板", attempt + 1)
        return False

    def _explain_open_failure(self, window, frame) -> Outcome:
        """面板没开：分清是队列满、视图被切走，还是真没反应。"""
        after = self.ctx.capturer.grab(window) or frame
        queue = self._read_queue(after, page="基地主界面")
        if queue_is_full(queue):
            self._set_queue(queue)
            return self._watch_queue(window, after, f"面板没开：队列已满（{self._queue_text()}）")

        view, kind = self._detect_view(after)
        if view is not View.BUILD_LIST:
            self._set_state(f"面板没开：画面变成了「{view.value}/{kind.value}」，下一轮重来")
            return Outcome()

        self._snapshot(after, "onekey_no_effect")
        self._set_state("一键升级点不开，也看不出原因（已存失败截图），退避重试")
        return Outcome()

    # ---------------- 面板内 ----------------
    def _handle_panel(self, frame) -> bool:
        """返回 True 表示成功提交了一次升级。"""
        if not self._base_first_checked(frame):
            center = self.region_center("chk_base_first", frame.width, frame.height)
            if center is None or self.dry_run:
                self._set_state("面板已开，但没勾「基地升级优先」")
                return False
            self.ctx.input.click(*center)
            self._settle()
            frame = self.ctx.capturer.grab(self.ctx.window()) or frame

        ratio = self._orange_ratio(frame)
        if ratio < 0.05:
            self._set_state(f"升级按钮灰了（橙色 {ratio:.0%}），队列满或资源不足")
            self._close_panel()
            return False

        if not self._rate_ok():
            self._set_state("已达每小时上限，关面板等下一轮")
            self._close_panel()
            return False

        if self.dry_run:
            self._set_state(f"面板可升级（橙色 {ratio:.0%}），dry-run 不点")
            self._close_panel()
            return False

        center = self.region_center("btn_upgrade", frame.width, frame.height)
        if center is None:
            self.note_error("未校准 btn_upgrade")
            return False
        self.ctx.input.click(*center)
        self._clicks.append(time.time())
        self._settle()

        after = self.ctx.capturer.grab(self.ctx.window())
        if after is not None and self._panel_visible(after):
            # 面板还开着：要么还有队列位，要么这一下没生效，都先关掉
            if self._orange_ratio(after) < 0.05:
                self._set_state("点击后升级按钮变灰：队列已满")
                self._close_panel()
                return False
            self._close_panel()
            self.log.info("已点击升级，面板仍开着，已收起")
            return True

        self.log.info("已点击升级，面板自动关闭")
        self._panel_open = False
        return True

    # ---------------- 关闭 ----------------
    def _close_panel(self) -> None:
        """只用面板右上 X 关闭；绝不按 Esc（Esc 会弹退出确认）。"""
        window = self.ctx.window()
        if window is None:
            return
        center = self.region_center("btn_panel_close", *window.size)
        if center is None:
            return
        self.ctx.input.click(*center)
        self._settle()
        after = self.ctx.capturer.grab(window)
        self._panel_open = bool(after is not None and self._panel_visible(after))

    # ---------------- 队列 ----------------
    def _read_queue(self, frame, page: str | None = None) -> tuple[int, int] | None:
        """读建造队列计数。区域没标定或 OCR 不认就返回 None（= 未知）。

        「1/2」「2/2」只在基地主界面底部「基地建设」页签下面显示；
        建设页同一位置是港区计数（1/4），所以只有明确在主界面（page 传了
        「基地主界面」）才读 ui_map 里的 text_queue_counter。
        """
        if frame is None:
            return None
        uimap = getattr(self.ctx, "uimap", None)
        if uimap is not None and page:
            ui_page = uimap.page(page)
            element = ui_page.find("text_queue_counter") if ui_page else None
            if element is not None:
                texts, _ok = uimap.read_text(frame, element, self.ctx.ocr, min_score=0.25)
                for text in texts:
                    parsed = parse_queue_text(text)
                    if parsed is not None:
                        return parsed
        box = self.region_px(R_QUEUE, frame.width, frame.height)
        if box is None:
            return None
        x1, y1, x2, y2 = box
        roi = frame.image[y1:y2, x1:x2]
        if roi.size == 0:
            return None
        import cv2

        big = cv2.resize(roi, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
        for item in self.ctx.ocr.read(big, min_score=0.3):
            parsed = parse_queue_text(item.text)
            if parsed is not None:
                return parsed
        return None

    def _queue_text(self) -> str:
        if self._queue is None:
            return "队列未知"
        return f"队列 {self._queue[0]}/{self._queue[1]}"

    # ---------------- 判定 ----------------
    def _base_first_checked(self, frame) -> bool:
        box = self.region_px("chk_base_first", frame.width, frame.height)
        if box is None:
            return True
        x1, y1, x2, y2 = box
        return self._ratio(frame.image[y1:y2, x1:x2]) >= 0.10

    def _orange_ratio(self, frame) -> float:
        box = self.region_px("btn_upgrade", frame.width, frame.height)
        if box is None:
            return 0.0
        x1, y1, x2, y2 = box
        return self._ratio(frame.image[y1:y2, x1:x2])

    @staticmethod
    def _ratio(roi) -> float:
        import cv2
        import numpy as np

        if roi.size == 0:
            return 0.0
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array(ORANGE_LO, np.uint8), np.array(ORANGE_HI, np.uint8))
        return float(np.count_nonzero(mask)) / float(mask.size)

    def _rate_ok(self) -> bool:
        cutoff = time.time() - 3600
        self._clicks = [t for t in self._clicks if t > cutoff]
        return len(self._clicks) < self.max_per_hour

    # ---------------- 失败取证 ----------------
    def _snapshot(self, frame, tag: str) -> None:
        """存一张现场图，方便无人值守后回看"当时到底是什么画面"。"""
        if not self.fail_snapshot or frame is None:
            return
        now = time.monotonic()
        if now - self._last_snapshot < self.snapshot_cooldown_s:
            return
        self._last_snapshot = now
        path = REPORT_DIR / time.strftime(f"fail_{tag}_%Y%m%d_%H%M%S.png")
        try:
            save_png(path, frame.image)
            self.log.warning("失败截图已保存: %s", path.name)
        except Exception as exc:  # pragma: no cover - 磁盘问题才走到
            self.log.debug("失败截图保存失败: %s", exc)

    # ---------------- 状态 ----------------
    def _settle(self, kind: str = "action") -> None:
        """点完之后等动画走完再判页面。

        实测 1.3~1.6 秒经常还在转场，会把「已进入详情」误判成「没进去」；
        页面级动作统一等 3 秒，连点强化只要按钮状态稳定，等 1.2 秒。
        """
        delay = self.enhance_settle_s if kind == "enhance" else self.action_settle_s
        if delay > 0:
            time.sleep(delay)

    def _set_state(self, text: str) -> None:
        """状态变化时写一条日志，方便无人值守时回看发生了什么。"""
        if text != getattr(self, "_last_state", None):
            self.log.info(text)
        self._last_state = text

    def status(self) -> str:
        mode = "dry-run" if self.dry_run else "执行"
        left = max(0, self.max_per_hour - len(self._clicks))
        extra = ""
        if self._level_count or self._enhance_count:
            extra = f"，升级 {self._level_count} 次 / 强化 {self._enhance_count} 次"
        expand = f" | 扩建 {self._expand_state}" if self.expander is not None and self._expand_state else ""
        return (
            f"升本[{mode}/{self._queue_text()}]: {self._last_state}{expand}"
            f" | 下次 {self.ticker.next_in():.0f}s，本小时还剩 {left}/{self.max_per_hour}{extra}"
        )
