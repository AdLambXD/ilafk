"""主循环：观测 → 决策 → 一步动作 → 记账 → 排下次（规范 §2）。

一轮只做一件事，做完这一件事就回给调用方（`tick()` 立刻返回），
由 `app` 的 50ms 循环继续跑。这样暂停、急停、HUD 都不会被"这一轮还没完"卡住。

三条硬规矩，都在 `tick()` 里落实：

1. **动作后不假设结果**：下一轮重新抓帧观测，页面以画面为准。
2. **失败不是停摆**：动作没成 / 读数崩了都只记 `last_error`，下一轮照常决策，
   该退避由 `agent.goals` 的 `error_backoff` 管，绝不像旧代码那样 `stop()`。
3. **同一个动作在最近几轮里反复出现就退避**：这是防"死循环狂点"的最后一根保险丝。
   按窗口计数，而不是"只看上一轮"——"点卡片 → 详情 → 退回卡片 → 又点卡片"这种
   两个动作来回切的循环，只看上一轮永远数不到 5 次。

每轮写一行 `journal.jsonl`（规范 §10）：在哪个页、为什么选这个目标、下次什么时候醒。
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..core.state import StateStore
from ..exec.executor import Executor
from ..ui.observation import Observation
from .cards import AccelPolicy, MustBuild, Profile
from .engine import Step, WorldState, apply_step, merge, next_step
from .state import QUEUE_TTL_S

log = logging.getLogger(__name__)

JOURNAL_NAME = "journal.jsonl"

# 动作做完到下一次观测之间留一点时间：游戏界面要刷新
ACTION_GAP_S = 0.8
# 没有动作、也没有给等待时间时，最短隔多久再看一眼
MIN_GAP_S = 0.5
# 同一个动作在最近几轮里出现这么多次（超过 REPEAT_LIMIT），就判定卡住并退避
REPEAT_LIMIT = 5
# 记多少轮的动作指纹：够长才能看见"两个动作来回切"的循环
REPEAT_WINDOW = REPEAT_LIMIT * 4
# 卡住时的退避时长：给游戏/模板一点时间，也让自己别刷日志
STUCK_BACKOFF_S = 60.0
# 抓帧失败（窗口最小化、被全屏游戏挡住）后的重试间隔
GRAB_RETRY_S = 5.0

FailureHook = Callable[[Any, Observation, str], None]


class JsonlJournal:
    """往 `logs/journal.jsonl` 追加 JSON 行；写不进去也不许拖垮主循环。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, record: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:  # 磁盘满 / 权限：记一条日志就够
            log.warning("写 journal 失败：%s", exc)


class Loop:
    """一次一步的主循环；`tick()` 由 `app` 反复调用。"""

    def __init__(
        self,
        *,
        grab: Callable[[], Any],
        observer,
        executor: Executor,
        profile: Profile,
        journal=None,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
        dry_run: bool = False,
        on_failure: FailureHook | None = None,
        action_gap_s: float = ACTION_GAP_S,
        store: StateStore | None = None,
        initial: WorldState | None = None,
        accel: AccelPolicy | None = None,
    ) -> None:
        self.grab = grab
        self.observer = observer
        self.executor = executor
        self.profile = profile
        self.journal = journal
        self.clock = clock
        self.rng = rng or random.Random()
        self.dry_run = dry_run
        self.on_failure = on_failure
        self.action_gap_s = action_gap_s
        # 动员令加速的策略（`config/app.toml` 的 `[engine.accelerate]`）
        self.accel = accel or AccelPolicy()
        # 长期记忆：只存"重启后仍然有用"的少数事实（队列读数）。
        # `None` = 不落盘（单测/影子试跑），行为与以前完全一样。
        self.store = store

        self.state = initial or WorldState()
        self._restore_queue()
        self._restore_must()
        self.next_at = 0.0
        self.rounds = 0
        self.failures = 0
        self.last_step: Step | None = None
        self._recent: deque[tuple[str, str, str]] = deque(maxlen=REPEAT_WINDOW)

    # ---------------- 对外 ----------------
    def due(self, now: float | None = None) -> bool:
        """现在该不该跑一轮（`app` 用它决定要不要抓帧，省 CPU）。"""
        return (self.clock() if now is None else now) >= self.next_at

    def tick(self, now: float | None = None) -> Step | None:
        """跑一轮。返回这一步（`None` 表示还没到点，什么也没做）。"""
        now = self.clock() if now is None else now
        if now < self.next_at:
            return None

        frame = self.grab()
        if frame is None:
            log.warning("抓帧失败，%.0f 秒后重试", GRAB_RETRY_S)
            self.next_at = now + GRAB_RETRY_S
            return None

        obs = self.observer.observe(frame)
        before = self.state
        self.state = merge(self.state, obs, now=now)
        self._persist_queue(before, now)
        self._persist_must(before)
        step = next_step(self.state, self.profile, now=now, rng=self.rng, accel=self.accel)

        result = None
        if step.action is not None and not self.dry_run:
            result = self.executor.run(step.action, step.expect, obs)
            if not result.ok:
                step = replace(step, error=step.error or f"动作未生效：{result.reason}")
                if step.accel_pending:
                    # 加速弹窗没开出来：别把下一轮误开的弹窗当成自己点的那个去确认
                    step = replace(step, accel_pending=False, accel_after=0)
        elif step.action is not None:
            log.info("影子模式：本来要做 %s（%s）", step.action.target or step.action.kind, step.reason)

        self.state = apply_step(self.state, step, now=now)
        self.last_step = step
        self.rounds += 1
        if step.error or (result is not None and not result.ok):
            self.failures += 1
            self._report_failure(frame, obs, step, result)
        else:
            self.failures = 0

        delay = self._schedule(now, obs, step)
        self.next_at = now + delay
        self._write_journal(now, obs, step, result, delay)
        return step

    def wait_s(self, now: float | None = None) -> float:
        """离下一轮还有多久（HUD 用）。"""
        now = self.clock() if now is None else now
        return max(0.0, self.next_at - now)

    # ---------------- 长期记忆（队列读数） ----------------
    def _restore_queue(self) -> None:
        """从 `state.json` 捞回队列读数：重启后不用先跑回基地主界面再读一次。

        存的是墙上时间 `queue_expire_wall`，因为 `time.monotonic` 跨进程没有意义；
        换算成本进程的单调时钟后，`queue_now()` 的 120 秒 TTL 照旧生效
        （重启放了半小时，照样当"不知道队列"，回去重读）。
        """
        if self.store is None:
            return
        try:
            used = self.store.get("queue_used")
            total = self.store.get("queue_total")
            expire = self.store.get("queue_expire_wall")
        except Exception as exc:  # 状态文件坏了不影响开机
            log.warning("读队列记忆失败：%s", exc)
            return
        if used is None or total is None or expire is None:
            return
        try:
            remaining = float(expire) - time.time()
            pair = (int(used), int(total))
        except (TypeError, ValueError):
            return
        if remaining <= 0 or not 0 <= pair[0] <= pair[1]:
            return
        age = max(0.0, QUEUE_TTL_S - remaining)
        self.state = self.state.copy(queue=pair, queue_ts=self.clock() - age, queue_stale=False)
        log.info("队列记忆：%d/%d（%.0f 秒前读到）", pair[0], pair[1], age)

    def _persist_queue(self, previous: WorldState, now: float) -> None:
        """队列读数变了就写一次状态文件；没给 store 就什么也不做。"""
        if self.store is None:
            return
        state = self.state
        if state.queue is None or state.queue_ts is None:
            return
        if state.queue == previous.queue and state.queue_ts == previous.queue_ts:
            return
        age = max(0.0, now - state.queue_ts)
        try:
            self.store.update(
                {
                    "queue_used": int(state.queue[0]),
                    "queue_total": int(state.queue[1]),
                    "queue_expire_wall": time.time() + (QUEUE_TTL_S - age),
                },
                flush=True,
            )
        except Exception as exc:  # 磁盘满 / 权限：记一条，别让主循环崩
            log.warning("队列记忆落盘失败：%s", exc)

    def _restore_must(self) -> None:
        """从 `state.json` 捞回扩建条件（必升建筑 + 需要的等级）。

        没有它，重启后 tier 0 一直是空的，要等队列满了才有人去看扩建面板；
        真机上队列很难满，等于这条规则永远不生效。
        """
        if self.store is None:
            return
        try:
            raw = self.store.get("must_build")
            seen_wall = self.store.get("must_seen_wall")
        except Exception as exc:
            log.warning("读必升清单记忆失败：%s", exc)
            return
        items: list[MustBuild] = []
        for entry in raw or []:
            try:
                cur = entry.get("cur")
                items.append(
                    MustBuild(
                        name=str(entry["name"]),
                        required=int(entry["required"]),
                        cur=None if cur is None else int(cur),
                    )
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        if not items:
            return
        seen_at: float | None = None
        if seen_wall is not None:
            try:
                age = max(0.0, time.time() - float(seen_wall))
            except (TypeError, ValueError):
                age = None
            if age is not None:
                seen_at = self.clock() - age
        self.state = self.state.copy(must_build=tuple(items), must_seen_at=seen_at)
        log.info("必升清单记忆：%d 栋", len(items))

    def _persist_must(self, previous: WorldState) -> None:
        """扩建条件变了就写一次；没给 store 就什么也不做。"""
        if self.store is None:
            return
        state = self.state
        if state.must_build == previous.must_build and state.must_seen_at == previous.must_seen_at:
            return
        if not state.must_build:
            return
        age = 0.0 if state.must_seen_at is None else max(0.0, self.clock() - state.must_seen_at)
        try:
            self.store.update(
                {
                    "must_build": [
                        {"name": item.name, "required": int(item.required), "cur": item.cur}
                        for item in state.must_build
                    ],
                    "must_seen_wall": time.time() - age,
                },
                flush=True,
            )
        except Exception as exc:  # 磁盘满 / 权限：记一条，别让主循环崩
            log.warning("必升清单落盘失败：%s", exc)

    # ---------------- 内部 ----------------
    def _schedule(self, now: float, obs: Observation, step: Step) -> float:
        """下次什么时候跑：优先用决策给的等待，其次按住"卡住"检测退避。"""
        key = (obs.page, step.goal, step.action.target if step.action else "")
        self._recent.append(key)
        if step.action is not None and self._recent.count(key) > REPEAT_LIMIT:
            log.warning(
                "同一个动作「%s」最近 %d 轮里出现 %d 次（页面在 %s 一带打转），退避 %.0f 秒",
                step.action.target or step.action.kind,
                len(self._recent),
                self._recent.count(key),
                obs.page,
                STUCK_BACKOFF_S,
            )
            self._recent.clear()
            self.state = self.state.copy(last_error="动作没有进展，卡住了")
            return STUCK_BACKOFF_S
        if step.wait_s is not None:
            return max(MIN_GAP_S, float(step.wait_s))
        return self.action_gap_s

    def _report_failure(self, frame, obs: Observation, step: Step, result) -> None:
        reason = step.error or (result.reason if result is not None else "")
        log.warning("这一轮没成：%s（目标 %s）", reason or "未知", step.goal)
        if self.on_failure is not None:
            try:
                self.on_failure(frame, obs, reason)
            except Exception as exc:  # 存证失败只记日志，别把循环带崩
                log.warning("失败存证失败：%s", exc)

    def _write_journal(self, now: float, obs: Observation, step: Step, result, delay: float) -> None:
        if self.journal is None:
            return
        record: dict[str, Any] = {
            "ts": round(now, 3),
            "page": obs.page,
            "modal": obs.modal,
            "blank": obs.blank,
            "queue": f"{obs.queue[0]}/{obs.queue[1]}" if obs.queue else None,
            "timers": [
                {"kind": timer.kind, "owner": getattr(timer, "owner", None), "seconds": timer.seconds}
                for timer in obs.timers
            ],
            "goal": step.goal,
            "why": step.reason,
            "action": step.action.target or step.action.kind if step.action else None,
            "ok": None if result is None else result.ok,
            "error": step.error,
            "next_check_s": round(delay, 1),
            "notes": list(obs.notes),
        }
        try:
            self.journal.write(record)
        except Exception as exc:  # journal 不是电路，写不进去也得继续跑
            log.warning("写 journal 失败：%s", exc)
