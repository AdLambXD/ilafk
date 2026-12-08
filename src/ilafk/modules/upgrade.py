"""自动升本。

真实界面（2560x1600 实测，2026-12-07）：

    基地主界面（3D 基地 + 底部页签）
        └─ 点底部「基地建设」页签
              └─ 基地建设页（右上「一键升级」）
                    └─ 点「一键升级」
                          └─ 一键升级面板
                                ├─ 候选列表（港区扩建 / 战地指挥中心 / …）
                                ├─ 消耗资源
                                ├─ 勾选「基地升级优先」
                                └─ 橙色「升级」

判定链全部以画面为依据，不读内存：
    - 在哪个页面 = 模板匹配（页签 / 标题 / 面板标记）
    - 能进面板吗 = 点完重新抓帧看面板标记。实测：两个建造队列都占满、
                   或没有可升级项时，点「一键升级」界面毫无反应。
    - 能不能点   = 橙色按钮像素占比（灰掉 = 队列满 / 资源不足）
    - 勾没勾     = 勾选框里橙色方块占比

铁律：绝不按 Esc（会弹退出确认），绝不点「加速」「直播挂件」这类付费入口，
认不出的页面只等不动。
"""

from __future__ import annotations

import time

from ..core.pages import PageKind
from ..core.schedule import Ticker
from ..core.vision import find_best
from .base import Module

ORANGE_LO = (10, 120, 150)
ORANGE_HI = (30, 255, 255)

TMPL_PANEL = "anchor_base_first"   # 面板底部「基地升级优先」
TMPL_ONEKEY = "anchor_onekey_btn"  # 右上「一键升级」
TMPL_TAB = "anchor_base_tab"       # 底部「基地建设」页签

PANEL_THRESHOLD = 0.80
ONEKEY_THRESHOLD = 0.85
TAB_THRESHOLD = 0.85


class UpgradeModule(Module):
    id = "upgrade"
    name = "自动升本"
    hotkey_action = "upgrade"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        cfg = ctx.config.upgrade or {}
        module_cfg = cfg.get("module", {})
        self.interval = float(module_cfg.get("interval_s", 90))
        self.dry_run = bool(module_cfg.get("dry_run", True))
        self.max_per_hour = int(module_cfg.get("max_upgrades_per_hour", 6))
        # 每轮最多提交几次。实测：升级后按钮会有一段时间没反应，
        # 所以每轮只点一次，剩下的交给下一轮。
        self.max_per_cycle = int(module_cfg.get("max_per_cycle", 1))
        self.ticker = Ticker(self.interval, jitter=0.4, backoff_max=600.0)
        self._clicks: list[float] = []
        self._set_state("未检查")
        self._panel_open = False

    # ---------------- 主循环 ----------------
    def tick(self) -> None:
        if not self.ticker.due():
            return
        try:
            progress = self._step()
        except Exception as exc:  # noqa: BLE001
            self.note_error(f"升本异常: {exc}")
            self.ticker.reset(success=False)
            return
        self.ticker.reset(success=progress)
        if progress:
            self.ctx.safety.mark_progress()

    def _step(self) -> bool:
        window = self.ctx.window()
        if window is None:
            self._set_state("找不到游戏窗口")
            return False
        frame = self.ctx.capturer.grab(window)
        if frame is None:
            self._set_state("抓帧失败")
            return False

        # 面板优先：面板开着时底下的页面依然可见，不能只靠页面识别
        self._panel_open = self._panel_visible(frame)
        if self._panel_open:
            return self._handle_panel(frame)

        if self._matches(frame, TMPL_ONEKEY, "btn_onekey", ONEKEY_THRESHOLD):
            return self._submit_round(window)

        if self._matches(frame, TMPL_TAB, "btn_base_tab", TAB_THRESHOLD):
            return self._enter_build_page(window)

        kind = self.ctx.pages.detect(frame, None).kind
        if kind is PageKind.GALAXY_LIST:
            self._set_state("客户端停在选服界面（星系列表），需要人工登录")
            self.note_error("在选服界面：自动升本暂停，等人处理")
            return False
        self._set_state(f"当前页面「{kind.value}」，不认识（只等不动）")
        return False

    # ---------------- 页面判断 ----------------
    def _matches(self, frame, template_name: str, region_name: str, threshold: float) -> bool:
        template = self.ctx.pages.cache.get(template_name, threshold)
        if template is None:
            return False
        box = self.region_px(region_name, frame.width, frame.height)
        return find_best(frame.image, template.image, threshold, region=box) is not None

    def _panel_visible(self, frame) -> bool:
        return self._matches(frame, TMPL_PANEL, "panel_search", PANEL_THRESHOLD)

    # ---------------- 导航 ----------------
    def _enter_build_page(self, window) -> bool:
        """基地主界面 → 点底部「基地建设」页签。"""
        if self.dry_run:
            self._set_state("在基地主界面（dry-run 不点页签）")
            self.log.info("[dry-run] 本该点底部「基地建设」页签")
            return False
        center = self.region_center("btn_base_tab", *window.size)
        if center is None:
            self.note_error("未校准 btn_base_tab")
            return False
        self.ctx.input.click(*center)
        time.sleep(1.6)
        frame = self.ctx.capturer.grab(window)
        if frame is not None and self._matches(frame, TMPL_ONEKEY, "btn_onekey", ONEKEY_THRESHOLD):
            self._set_state("已进入基地建设页")
            self.log.info("已从基地主界面进入基地建设页")
            return True
        self._set_state("点了「基地建设」页签但没进去，等下一轮")
        return False

    # ---------------- 开面板 + 提交 ----------------
    def _submit_round(self, window) -> bool:
        if self.dry_run:
            self._set_state("基地建设页，一键升级可点（dry-run 不点）")
            self.log.info("[dry-run] 本该点「一键升级」")
            return False

        submitted = 0
        for _ in range(max(1, self.max_per_cycle)):
            if not self._try_open(window):
                if submitted == 0:
                    self._set_state("一键升级点不开：建造队列已满（或没有可升级项），等下一轮")
                break
            panel = self.ctx.capturer.grab(window)
            if panel is None:
                break
            if not self._handle_panel(panel):
                break
            submitted += 1
            time.sleep(1.2)

        if submitted:
            self._set_state(f"本轮已提交 {submitted} 次升级")
            self.ctx.safety.mark_progress()
            return True
        return False

    def _try_open(self, window) -> bool:
        """点「一键升级」并确认面板真的开了；打不开就是"现在没事可做"。"""
        center = self.region_center("btn_onekey", *window.size)
        if center is None:
            self.note_error("未校准 btn_onekey（先运行 uv run ilafk calibrate）")
            return False
        for attempt in range(2):
            self.ctx.input.click(*center)
            time.sleep(1.6)
            frame = self.ctx.capturer.grab(window)
            if frame is not None and self._panel_visible(frame):
                return True
            self.log.debug("一键升级第 %d 次没打开面板", attempt + 1)
            time.sleep(0.5)
        return False

    # ---------------- 面板内 ----------------
    def _handle_panel(self, frame) -> bool:
        """返回 True 表示成功提交了一次升级。"""
        if not self._base_first_checked(frame):
            center = self.region_center("chk_base_first", frame.width, frame.height)
            if center is None or self.dry_run:
                self._set_state("面板已开，但没勾「基地升级优先」")
                return False
            self.ctx.input.click(*center)
            time.sleep(0.5)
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
        time.sleep(2.0)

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
        time.sleep(0.8)
        after = self.ctx.capturer.grab(window)
        self._panel_open = bool(after is not None and self._panel_visible(after))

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

    # ---------------- 状态 ----------------
    def _set_state(self, text: str) -> None:
        """状态变化时写一条日志，方便无人值守时回看发生了什么。"""
        if text != getattr(self, "_last_state", None):
            self.log.info(text)
        self._last_state = text

    def status(self) -> str:
        mode = "dry-run" if self.dry_run else "执行"
        panel = "面板开" if self._panel_open else "面板关"
        return f"升本[{mode}/{panel}]: {self._last_state}"
