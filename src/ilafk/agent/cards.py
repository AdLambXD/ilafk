"""选卡：这一轮该升哪栋建筑。

决策错一次就是点错一栋楼，所以这里全是纯函数：吃数据、吐决定，
不点击、不等待、不读文件、不认识页面长什么样（00-conventions §5）。

优先级（tier 越小越先）：
    tier 0  build_order 里写了 must_level 的必升（先），其次扩建面板读到的必升（保底）
    tier 1  build_order 里写了 priority_level 的（到等级之前），与 mode = "priority" 同档
    tier 2  mode = "normal"，按 build_order 顺序；名单外建筑排在最后（仅 allow_unknown）

必升有两个来源，都要到"需要的等级"为止：
  - 配置里写的 `must_level`：你自己写进 build_order 的那条，是主途径；
  - 扩建面板读到的条件：`MustBuild`，只在配置没写/写得不够时兜底。
到了 must_level / priority_level 之后，这一条自动回到它自己的 mode 与 target_level，
也就是照路线图的默认规则继续（target_level 到了就不再点）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

log = logging.getLogger(__name__)

MODE_PRIORITY = "priority"
MODE_NORMAL = "normal"
MODE_NEVER = "never"

# 卡片等级读不出、满级也不知道时的目标等级占位：0 = 不知道上限，按"未到顶"处理。
# 与旧实现的 targets 语义一致（0 = 不限），不给一个编造的满级数字。
UNKNOWN_LEVEL = 0

# 卡片区覆盖底部整条，会读到按钮文字（真机踩过：把「参与寻宝加速基地升级」
# 「装备生效中」当建筑点了一下）。这些永远不是建筑，连 allow_unknown 也不许点。
JUNK_CARD_WORDS = (
    "任务",
    "装备生效",
    "寻宝",
    "加速",
    "领取",
    "前往",
    "一键",
    "建造队列",
    # 详情页的按钮文字也会被卡片区 OCR 读到（详情面板盖在建设页上时卡片框和
    # `btn_enhance` 框重叠），`allow_unknown` 下这些词绝不能当成建筑名去点。
    "强化",
    "升级",
    "返回",
    "关闭",
    "建造中",
)

# 结尾这些字符是罗马数字 1 的常见读法；数字 2/3 是不同建筑，不能抹掉。
_ROMAN_ONE_TAIL = frozenset({"I", "Ⅰ", "ⅰ", "l"})
_SPACE_RE = re.compile(r"\s+")

# 必升清单（扩建条件）的保鲜期：升完一栋，条件就会变。超过一天的那份只当参考，
# 原因里要写明"几小时前读到的"；超过两天直接不再排 tier 0，宁可去看一次面板。
MUST_STALE_S = 24 * 3600.0
MUST_DROP_S = 48 * 3600.0


@dataclass(frozen=True)
class Card:
    """底部卡片栏里的一张建筑卡片；cur/total 读不出时为 None（不是 0）。"""

    name: str
    cur: int | None = None
    total: int | None = None
    cx: int = 0
    cy: int = 0
    # 卡片上读到的升级倒计时（秒）。有值就说明这栋楼正在升级，点进去只有「加速」；
    # None = 没有倒计时或没读到（不能因为读不到就当成"在升级"）。
    remaining_s: int | None = None


@dataclass(frozen=True)
class Target:
    """路线图里的一条：升到几级、什么优先级、要不要点强化。

    `must_level` = 扩建要的等级（必升）：卡片没到这个等级之前，这条按 tier 0
    排在最前面，哪怕它是 normal/never 也先升它（扩建卡住会挡住后面所有建筑）。
    `priority_level` = 你自己想优先到的等级：没到之前按 tier 1 排（与
    `mode = "priority"` 同档），到了之后回到自己的 `mode` 与 `target_level`。
    两个都不写就是普通条目。
    """

    name: str
    target_level: int | None = None
    mode: str = MODE_NORMAL
    enhance: bool = True
    priority_level: int | None = None
    must_level: int | None = None


@dataclass(frozen=True)
class MustBuild:
    """扩建条件里的一栋必升建筑；cur 是面板读到的当前等级，读不出为 None。

    `age_s` 只在“清单是从 state.json 捞回来的”时有值：多久以前读到的。它不改判定，
    只为了让日志/原因能说清“这条要求是几小时前的”，人工排查时才看得懂。
    """

    name: str
    required: int
    cur: int | None = None
    age_s: float | None = None


@dataclass(frozen=True)
class Profile:
    """一个方案：路线图 + 名单外是否放行（默认一律不放）。"""

    order: tuple[Target, ...] = ()
    allow_unknown: bool = False


@dataclass(frozen=True)
class AccelPolicy:
    """动员令加速的开关（`config/app.toml` 的 `[engine.accelerate]`）。

    `must_only` = 只有必升建筑才许加速。默认开着：动员令是消耗品，
    普通建筑不值得，必升建筑卡着会挡住扩建。
    """

    enabled: bool = True
    must_only: bool = True


@dataclass(frozen=True)
class Decision:
    """这一轮的决定。target_level = 0 表示不知道上限，按未到顶处理。"""

    card: Card
    target_level: int
    enhance: bool
    tier: int
    reason: str


def normal_name(name: str) -> str:
    """建筑名归一化：去空白，结尾的罗马数字 I/Ⅰ/ⅰ/l 当成 1。

    卡片 OCR 常常只读到「主力舰生产线」，「主力舰生产线I」要靠归一化才对得上；
    但 2/3 是两个不同建筑，抹掉就会升错楼。
    """
    text = _SPACE_RE.sub("", name or "")
    if text and text[-1] in _ROMAN_ONE_TAIL:
        text = text[:-1] + "1"
    return text


def names_match(a: str, b: str) -> bool:
    """两个名字是不是同一栋：先精确，再允许"只差一个字"的包含。

    包含还要卡长度差 ≤ 1，是因为「居住区」被「小型居住区」整个包含：
    若只判包含，路线图里的「小型居住区」会把卡片「居住区」吃掉，升错建筑。
    """
    left, right = normal_name(a), normal_name(b)
    if not left or not right:
        return False
    if left == right:
        return True
    if left in right or right in left:
        return abs(len(left) - len(right)) <= 1
    return False


def resolve_name(name: str, known: Sequence[str]) -> str | None:
    """把卡片名对到已知建筑名：先全局精确，再全局差一字。

    两轮分开是为了让「军事港口2」这类名字先吃到精确匹配，
    而不是被顺序更靠前的「军事港口I」用包含规则抢走。
    """
    text = normal_name(name)
    if not text:
        return None
    for candidate in known:
        if normal_name(candidate) == text:
            return candidate
    for candidate in known:
        if names_match(candidate, text):
            return candidate
    return None


def select_card(
    profile: Profile,
    cards: Sequence[Card],
    must_build: Sequence[MustBuild] = (),
    done: Iterable[str] = frozenset(),
    cooldown: Mapping[str, float] | None = None,
    now: float = 0.0,
) -> Decision | None:
    """这一轮该点哪张卡片；一张都不该点就返回 None（宁可不动，绝不瞎点）。

    done 的 key 是 "名字@目标等级"：配置改了等级，key 自然失效，不用清理；
    cooldown 是"这栋楼点到时间点之前别再点"（刚点过 / 建造中）。
    """
    done_keys = frozenset(done)
    cooling = cooldown or {}
    order, must = tuple(profile.order), tuple(must_build)
    pairs = tuple((card, resolve_name(card.name, _known_names(order, must))) for card in cards)

    # 配置里的必升（must_level）：扩建要的等级，排在最前面
    for target in order:
        if target.must_level is None:
            continue
        decision = _pick_level(target, target.must_level, pairs, done_keys, cooling, now, 0, "必升")
        if decision is not None:
            return decision

    # 扩建面板读到的必升：配置里没写/写得不够时的保底
    for item in must:
        decision = _pick_must(item, pairs, order, done_keys, cooling, now)
        if decision is not None:
            return decision

    # 优先档：配置里的 priority_level（到等级之前）与 mode = "priority" 一起排，
    # 顺序仍按 build_order；到了 priority_level 就交给这条自己的 mode 决定下一步。
    for target in order:
        if _mode_of(target) == MODE_NEVER:
            continue  # 用户明确说过这栋别点，优先也不越过它
        if target.priority_level is not None:
            decision = _pick_level(
                target, target.priority_level, pairs, done_keys, cooling, now, 1, "优先建筑"
            )
            if decision is not None:
                return decision
        if _mode_of(target) == MODE_PRIORITY:
            decision = _pick_target(target, pairs, done_keys, cooling, now, 1)
            if decision is not None:
                return decision

    for target in order:
        if _mode_of(target) != MODE_NORMAL:
            continue
        decision = _pick_target(target, pairs, done_keys, cooling, now, 2)
        if decision is not None:
            return decision

    if profile.allow_unknown:
        return _pick_unknown(pairs, done_keys, cooling, now)
    return None


def _mode_of(target: Target) -> str:
    """读 mode；写错字按 normal 处理（配置错误不该让整轮决策抛异常）。"""
    mode = (target.mode or MODE_NORMAL).strip().lower()
    if mode in (MODE_PRIORITY, MODE_NORMAL, MODE_NEVER):
        return mode
    log.warning("目标 %s 的 mode=%r 不认识，按 normal 处理", target.name, target.mode)
    return MODE_NORMAL


def _known_names(order: Sequence[Target], must: Sequence[MustBuild]) -> tuple[str, ...]:
    """已知建筑名表（路线图 + 必升清单）：名单外的卡片默认永远不许点。"""
    names: list[str] = []
    seen: set[str] = set()
    for name in [target.name for target in order] + [item.name for item in must]:
        key = normal_name(name)
        if key and key not in seen:
            seen.add(key)
            names.append(name)
    return tuple(names)


def target_for(profile: Profile, name: str) -> Target | None:
    """这栋楼在路线图里的那一条（取 `enhance` 等设置用）；名单外返回 None。"""
    return _find_target(profile.order, name)


def _find_target(order: Sequence[Target], name: str) -> Target | None:
    """这栋必升建筑在路线图里的那一条（拿来取 enhance 与判断有无冲突）。"""
    resolved = resolve_name(name, [target.name for target in order])
    if resolved is None:
        return None
    for target in order:
        if normal_name(target.name) == normal_name(resolved):
            return target
    return None


def _want_level(target_level: int | None, card: Card) -> tuple[int, list[str]]:
    """对齐到这张卡片能接受的目标等级，并记下"夹住"的说明。

    target_level 缺省 = 满级；满级也读不出 = 不知道上限（按未到顶，绝不提前判到顶）；
    目标比满级还大 = 夹到满级（配置写错，写明原因）。
    """
    if target_level is None or target_level <= 0:
        return (card.total if card.total is not None else UNKNOWN_LEVEL), []
    if card.total is not None and target_level > card.total:
        return card.total, [f"目标超过满级，已夹住：{target_level} → {card.total}"]
    return target_level, []


def _reached(card: Card, want: int) -> bool:
    """到顶判定：等级读不出时不判到顶，宁可进详情看一眼也不越过目标（§5 ①②）。"""
    if want == UNKNOWN_LEVEL or card.cur is None:
        return False
    return card.cur >= want


def _upgrading(card: Card) -> bool:
    """这栋楼正在升级吗（卡片上读到倒计时）。

    读到倒计时就跳过：详情页的按钮这时是「加速」，点进去只会白跑一趟再退出来。
    读不出时间（None）不算在升级——不能因为 OCR 没读清就把能升的楼全跳过。
    """
    return card.remaining_s is not None and card.remaining_s > 0


def _remaining_text(seconds: int) -> str:
    """`3583` → `59 分 43 秒`；只用于日志/原因，不参与判定。"""
    if seconds >= 3600:
        return f"{seconds // 3600} 小时 {seconds % 3600 // 60} 分"
    if seconds >= 60:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds} 秒"


def _skip_upgrading(card: Card) -> bool:
    """在选卡循环里用：正在升级就记一条 debug 并返回 True（调用方 continue）。"""
    if not _upgrading(card):
        return False
    log.debug("跳过「%s」：升级中（还剩 %s）", card.name, _remaining_text(card.remaining_s or 0))
    return True


def _is_done(done: frozenset[str], names: Iterable[str], levels: Iterable[int | None]) -> bool:
    """done 里的 "名字@目标等级" 命中了吗（名字和等级各给几个候选写法）。"""
    keys = {
        f"{name}@{level}"
        for name in names
        for level in levels
        if level is not None and level != UNKNOWN_LEVEL
    }
    return bool(keys & done)


def _cooling(cooldown: Mapping[str, float], names: Iterable[str], now: float) -> bool:
    """这栋楼在冷却里吗；名字按归一化后匹配，卡片少读一个 I 也算同一栋。"""
    for key, until in cooldown.items():
        if until is None or until <= now:
            continue
        if any(names_match(key, name) for name in names):
            return True
    return False


def _level_text(level: int) -> str:
    return "（上限未知）" if level == UNKNOWN_LEVEL else f"{level} 级"


def _pick_target(
    target: Target,
    pairs: Sequence[tuple[Card, str | None]],
    done: frozenset[str],
    cooldown: Mapping[str, float],
    now: float,
    tier: int,
) -> Decision | None:
    """按这条 target 自己的 mode 与 target_level 找第一张能点的卡片。"""
    mode = _mode_of(target)
    if mode == MODE_NEVER:
        return None
    label = "优先级建筑" if mode == MODE_PRIORITY else "普通建筑"
    return _pick_level(target, target.target_level, pairs, done, cooldown, now, tier, label)


def _pick_level(
    target: Target,
    level: int | None,
    pairs: Sequence[tuple[Card, str | None]],
    done: frozenset[str],
    cooldown: Mapping[str, float],
    now: float,
    tier: int,
    label: str,
) -> Decision | None:
    """按指定等级找第一张能点的卡片（`level=None` = 一直升到满级）。

    必升与普通升级共用这一份判定，只差传进来的等级和写进原因的说法：
    必升传 `priority_level`，到等级之后普通那一轮会接着按 `target_level` 走。
    """
    wanted = normal_name(target.name)
    for card, resolved in pairs:
        if resolved is None or normal_name(resolved) != wanted:
            continue
        if _skip_upgrading(card):
            continue
        want, notes = _want_level(level, card)
        if _reached(card, want):
            continue
        if _is_done(done, (target.name, card.name), (level, want)):
            continue
        if _cooling(cooldown, (target.name, card.name), now):
            continue
        reason = "；".join([f"{label}「{target.name}」→ 目标 {_level_text(want)}", *notes])
        return Decision(card=card, target_level=want, enhance=target.enhance, tier=tier, reason=reason)
    return None


def _pick_must(
    item: MustBuild,
    pairs: Sequence[tuple[Card, str | None]],
    order: Sequence[Target],
    done: frozenset[str],
    cooldown: Mapping[str, float],
    now: float,
) -> Decision | None:
    """必升：扩建条件要的等级，哪怕撞上黑名单也照选（否则扩建永久卡死）。"""
    if item.age_s is not None and item.age_s > MUST_DROP_S:
        # 两天前的扩建条件：别再为它排 tier 0，让 `expand_base` 去读一次新的
        return None
    if item.cur is not None and item.cur >= item.required:
        return None  # 扩建面板自己说它到位了
    target = _find_target(order, item.name)
    for card, resolved in pairs:
        if not _same_building(item.name, card.name, resolved):
            continue
        if _skip_upgrading(card):
            continue
        want, notes = _want_level(item.required, card)
        if _reached(card, want):
            continue
        if _is_done(done, (item.name, card.name), (item.required, want)):
            continue
        if _cooling(cooldown, (item.name, card.name), now):
            continue
        if item.age_s is not None and item.age_s >= MUST_STALE_S:
            notes.append(f"来自 {item.age_s / 3600:.0f} 小时前读到的扩建条件")
        overrides = _override_notes(target, item)
        if overrides:
            log.warning("必升优先，覆盖路线图：%s（%s）", item.name, "；".join(overrides))
        reason = "；".join([f"必升「{item.name}」→ 目标 {_level_text(want)}", *notes, *overrides])
        enhance = target.enhance if target is not None else True
        return Decision(card=card, target_level=want, enhance=enhance, tier=0, reason=reason)
    return None


def _same_building(want: str, card_name: str, resolved: str | None) -> bool:
    if resolved is not None and normal_name(resolved) == normal_name(want):
        return True
    return names_match(want, card_name)


def _override_notes(target: Target | None, item: MustBuild) -> list[str]:
    """必升撞黑名单 / 撞已过的 target_level 时写进 reason 的原因。"""
    if target is None:
        return []
    if _mode_of(target) == MODE_NEVER:
        return [f"必升优先，覆盖黑名单/目标等级（{item.name} 被配成 never）"]
    if target.target_level is not None and item.required > target.target_level:
        return [f"必升优先，覆盖黑名单/目标等级（配置只到 {target.target_level} 级）"]
    return []


def _pick_unknown(
    pairs: Sequence[tuple[Card, str | None]],
    done: frozenset[str],
    cooldown: Mapping[str, float],
    now: float,
) -> Decision | None:
    """allow_unknown：名单外建筑按满级兜底成 tier 2，但横幅/按钮文字仍然不许点。"""
    for card, resolved in pairs:
        if resolved is not None or _is_junk(card.name):
            continue
        if _skip_upgrading(card):
            continue
        want, notes = _want_level(None, card)
        if _reached(card, want):
            continue
        if _is_done(done, (card.name,), (want,)):
            continue
        if _cooling(cooldown, (card.name,), now):
            continue
        reason = "；".join([f"名单外建筑「{card.name}」→ 目标 {_level_text(want)}", *notes])
        return Decision(card=card, target_level=want, enhance=True, tier=2, reason=reason)
    return None


def _is_junk(name: str) -> bool:
    """卡片文字像不像按钮/横幅（不是建筑）。"""
    text = _SPACE_RE.sub("", name or "")
    return not text or any(word in text for word in JUNK_CARD_WORDS)
