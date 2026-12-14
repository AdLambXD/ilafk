"""应用主体：组装所有组件并跑主循环。"""

from __future__ import annotations

import json
import logging
import queue
import time

from .agent.cards import AccelPolicy
from .agent.loop import JOURNAL_NAME, JsonlJournal, Loop
from .agent.profile import profile_from_config
from .core import win32
from .core.capture import Capturer
from .core.config import Config
from .core.hotkeys import HotkeyManager
from .core.hud import Hud
from .core.humanize import Humanizer
from .core.humanize import profile_from_config as humanizer_from_config
from .core.input import InputController
from .core.logging import setup_logging
from .core.ocr import OcrEngine
from .core.pages import PageDetector
from .core.paths import LOG_DIR, REPORT_DIR, ensure_dirs
from .core.safety import ActionBlocked, RealInputWatcher, SafetyGate, SingleInstance
from .core.state import StateStore
from .core.uimap import UiMap
from .core.vision import save_png
from .core.window import WindowLocator
from .exec.executor import Executor
from .modules import build_modules
from .modules.base import Context
from .ui.observer import Observer

log = logging.getLogger(__name__)


class Application:
    def __init__(self, config: Config | None = None) -> None:
        ensure_dirs()
        self.cfg = config or Config()
        app_cfg = self.cfg.app
        self.window_cfg = app_cfg.get("window", {})
        self.capture_cfg = app_cfg.get("capture", {})
        self.perf_cfg = app_cfg.get("performance", {})
        self.engine_cfg = app_cfg.get("engine", {})
        safety_cfg = app_cfg.get("safety", {})

        self.window_locator = WindowLocator(
            process=self.window_cfg.get("process", "infinite_lagrange_cn.exe"),
            title=self.window_cfg.get("title", "星际猎人"),
        )
        self.capturer = Capturer(self.capture_cfg.get("backends", ["printwindow", "mss"]))
        self.watcher = RealInputWatcher()
        self.safety = SafetyGate(
            watcher=self.watcher,
            window_provider=self.window_locator.find,
            idle_grace_ms=int(safety_cfg.get("user_idle_grace_ms", 700)),
            require_foreground=bool(safety_cfg.get("require_foreground", True)),
            stall_timeout_s=float(safety_cfg.get("stall_timeout_s", 300)),
        )
        self.humanizer = Humanizer(humanizer_from_config(self.cfg.human))
        self.input = InputController(
            humanizer=self.humanizer,
            guard=self.safety.ensure_can_act,
            allow_escape=bool(safety_cfg.get("allow_escape", False)),
        )
        self.input.on_inject = self.watcher.note_inject
        blocked: list[tuple[str, tuple[float, float, float, float]]] = []
        for entry in safety_cfg.get("forbidden", []) or []:
            box = entry.get("box")
            if isinstance(box, list) and len(box) == 4:
                blocked.append(
                    (str(entry.get("name", "禁点区域")), tuple(float(v) for v in box))  # type: ignore[arg-type]
                )
        self.input.set_blocked(blocked)
        self.ocr = OcrEngine.instance(int(self.perf_cfg.get("ocr_threads", 2)))
        self.pages = PageDetector()
        self.uimap = UiMap()
        self.uimap.load()
        self.state = StateStore()
        self.hud = Hud()

        self.ctx = Context(
            app=self,
            config=self.cfg,
            capturer=self.capturer,
            input=self.input,
            humanizer=self.humanizer,
            safety=self.safety,
            ocr=self.ocr,
            pages=self.pages,
            state=self.state,
            hud=self.hud,
            window_locator=self.window_locator,
            uimap=self.uimap,
        )
        self.modules = build_modules(self.ctx)
        # `engine = "v2"` 时由新循环接管升本/扩建，旧 `upgrade` 模块不许同时动手
        self.engine_mode = str(self.engine_cfg.get("mode", "v1")).strip().lower()
        self.loop: Loop | None = self._build_loop() if self.engine_mode == "v2" else None
        self._last_fail_save = 0.0
        self._autostart()

        bindings = dict(self.cfg.hotkeys.get("global", {}))
        keymap = self.modules.get("keymap")
        if keymap is not None:
            bindings.update(keymap.bindings())
        self.hotkeys = HotkeyManager(bindings, self._enqueue)
        self._commands: queue.Queue[str] = queue.Queue()
        self._running = False
        self._last_activate = 0.0

    # ---------------- 新引擎（v2） ----------------
    def _build_loop(self) -> Loop:
        """组装一轮一轮的循环：抓帧、观测、执行、记账。"""
        observer = Observer(self.uimap, self.ocr)
        dry_run = bool(self.engine_cfg.get("dry_run", True))
        if dry_run:
            log.info("engine=v2，影子模式：只读屏、只记日志，不点任何东西")
        accel_cfg = self.engine_cfg.get("accelerate") or {}
        accel = AccelPolicy(
            enabled=bool(accel_cfg.get("enabled", True)),
            must_only=bool(accel_cfg.get("must_only", True)),
        )
        return Loop(
            grab=self._grab_frame,
            observer=observer,
            executor=Executor(self.input, observer, self.uimap, grab=self._grab_frame),
            profile=profile_from_config(self.cfg.get("profiles")),
            journal=JsonlJournal(LOG_DIR / JOURNAL_NAME),
            dry_run=dry_run,
            on_failure=self._save_failure,
            # 队列读数的长期记忆：重启后不用先跑回基地主界面重读（120 秒内有效）
            store=self.state,
            accel=accel,
        )

    def _grab_frame(self):
        window = self.window_locator.find()
        if window is None:
            return None
        return self.capturer.grab(window)

    def _save_failure(self, frame, obs, reason: str) -> None:
        """存失败三件套（帧 + Observation + 原因），带 60 秒冷却，不刷屏。"""
        now = time.monotonic()
        if now - self._last_fail_save < 60.0:
            return
        self._last_fail_save = now
        stem = time.strftime("fail_%Y%m%d_%H%M%S")
        try:
            save_png(REPORT_DIR / f"{stem}.png", frame.image)
            payload = {
                "reason": reason,
                "page": obs.page,
                "modal": obs.modal,
                "blank": obs.blank,
                "score": obs.score,
                "texts": obs.texts,
                "notes": obs.notes,
            }
            (REPORT_DIR / f"{stem}.obs.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            log.warning("失败存证失败：%s", exc)

    # ---------------- 自动启动 ----------------
    def _autostart(self) -> None:
        """按配置把模块直接开起来（不用每次按 F6）。"""
        sections = ("minescan",) if self.loop is not None else ("upgrade", "minescan")
        for section in sections:
            cfg = self.cfg.get(section).get("module", {})
            module = self.modules.get(section)
            if module is not None and cfg.get("enabled"):
                module.start()

    # ---------------- 前台保持 ----------------
    def _maybe_activate(self, window) -> None:
        """挂机时如果游戏被切到后台，空闲就把前台还给它。

        只在「有模块在跑 + 用户连续 2 秒没碰键鼠」时才抢，
        避免和真人操作打架。
        """
        if window is None or not self.window_cfg.get("activate_before_action", True):
            return
        if window.is_foreground:
            return
        if not any(m.enabled for m in self.modules.values()):
            return
        if self.watcher.real_recent(2000):
            return
        now = time.monotonic()
        if now - self._last_activate < 3.0:
            return
        self._last_activate = now
        if window.activate():
            log.info("游戏在后台，已切回前台")

    # ---------------- 热键 ----------------
    def _enqueue(self, action: str) -> None:
        self._commands.put(action)

    def _drain(self) -> None:
        while True:
            try:
                action = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle(action)
            except Exception:
                log.exception("命令处理失败: %s", action)

    def _handle(self, action: str) -> None:
        if action == "pause":
            paused = self.safety.pause()
            log.info("全局暂停: %s", paused)
            return
        if action == "stop":
            self.safety.stop()
            for module in self.modules.values():
                module.stop()
            return
        if action == "hud":
            self.hud.toggle()
            return
        if action == "probe":
            self.probe()
            return
        if action == "quit":
            self._running = False
            return
        if action == "upgrade":
            if self.loop is not None:
                # v2 下旧模块不启动，热键也就不能把它叫起来：两套引擎同时点鼠标
                # 会当场破坏"一轮只出一个动作"
                log.info("engine=v2：升本由新引擎做，F6 不再启动旧模块")
                return
            self.modules["upgrade"].toggle()
            return
        if action == "minescan":
            self.modules["minescan"].trigger()
            return
        if action.startswith("macro:"):
            window = self.window_locator.find()
            if window is None or not window.is_foreground:
                log.info("忽略宏 %s：游戏不在前台", action.split(":", 1)[1])
                return
            self.modules["keymap"].run_macro(action.split(":", 1)[1])
            return
        log.debug("未处理的命令: %s", action)

    # ---------------- 调试 ----------------
    def probe(self) -> None:
        window = self.window_locator.find(force=True)
        if window is None:
            log.warning("找不到游戏窗口")
            return
        frame = self.capturer.grab(window)
        if frame is None:
            log.warning("抓帧失败: %s", self.capturer.last_error)
            return
        path = REPORT_DIR / time.strftime("probe_%Y%m%d_%H%M%S.png")
        save_png(path, frame.image)
        log.info("调试图已保存: %s（%dx%d, 后端 %s）", path, frame.width, frame.height, frame.backend)

    # ---------------- 主循环 ----------------
    def status_lines(self) -> list[str]:
        window = self.window_locator.find()
        if window is None:
            head = "游戏窗口: 未找到"
        else:
            width, height = window.size
            head = f"游戏窗口: {width}x{height} dpi={window.dpi} {'前台' if window.is_foreground else '后台'}"
        flags = []
        if self.safety.paused:
            flags.append("已暂停")
        if self.safety.stopped:
            flags.append("已停止")
        lines = [head + ("  [" + " ".join(flags) + "]" if flags else "")]
        if self.loop is not None:
            mode = "影子" if self.loop.dry_run else "执行"
            step = self.loop.last_step
            recent = f"{step.goal}「{step.reason}」" if step is not None else "等第一帧"
            lines.append(f"新引擎({mode}): {recent} 下次 {self.loop.wait_s():.0f}s")
        for module in self.modules.values():
            if module.enabled or (module.id == "upgrade" and self.loop is None):
                lines.append(module.status())
        tail = "F7 扫描  F8 暂停  F9 停止  F10 HUD  F11 截图"
        if self.loop is None:
            tail = "F6 升本  " + tail
        lines.append(tail)
        return lines

    def run(self) -> int:
        lock = SingleInstance()
        if not lock.acquire():
            log.error("已有实例在运行，退出")
            return 2
        try:
            window = self.window_locator.find(force=True)
            if window is None:
                log.warning("没找到游戏窗口（进程 %s），仍启动等待", self.window_cfg.get("process"))
            else:
                log.info("找到窗口: %s", window)

            self.watcher.start()
            if not self.hotkeys.start():
                log.warning("全局热键不可用，只能用命令行交互")
            self.hud.start()
            self._running = True
            log.info("启动完成，等待指令")
            last_status = 0.0
            while self._running:
                self._drain()
                window = self.window_locator.find()
                self.input.bind(window)
                self._maybe_activate(window)
                if self.loop is not None and not self.safety.stopped:
                    self._tick_loop()
                for module in self.modules.values():
                    if not module.enabled:
                        continue
                    try:
                        module.tick()
                    except ActionBlocked as exc:
                        log.debug("动作被拦下: %s", exc)
                    except Exception:
                        log.exception("模块 %s 崩溃", module.id)
                        module.stop()
                now = time.monotonic()
                if now - last_status > 0.5:
                    self.hud.set_status(self.status_lines())
                    last_status = now
                self.hud.pump()
                time.sleep(0.05)
            return 0
        finally:
            self._shutdown()
            lock.release()

    def _tick_loop(self) -> None:
        """新引擎跑一轮。任何异常只记日志：主循环不允许因为一轮出错就退出。"""
        if self.loop is None or not self.loop.due():
            return
        if self.safety.paused:
            return
        try:
            self.loop.tick()
        except ActionBlocked as exc:
            log.debug("动作被拦下: %s", exc)
        except Exception:
            log.exception("新引擎这一轮出错，继续下一轮")
            self.loop.next_at = time.monotonic() + 5.0

    def _shutdown(self) -> None:
        log.info("正在退出…")
        for module in self.modules.values():
            try:
                module.stop()
            except Exception:
                pass
        self.hotkeys.stop()
        self.watcher.stop()
        self.hud.close()
        self.capturer.close()
        try:
            self.state.save()
        except Exception:
            pass


def main() -> int:
    win32.enable_dpi_awareness()
    ensure_dirs()
    cfg = Config()
    log_cfg = cfg.app.get("log", {})
    setup_logging(LOG_DIR, log_cfg.get("level", "INFO"), int(log_cfg.get("keep_days", 7)))
    return Application(cfg).run()
