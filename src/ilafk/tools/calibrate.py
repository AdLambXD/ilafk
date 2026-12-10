"""校准中心：把界面知识变成可框选的数据。

四个页签：

    页面 / 区域  框选识别基准、数据区、列表区、按钮、返回，写 assets/ui_map.toml
    按键         点动作 → 按一下键 → 写 config/hotkeys.toml
    诊断         当前是哪页 / 验证本页（逐区域判定 + 标注图）
    自检         窗口 / 抓帧 / 分辨率 / DPI / OCR / 热键

操作要点：
    - 游戏里切到目标页面，按 F5（或点「抓图」）抓一帧
    - 点「框选元素」：默认在游戏画面上直接拖（半透明层 + 放大镜），
      叠层异常时按 F2 切到「截图上框」模式
    - 框完在右侧选类型、起名、填目标页面，点「保存元素」
    - 基准/状态图会自动裁模板并立刻算分数，< 0.95 会提示换一块
"""

from __future__ import annotations

import logging
import re
import tkinter as tk
from tkinter import messagebox, ttk

import PIL.Image
import PIL.ImageTk

from ..core import win32
from ..core.capture import Capturer, Frame
from ..core.config import Config
from ..core.digits import DigitReader
from ..core.ocr import OcrEngine
from ..core.pages import PageDetector
from ..core.paths import REPORT_DIR, TEMPLATES, UI_MAP_FILE, ensure_dirs
from ..core.profiles import Profile, Profiles, Step
from ..core.uimap import ELEMENT_TYPES, Element, UiMap
from ..core.vision import save_png
from ..core.window import WindowLocator
from .overlay import pick_rect

log = logging.getLogger(__name__)

MAX_CANVAS_W, MAX_CANVAS_H = 1180, 720
LEFT_W = 250

TYPE_LABEL = {
    "anchor": "识别基准",
    "text": "数据区(OCR)",
    "image": "状态图",
    "list": "列表区",
    "button": "点击区",
    "back": "返回区",
    "drag": "拖拽",
    "digit": "数字(模板)",
    "timer": "倒计时(固定框)",
    "timers": "倒计时(区域)",
}
TYPE_COLOR = {
    "anchor": "#ffd479",
    "text": "#59c2ff",
    "image": "#b48cff",
    "list": "#39d353",
    "button": "#ff8a3d",
    "back": "#ff5d5d",
    "drag": "#ff66cc",
    "digit": "#66ffd9",
    "timer": "#ffd166",
    "timers": "#f78c6c",
}
SAFE_NAME = re.compile(r"[^0-9A-Za-z_\u4e00-\u9fff]+")


def _safe_name(text: str) -> str:
    cleaned = SAFE_NAME.sub("_", text.strip()).strip("_")
    return cleaned or "item"


class CalibrationCenter:
    def __init__(self, root: tk.Tk, cfg: Config) -> None:
        self.root = root
        self.cfg = cfg
        window_cfg = cfg.app.get("window", {})
        self.locator = WindowLocator(
            window_cfg.get("process", "infinite_lagrange_cn.exe"),
            window_cfg.get("title", ""),
        )
        self.capturer = Capturer(cfg.app.get("capture", {}).get("backends", ["printwindow", "mss"]))
        self.ocr = OcrEngine.instance(int(cfg.app.get("performance", {}).get("ocr_threads", 2)))
        self.pages_old = PageDetector()
        self.uimap = UiMap()
        try:
            self.uimap.load(force=True)
        except Exception as exc:
            messagebox.showwarning("界面地图读取失败", f"{UI_MAP_FILE}\n\n{exc}")
        self.profiles = Profiles()
        self.profiles.load(force=True)
        self.digits = DigitReader()

        self.frame: Frame | None = None
        self.game = None
        self.photo: PIL.ImageTk.PhotoImage | None = None
        self.scale = 1.0
        self.origin = (0, 0)
        self.selected: Element | None = None
        self.use_overlay = tk.BooleanVar(value=True)
        self.topmost = tk.BooleanVar(value=True)
        self._drag_start: tuple[float, float] | None = None
        self._drag_id: int | None = None
        self._pending_box: tuple[int, int, int, int] | None = None
        self._repick_target: Element | None = None
        self._hotkey_action: str | None = None

        self._build()
        self._refresh_pages()
        self.root.after(200, self.refresh)
        self.root.bind("<F5>", lambda _event: self.refresh(manual=True))
        self.root.bind("<F2>", lambda _event: self._toggle_mode())
        self.root.bind("<Control-s>", lambda _event: self.save())
        # 不用焦点也能用 F5/F2：直接轮询按键状态（和主程序同一套做法）
        self._f5_down = False
        self._f2_down = False
        self.root.after(50, self._poll_keys)
        # 全屏游戏会盖住普通窗口，默认置顶
        self._apply_topmost()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:  # pragma: no cover
            pass

    def _apply_topmost(self) -> None:
        try:
            self.root.attributes("-topmost", bool(self.topmost.get()))
        except Exception:  # pragma: no cover
            pass

    def _poll_keys(self) -> None:
        try:
            f5 = win32.key_pressed(0x74)  # VK_F5
            if f5 and not self._f5_down:
                self._f5_down = True
                self.refresh(manual=True)
            elif not f5:
                self._f5_down = False
            f2 = win32.key_pressed(0x71)  # VK_F2
            if f2 and not self._f2_down:
                self._f2_down = True
                self._toggle_mode()
            elif not f2:
                self._f2_down = False
        finally:
            self.root.after(50, self._poll_keys)

    # ================= UI =================
    def _build(self) -> None:
        self.root.title("ilafk 校准中心")
        self.root.geometry(f"{MAX_CANVAS_W + LEFT_W + 40}x{MAX_CANVAS_H + 220}")

        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=6, pady=6)
        self.tab_pages = ttk.Frame(notebook)
        self.tab_routes = ttk.Frame(notebook)
        self.tab_keys = ttk.Frame(notebook)
        self.tab_diag = ttk.Frame(notebook)
        self.tab_self = ttk.Frame(notebook)
        notebook.add(self.tab_pages, text="页面 / 区域")
        notebook.add(self.tab_routes, text="速本路线")
        notebook.add(self.tab_keys, text="按键")
        notebook.add(self.tab_diag, text="诊断")
        notebook.add(self.tab_self, text="自检")

        self._build_pages_tab()
        self._build_routes_tab()
        self._build_keys_tab()
        self._build_diag_tab()
        self._build_self_tab()

        self.status = tk.StringVar(
            value="① 选/建页面　② F5 抓图　③ 拖框　④ 填属性　（每次修改自动存盘）"
        )
        tk.Label(
            self.root, textvariable=self.status, anchor="w", padx=8, pady=4,
            bg="#101418", fg="#d7e3ee",
        ).pack(fill="x", side="bottom")

    # ---------------- 页面 / 区域 ----------------
    def _build_pages_tab(self) -> None:
        frame = self.tab_pages

        from ..core.safety import is_running

        if is_running():
            tk.Label(
                frame,
                text="⚠ 挂机主程序还在跑（另一个窗口）：先 Ctrl+Alt+Q 退出，否则它会抢前台、点击，校准会被打断",
                anchor="w",
                bg="#5a1a1a",
                fg="#ffd0d0",
                padx=8,
                pady=4,
            ).pack(fill="x", pady=(0, 4))

        hint = tk.Label(
            frame,
            text=(
                "① 选/建页面　② F5 抓图　③ 点「框选新元素」→ 屏幕变暗后按住左键拖框"
                "（或直接在下方截图上拖）　④ 右侧选类型/起名 → 保存　（自动存盘）"
            ),
            anchor="w",
            bg="#1b2733",
            fg="#9fe3ff",
            padx=8,
            pady=4,
        )
        hint.pack(fill="x", pady=(0, 4))

        bar = tk.Frame(frame)
        bar.pack(fill="x", pady=(0, 4))

        tk.Label(bar, text="页面").pack(side="left")
        self.page_var = tk.StringVar()
        self.page_combo = ttk.Combobox(bar, textvariable=self.page_var, width=18, state="readonly")
        self.page_combo.pack(side="left", padx=4)
        self.page_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_page_change())
        tk.Button(bar, text="新建页面", command=self._new_page).pack(side="left", padx=2)
        tk.Button(bar, text="重命名", command=self._rename_page).pack(side="left", padx=2)
        tk.Button(bar, text="删除页面", command=self._delete_page).pack(side="left", padx=2)
        tk.Label(bar, text="  ").pack(side="left")
        tk.Button(bar, text="抓图 F5", command=lambda: self.refresh(manual=True)).pack(side="left", padx=2)
        tk.Checkbutton(
            bar, text="游戏上直接框 F2 切换", variable=self.use_overlay,
            command=self._on_mode_change,
        ).pack(side="left", padx=6)
        tk.Checkbutton(
            bar, text="窗口置顶", variable=self.topmost, command=self._apply_topmost,
        ).pack(side="left", padx=6)
        tk.Button(bar, text="保存 Ctrl+S", command=self.save).pack(side="right", padx=2)

        body = tk.Frame(frame)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, width=LEFT_W)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="元素（双击载入属性）", anchor="w").pack(fill="x")
        self.tree = ttk.Treeview(left, columns=("type", "box"), show="tree headings", height=18)
        self.tree.heading("#0", text="名称")
        self.tree.heading("type", text="类型")
        self.tree.heading("box", text="位置")
        self.tree.column("#0", width=96)
        self.tree.column("type", width=68)
        self.tree.column("box", width=76)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_select())

        tk.Button(left, text="框选新元素", command=self._pick_new).pack(fill="x", pady=2)
        tk.Button(left, text="重框选中元素", command=self._repick_selected).pack(fill="x", pady=2)
        tk.Button(left, text="删除元素", command=self._delete_element).pack(fill="x", pady=2)
        tk.Button(left, text="裁模板并测分", command=self._recrop_template).pack(fill="x", pady=2)

        right = tk.Frame(body)
        right.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(right, bg="#0b0e11", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._canvas_press)
        self.canvas.bind("<B1-Motion>", self._canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_release)
        self.canvas.bind("<Configure>", lambda _e: self._redraw())

        props = tk.LabelFrame(frame, text="元素属性")
        props.pack(fill="x", pady=(4, 0))
        self.elem_name = tk.StringVar()
        self.elem_type = tk.StringVar(value="anchor")
        self.elem_expect = tk.StringVar()
        self.elem_to = tk.StringVar()
        self.elem_rows = tk.StringVar()
        self.elem_cols = tk.StringVar()
        self.elem_dx = tk.StringVar()
        self.elem_dy = tk.StringVar()
        self.elem_score = tk.StringVar(value="-")

        tk.Label(props, text="名称").grid(row=0, column=0, sticky="e")
        self.name_entry = tk.Entry(props, textvariable=self.elem_name, width=18)
        self.name_entry.grid(row=0, column=1, padx=4)
        tk.Label(props, text="类型").grid(row=0, column=2, sticky="e")
        ttk.Combobox(
            props, textvariable=self.elem_type, width=14, state="readonly",
            values=[f"{key} {TYPE_LABEL[key]}" for key in ELEMENT_TYPES],
        ).grid(row=0, column=3, padx=4)
        tk.Label(props, text="期望(正则)").grid(row=0, column=4, sticky="e")
        tk.Entry(props, textvariable=self.elem_expect, width=14).grid(row=0, column=5, padx=4)
        tk.Label(props, text="目标页面").grid(row=1, column=0, sticky="e")
        self.to_combo = ttk.Combobox(props, textvariable=self.elem_to, width=18)
        self.to_combo.grid(row=1, column=1, padx=4, pady=3)
        tk.Label(props, text="行/列").grid(row=1, column=2, sticky="e")
        tk.Entry(props, textvariable=self.elem_rows, width=4).grid(row=1, column=3, sticky="w")
        tk.Entry(props, textvariable=self.elem_cols, width=4).grid(row=1, column=3, sticky="e")
        tk.Label(props, text="模板分").grid(row=1, column=4, sticky="e")
        tk.Label(props, textvariable=self.elem_score, width=10, anchor="w").grid(row=1, column=5, sticky="w")
        tk.Button(props, text="保存元素", command=self._save_element).grid(row=1, column=6, padx=6)
        tk.Button(props, text="验证本页", command=self._verify_current_page).grid(row=0, column=6, padx=6)
        # drag 类型用：从框中心按住左键拖 (dx, dy) 像素（dy 负数 = 向上）
        tk.Label(props, text="拖拽 dx/dy(px)").grid(row=2, column=0, sticky="e")
        tk.Entry(props, textvariable=self.elem_dx, width=6).grid(row=2, column=1, sticky="w", padx=4)
        tk.Entry(props, textvariable=self.elem_dy, width=6).grid(row=2, column=1, sticky="e", padx=4)
        tk.Label(props, text="（dy 负数=向上拖）", fg="#8a97a3").grid(row=2, column=2, columnspan=3, sticky="w")
        tk.Button(props, text="抓当前数字", command=self._capture_digit).grid(row=2, column=6, padx=6)

    # ---------------- 速本路线 ----------------
    def _build_routes_tab(self) -> None:
        frame = self.tab_routes

        tk.Label(
            frame,
            text="顺序越靠前越优先；到目标等级就跳过。0 = 不限等级。「从当前画面读取建筑」直接读基地建设页的卡片。",
            anchor="w", bg="#1b2733", fg="#9fe3ff", padx=8, pady=4,
        ).pack(fill="x", pady=(0, 4))

        bar = tk.Frame(frame)
        bar.pack(fill="x", pady=(0, 4))
        tk.Label(bar, text="方案").pack(side="left")
        self.profile_var = tk.StringVar()
        self.profile_combo = ttk.Combobox(bar, textvariable=self.profile_var, width=16, state="readonly")
        self.profile_combo.pack(side="left", padx=4)
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_profile_change())
        tk.Button(bar, text="设为启用", command=self._set_active_profile).pack(side="left", padx=2)
        tk.Button(bar, text="新建", command=self._new_profile).pack(side="left", padx=2)
        tk.Button(bar, text="复制", command=self._copy_profile).pack(side="left", padx=2)
        tk.Button(bar, text="删除", command=self._delete_profile).pack(side="left", padx=2)
        self.profile_state = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.profile_state, anchor="w", fg="#ffd479").pack(side="left", padx=10)

        body = tk.Frame(frame)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        self.steps_tree = ttk.Treeview(left, columns=("name", "level"), show="tree headings", height=16)
        self.steps_tree.heading("#0", text="顺序")
        self.steps_tree.heading("name", text="建筑")
        self.steps_tree.heading("level", text="目标等级")
        self.steps_tree.column("#0", width=60)
        self.steps_tree.column("name", width=260)
        self.steps_tree.column("level", width=90)
        self.steps_tree.pack(fill="both", expand=True)
        self.steps_tree.bind("<Double-1>", lambda _e: self._edit_step_level())

        ops = tk.Frame(left)
        ops.pack(fill="x", pady=4)
        tk.Button(ops, text="添加步骤", command=self._add_step).pack(side="left", padx=2)
        tk.Button(ops, text="改等级", command=self._edit_step_level).pack(side="left", padx=2)
        tk.Button(ops, text="上移", command=lambda: self._move_step(-1)).pack(side="left", padx=2)
        tk.Button(ops, text="下移", command=lambda: self._move_step(1)).pack(side="left", padx=2)
        tk.Button(ops, text="删除步骤", command=self._delete_step).pack(side="left", padx=2)
        tk.Button(ops, text="从当前画面读取建筑", command=self._grab_buildings).pack(side="left", padx=10)
        tk.Button(ops, text="保存路线", command=self._save_profiles).pack(side="right", padx=2)

        right = tk.Frame(body, width=280)
        right.pack(side="left", fill="y")
        right.pack_propagate(False)
        tk.Label(right, text="方案说明").pack(anchor="w")
        self.profile_note = tk.StringVar()
        tk.Entry(right, textvariable=self.profile_note).pack(fill="x")
        self.profile_strict = tk.BooleanVar(value=False)
        tk.Checkbutton(
            right, text="严格：路线没命中就不升（否则回退到第一张能升的）",
            variable=self.profile_strict, wraplength=260, justify="left",
        ).pack(anchor="w", pady=4)
        tk.Label(right, text="锁定建筑（逗号分隔，永不升级）").pack(anchor="w")
        self.profile_locked = tk.StringVar()
        tk.Entry(right, textvariable=self.profile_locked).pack(fill="x")

        self._refresh_profiles()

    def _refresh_profiles(self, select: str | None = None) -> None:
        names = list(self.profiles.profiles)
        self.profile_combo["values"] = names
        if select:
            self.profile_var.set(select)
        elif not self.profile_var.get() and names:
            self.profile_var.set(self.profiles.active or names[0])
        self._on_profile_change()

    def _current_profile(self) -> Profile | None:
        return self.profiles.get(self.profile_var.get())

    def _on_profile_change(self) -> None:
        profile = self._current_profile()
        self.steps_tree.delete(*self.steps_tree.get_children())
        if profile is None:
            self.profile_state.set("")
            self.profile_note.set("")
            self.profile_strict.set(False)
            self.profile_locked.set("")
            return
        for index, step in enumerate(profile.build_order):
            self.steps_tree.insert(
                "", "end", iid=f"s{index}", text=str(index + 1),
                values=(step.name, step.target_level or "不限"),
            )
        self.profile_note.set(profile.note)
        self.profile_strict.set(profile.strict)
        self.profile_locked.set("，".join(profile.locked_buildings))
        active = "（已启用）" if self.profiles.active == profile.name else "（未启用）"
        self.profile_state.set(f"{len(profile.build_order)} 步 {active}")

    def _apply_profile_fields(self) -> None:
        profile = self._current_profile()
        if profile is None:
            return
        profile.note = self.profile_note.get().strip()
        profile.strict = bool(self.profile_strict.get())
        raw = self.profile_locked.get().replace("，", ",")
        profile.locked_buildings = [part.strip() for part in raw.split(",") if part.strip()]

    def _save_profiles(self) -> None:
        self._apply_profile_fields()
        try:
            self.profiles.save()
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self._on_profile_change()
        self.status.set(f"速本路线已保存到 {self.profiles.path}")

    def _set_active_profile(self) -> None:
        name = self.profile_var.get()
        if not name:
            return
        self.profiles.active = name
        self._save_profiles()
        self.status.set(f"已启用方案「{name}」")

    def _new_profile(self) -> None:
        name = _prompt(self.root, "新建方案", "方案名（例如：速本）")
        if not name:
            return
        name = self.profiles.unique_name(name)
        self.profiles.page(name, create=True)
        self._refresh_profiles(select=name)
        self._save_profiles()

    def _copy_profile(self) -> None:
        source = self.profile_var.get()
        if not source:
            return
        name = _prompt(self.root, "复制方案", "新方案名", f"{source}副本")
        if not name:
            return
        name = self.profiles.unique_name(name)
        self.profiles.copy(source, name)
        self._refresh_profiles(select=name)
        self._save_profiles()

    def _delete_profile(self) -> None:
        name = self.profile_var.get()
        profile = self._current_profile()
        if profile is None:
            return
        if not messagebox.askyesno("删除方案", f"确定删除方案「{name}」？"):
            return
        self.profiles.delete(name)
        self.profile_var.set("")
        self._refresh_profiles()
        self._save_profiles()

    def _selected_step_index(self) -> int | None:
        sel = self.steps_tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0][1:])
        except ValueError:
            return None

    def _add_step(self) -> None:
        profile = self._current_profile()
        if profile is None:
            messagebox.showwarning("提示", "先选/新建一个方案")
            return
        name = _prompt(self.root, "添加步骤", "建筑名（和卡片上的字一致，模糊匹配也行）")
        if not name:
            return
        level = _prompt_int(self.root, "目标等级", f"「{name}」升到几级？（0 = 不限）", 0)
        if level is None:
            return
        profile.build_order.append(Step(name.strip(), max(0, level)))
        self._on_profile_change()
        self._save_profiles()

    def _edit_step_level(self) -> None:
        profile = self._current_profile()
        index = self._selected_step_index()
        if profile is None or index is None or index >= len(profile.build_order):
            return
        step = profile.build_order[index]
        level = _prompt_int(self.root, "目标等级", f"「{step.name}」升到几级？（0 = 不限）", step.target_level)
        if level is None:
            return
        step.target_level = max(0, level)
        self._on_profile_change()
        self._save_profiles()

    def _move_step(self, delta: int) -> None:
        profile = self._current_profile()
        index = self._selected_step_index()
        if profile is None or index is None:
            return
        target = index + delta
        if not 0 <= target < len(profile.build_order):
            return
        steps = profile.build_order
        steps[index], steps[target] = steps[target], steps[index]
        self._on_profile_change()
        self.steps_tree.selection_set(f"s{target}")
        self._save_profiles()

    def _delete_step(self) -> None:
        profile = self._current_profile()
        index = self._selected_step_index()
        if profile is None or index is None or index >= len(profile.build_order):
            return
        profile.build_order.pop(index)
        self._on_profile_change()
        self._save_profiles()

    def _grab_buildings(self) -> None:
        """从当前画面（基地建设页的建筑卡片）读出建筑名和等级，补进路线。"""
        profile = self._current_profile()
        if profile is None:
            messagebox.showwarning("提示", "先选/新建一个方案")
            return
        page = self.uimap.page("基地建设")
        cards_element = page.find("cards") if page else None
        if cards_element is None:
            messagebox.showwarning("提示", "ui_map 里没有「基地建设 / cards」列表区，先去框一个")
            return
        self.refresh(manual=True)
        if self.frame is None:
            return
        rows = self.uimap.read_cards(self.frame, cards_element, self.ocr)
        if not rows:
            messagebox.showwarning(
                "没读到建筑",
                "当前画面里没读到建筑卡片。\n请在游戏里切到「基地建设」的建筑列表视图（底部有中央区/港区/工业区），再点一次。",
            )
            return
        existing = {step.name for step in profile.build_order}
        added = []
        for row in rows:
            if row.name in existing:
                continue
            profile.build_order.append(Step(row.name, row.total or 0))
            existing.add(row.name)
            added.append(f"{row.label} → {row.total or '不限'}")
        self._on_profile_change()
        self._save_profiles()
        if added:
            messagebox.showinfo("已加入路线", "新增：\n" + "\n".join(added))
        else:
            messagebox.showinfo("已是最新", f"读到的 {len(rows)} 个建筑都已在路线里。")

    # ---------------- 按键 ----------------
    def _build_keys_tab(self) -> None:
        frame = self.tab_keys
        tk.Label(
            frame,
            text="点一行动作，然后按一下想要的键（只在这个窗口里生效，不抢游戏按键）。",
            anchor="w",
        ).pack(fill="x", pady=4)
        self.key_tree = ttk.Treeview(frame, columns=("combo",), show="tree headings", height=12)
        self.key_tree.heading("#0", text="动作")
        self.key_tree.heading("combo", text="当前按键")
        self.key_tree.column("#0", width=220)
        self.key_tree.column("combo", width=160)
        self.key_tree.pack(fill="both", expand=True)
        self.key_tree.bind("<<TreeviewSelect>>", lambda _e: self._select_hotkey())

        bar = tk.Frame(frame)
        bar.pack(fill="x", pady=4)
        self.key_hint = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.key_hint, anchor="w", width=40).pack(side="left")
        tk.Button(bar, text="保存按键", command=self._save_hotkeys).pack(side="right", padx=2)
        self.root.bind("<KeyPress>", self._on_keypress)
        self._load_hotkeys()

    def _load_hotkeys(self) -> None:
        self.key_tree.delete(*self.key_tree.get_children())
        hotkeys = self.cfg.hotkeys.get("global", {}) or {}
        for action, combo in hotkeys.items():
            self.key_tree.insert("", "end", iid=action, text=action, values=(combo,))

    def _select_hotkey(self) -> None:
        sel = self.key_tree.selection()
        if sel:
            self._hotkey_action = sel[0]
            self.key_hint.set(f"按下新按键 → {self._hotkey_action}")

    def _on_keypress(self, event) -> None:
        if self._hotkey_action is None:
            return
        combo = self._combo_from_event(event)
        if not combo:
            return
        self.key_tree.set(self._hotkey_action, "combo", combo)
        self.key_hint.set(f"{self._hotkey_action} = {combo}（记得保存）")

    @staticmethod
    def _combo_from_event(event) -> str | None:
        key = event.keysym.lower()
        if key in ("control_l", "control_r", "alt_l", "alt_r", "shift_l", "shift_r", "super_l"):
            return None
        mods = []
        state = event.state
        if state & 0x4:
            mods.append("ctrl")
        if state & 0x8 or state & 0x20000:
            mods.append("alt")
        if state & 0x1:
            mods.append("shift")
        return "+".join([*mods, key])

    def _save_hotkeys(self) -> None:
        data = dict(self.cfg.hotkeys or {})
        global_cfg = dict(data.get("global", {}))
        for action in self.key_tree.get_children():
            global_cfg[action] = self.key_tree.set(action, "combo")
        data["global"] = global_cfg
        self.cfg.set("hotkeys", data)
        self.status.set("按键已写入 config/hotkeys.toml（重启主程序生效）")

    # ---------------- 诊断 ----------------
    def _build_diag_tab(self) -> None:
        frame = self.tab_diag
        bar = tk.Frame(frame)
        bar.pack(fill="x", pady=4)
        tk.Button(bar, text="当前是哪页", command=self._diagnose_page).pack(side="left", padx=2)
        tk.Button(bar, text="验证本页", command=self._verify_current_page).pack(side="left", padx=2)
        tk.Label(bar, text="标注图存 reports/calib_*.png", anchor="w").pack(side="left", padx=8)
        self.diag_text = tk.Text(frame, height=22, wrap="none")
        self.diag_text.pack(fill="both", expand=True)

    # ---------------- 自检 ----------------
    def _build_self_tab(self) -> None:
        frame = self.tab_self
        bar = tk.Frame(frame)
        bar.pack(fill="x", pady=4)
        tk.Button(bar, text="开始自检", command=self._selftest).pack(side="left", padx=2)
        self.self_text = tk.Text(frame, height=22, wrap="none")
        self.self_text.pack(fill="both", expand=True)

    # ================= 抓图 / 绘制 =================
    def refresh(self, manual: bool = False) -> None:
        self.game = self.locator.find(force=True)
        if self.game is None:
            self.status.set("找不到游戏窗口（先启动游戏）")
            if manual:
                messagebox.showwarning(
                    "找不到游戏窗口",
                    "没有找到 infinite_lagrange_cn.exe 的窗口。\n\n"
                    "确认游戏已经启动（可以先点一下游戏让它在前台），再按 F5。",
                    parent=self.root,
                )
            return
        frame = self.capturer.grab(self.game)
        if frame is None:
            self.status.set(f"抓帧失败：{self.capturer.last_error}")
            if manual:
                messagebox.showwarning(
                    "抓帧失败",
                    f"{self.capturer.last_error}\n\n"
                    "程序会依次尝试 printwindow / mss / dxgi；\n"
                    "如果游戏最小化了，先恢复窗口再抓。",
                    parent=self.root,
                )
            return
        self.frame = frame
        self._redraw()
        self.status.set(
            f"已抓图 {frame.width}x{frame.height} 后端={frame.backend}　"
            f"页面={self.page_var.get() or '（未选）'}"
        )

    def _layout(self) -> None:
        if self.frame is None:
            return
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        self.scale = min(cw / self.frame.width, ch / self.frame.height, 1.0)
        w = int(self.frame.width * self.scale)
        h = int(self.frame.height * self.scale)
        self.origin = ((cw - w) // 2, (ch - h) // 2)

    def _redraw(self) -> None:
        self.canvas.delete("all")
        if self.frame is None:
            return
        self._layout()
        image = PIL.Image.fromarray(self.frame.image[:, :, ::-1])
        w = int(self.frame.width * self.scale)
        h = int(self.frame.height * self.scale)
        resized = image.resize((max(1, w), max(1, h)), PIL.Image.LANCZOS)
        self.photo = PIL.ImageTk.PhotoImage(resized)
        self.canvas.create_image(*self.origin, anchor="nw", image=self.photo)
        self._draw_elements()

    def _draw_elements(self) -> None:
        page = self.uimap.page(self.page_var.get())
        if page is None or self.frame is None:
            return
        for element in page.elements:
            x0, y0, x1, y1 = element.box
            sx0 = self.origin[0] + x0 * self.frame.width * self.scale
            sy0 = self.origin[1] + y0 * self.frame.height * self.scale
            sx1 = self.origin[0] + x1 * self.frame.width * self.scale
            sy1 = self.origin[1] + y1 * self.frame.height * self.scale
            color = TYPE_COLOR.get(element.type, "#ffffff")
            width = 3 if element is self.selected else 1
            self.canvas.create_rectangle(sx0, sy0, sx1, sy1, outline=color, width=width)
            self.canvas.create_text(
                sx0, max(10, sy0 - 9), anchor="w", text=f"{element.name}",
                fill=color, font=("Consolas", 9),
            )

    # ================= 页面操作 =================
    def _refresh_pages(self) -> None:
        names = list(self.uimap.pages)
        self.page_combo["values"] = names
        self.to_combo["values"] = names
        if names and not self.page_var.get():
            self.page_var.set(names[0])
        self._refresh_tree()

    def _on_page_change(self) -> None:
        self.selected = None
        self._refresh_tree()
        self._redraw()
        if self.frame is not None:
            self.status.set(f"当前页面：{self.page_var.get()}")

    def _new_page(self) -> None:
        name = _prompt(self.root, "新建页面", "页面名（例如：基地建设）")
        if not name:
            return
        self.uimap.page(name, create=True)
        self.page_var.set(name)
        self._refresh_pages()
        self._autosave()
        self.status.set(f"已新建页面「{name}」，切到游戏那页后按 F5 抓图，再框基准")

    def _rename_page(self) -> None:
        old = self.page_var.get()
        if not old:
            return
        name = _prompt(self.root, "重命名页面", "新名字", old)
        if not name:
            return
        self.uimap.rename_page(old, name)
        self.page_var.set(name)
        self._refresh_pages()
        self._autosave()

    def _delete_page(self) -> None:
        name = self.page_var.get()
        if not name:
            return
        if not messagebox.askyesno("删除页面", f"确定删除页面「{name}」及其全部元素？"):
            return
        self.uimap.delete_page(name)
        self.page_var.set("")
        self._refresh_pages()
        self._redraw()
        self._autosave()

    def _refresh_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        page = self.uimap.page(self.page_var.get())
        if page is None:
            return
        for element in page.elements:
            x0, y0, x1, y1 = element.box
            self.tree.insert(
                "", "end", iid=element.name, text=element.name,
                values=(element.type, f"{x1 - x0:.3f}×{y1 - y0:.3f}"),
            )

    def _on_tree_select(self) -> None:
        sel = self.tree.selection()
        page = self.uimap.page(self.page_var.get())
        if not sel or page is None:
            return
        element = page.find(sel[0])
        if element is None:
            return
        self.selected = element
        self.elem_name.set(element.name)
        self.elem_type.set(f"{element.type} {TYPE_LABEL.get(element.type, '')}")
        self.elem_expect.set(element.expect or "")
        self.elem_to.set(element.to or "")
        self.elem_rows.set(str(element.rows or ""))
        self.elem_cols.set(str(element.cols or ""))
        self.elem_dx.set(str(element.dx or ""))
        self.elem_dy.set(str(element.dy or ""))
        self._update_score(element)
        self._redraw()

    def _update_score(self, element: Element) -> None:
        if self.frame is None or not element.template:
            self.elem_score.set("-")
            return
        score = self.uimap.match_element(self.frame.image, element)
        self.elem_score.set(f"{score:.3f}")

    # ================= 框选 =================
    def _toggle_mode(self) -> None:
        self.use_overlay.set(not self.use_overlay.get())
        self._on_mode_change()

    def _on_mode_change(self) -> None:
        mode = "游戏画面直接框（半透明层）" if self.use_overlay.get() else "截图上框"
        self.status.set(f"框选方式：{mode}")

    def _pick_new(self) -> None:
        page_name = self.page_var.get()
        if not page_name:
            messagebox.showwarning("提示", "先选一个页面（没有就点「新建页面」）")
            return
        if self.frame is None:
            self.refresh(manual=True)
            if self.frame is None:
                return
        if self.use_overlay.get():
            box = self._pick_overlay()
        else:
            self.status.set("在截图上拖一个矩形…")
            return
        if box is None:
            return
        self._add_element(page_name, box)

    def _pick_overlay(self) -> tuple[int, int, int, int] | None:
        assert self.frame is not None
        game = self.locator.find(force=True)
        if game is None or self.frame is None:
            return None
        rect = (game.origin[0], game.origin[1], self.frame.width, self.frame.height)
        self.root.withdraw()
        try:
            self.root.update_idletasks()
            return pick_rect(self.root, self.frame.image, rect)
        except Exception as exc:  # pragma: no cover - 叠层不可用就退回截图模式
            log.warning("叠层框选失败: %s", exc)
            messagebox.showwarning("叠层不可用", f"已切到截图上框模式\n{exc}")
            self.use_overlay.set(False)
            return None
        finally:
            self.root.deiconify()

    def _repick_selected(self) -> None:
        """只改选中元素的框，名字/类型/跳转都不变 —— 微调用。"""
        if self.selected is None:
            messagebox.showwarning("提示", "先在左侧列表里选一个元素")
            return
        if self.frame is None:
            self.refresh(manual=True)
            if self.frame is None:
                return
        if self.use_overlay.get():
            box = self._pick_overlay()
            if box is not None:
                self._apply_box(self.selected, box)
            return
        self._repick_target = self.selected
        self.status.set(f"在截图上拖一个新框，替换「{self.selected.name}」")

    def _apply_box(self, element: Element, box_px: tuple[int, int, int, int]) -> None:
        assert self.frame is not None
        x0, y0, x1, y1 = box_px
        w, h = self.frame.width, self.frame.height
        element.box = (x0 / w, y0 / h, x1 / w, y1 / h)
        if element.needs_template:
            self._crop_template(element)
            self._update_score(element)
        self._refresh_tree()
        self.tree.selection_set(element.name)
        self._redraw()
        self._autosave()
        self.status.set(f"已重框「{element.name}」")

    def _add_element(self, page_name: str, box_px: tuple[int, int, int, int]) -> None:
        assert self.frame is not None
        page = self.uimap.page(page_name, create=True)
        assert page is not None
        x0, y0, x1, y1 = box_px
        w, h = self.frame.width, self.frame.height
        norm = (x0 / w, y0 / h, x1 / w, y1 / h)
        kind = self.elem_type.get().split()[0] or "anchor"
        base = _safe_name(self.elem_name.get() or f"{kind}_{len(page.elements) + 1}")
        name = self.uimap.unique_element_name(page_name, base)
        element = Element(name=name, type=kind, box=norm)
        page.elements.append(element)
        self.selected = element
        self.elem_name.set(element.name)
        self._refresh_tree()
        self.tree.selection_set(element.name)
        size_hint = ""
        if element.needs_template:
            self._crop_template(element)
            self._update_score(element)
            tpl_w, tpl_h = self._box_px_size(element)
            if tpl_w < 40 or tpl_h < 20:
                size_hint = f"（注意：只有 {tpl_w}×{tpl_h} 像素，太小了，建议重框）"
        self._redraw()
        self._autosave()
        self.name_entry.focus_set()
        self.status.set(
            f"已添加 {TYPE_LABEL.get(kind, kind)}「{name}」{size_hint}"
            "——右侧可改类型/名字，改完点「保存元素」"
        )

    def _capture_digit(self) -> None:
        """把当前徽章裁下来存成 digit_N 模板（基地等级是美术字，OCR 认不出）。"""
        if self.frame is None:
            self.refresh(manual=True)
            if self.frame is None:
                return
        element = self.selected
        if element is None or element.type != "digit":
            messagebox.showwarning(
                "提示",
                "先在左侧选一个「digit 数字(模板)」类型的元素（比如 base_level），再抓当前数字。",
            )
            return
        number = _prompt_int(self.root, "抓当前数字", "现在基地是几本？（填数字）", 1)
        if number is None or number < 1:
            return
        box = element.px(self.frame.width, self.frame.height)
        x0, y0, x1, y1 = box
        crop = self.frame.image[y0:y1, x0:x1]
        if crop.size == 0:
            messagebox.showwarning("提示", "这个框太小，裁不出模板")
            return
        path = self.digits.save_digit(crop, number)
        value, score = self.digits.read(self.frame.image, box)
        self.status.set(
            f"已保存 {path.name}（{crop.shape[1]}×{crop.shape[0]}）"
            f"　当前识别：{value}（{score:.3f}）"
        )

    def _autosave(self) -> None:
        """每次增删改都落盘，避免"框了半天忘了 Ctrl+S"。"""
        if self._disk_changed():
            self.status.set("ui_map.toml 被外部改过了，自动保存已暂停；按 Ctrl+S 选择「覆盖 / 重新载入」")
            return
        try:
            self.uimap.save()
        except Exception as exc:  # pragma: no cover - 磁盘问题才走到
            self.status.set(f"自动保存失败：{exc}")
            return
        self.status.set(f"已自动保存 ui_map.toml（{len(self.uimap.pages)} 个页面）")

    # ================= 截图上框（兜底模式） =================
    def _canvas_to_frame(self, cx: float, cy: float) -> tuple[int, int]:
        assert self.frame is not None
        fx = (cx - self.origin[0]) / max(self.scale, 1e-6)
        fy = (cy - self.origin[1]) / max(self.scale, 1e-6)
        return (
            int(max(0, min(self.frame.width - 1, fx))),
            int(max(0, min(self.frame.height - 1, fy))),
        )

    def _canvas_press(self, event) -> None:
        if self.frame is None:
            return
        self._drag_start = self._canvas_to_frame(event.x, event.y)
        if self._drag_id is not None:
            self.canvas.delete(self._drag_id)
        self._drag_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#39ff88", width=2
        )

    def _canvas_drag(self, event) -> None:
        if self._drag_start is None or self._drag_id is None:
            return
        self.canvas.coords(self._drag_id, *self._frame_to_canvas(self._drag_start), event.x, event.y)

    def _canvas_release(self, event) -> None:
        if self._drag_start is None:
            return
        x0, y0 = self._drag_start
        x1, y1 = self._canvas_to_frame(event.x, event.y)
        self._drag_start = None
        if abs(x1 - x0) < 3 or abs(y1 - y0) < 3:
            return
        box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        if self._repick_target is not None:
            target = self._repick_target
            self._repick_target = None
            self._apply_box(target, box)
            return
        self._add_element(self.page_var.get(), box)

    def _frame_to_canvas(self, xy: tuple[int, int]) -> tuple[float, float]:
        assert self.frame is not None
        return (
            self.origin[0] + xy[0] * self.scale,
            self.origin[1] + xy[1] * self.scale,
        )

    # ================= 元素属性 =================
    def _save_element(self) -> None:
        page = self.uimap.page(self.page_var.get())
        if page is None or self.selected is None:
            return
        old_name = self.selected.name
        element = self.selected
        element.type = self.elem_type.get().split()[0] or element.type
        element.name = self.uimap.unique_element_name(
            page.name, _safe_name(self.elem_name.get() or element.name), ignore=old_name
        )
        element.expect = self.elem_expect.get().strip() or None
        element.to = self.elem_to.get().strip() or None
        element.rows = int(self.elem_rows.get()) if self.elem_rows.get().strip().isdigit() else None
        element.cols = int(self.elem_cols.get()) if self.elem_cols.get().strip().isdigit() else None
        element.dx = _to_int(self.elem_dx.get(), 0)
        element.dy = _to_int(self.elem_dy.get(), 0)
        if element.needs_template and not element.template:
            self._crop_template(element)
        if old_name != element.name:
            self.tree.delete(old_name)
        self._refresh_tree()
        self.tree.selection_set(element.name)
        self._redraw()
        self._autosave()

    def _delete_element(self) -> None:
        page = self.uimap.page(self.page_var.get())
        if page is None or self.selected is None:
            return
        page.elements = [e for e in page.elements if e is not self.selected]
        self.selected = None
        self._refresh_tree()
        self._redraw()
        self._autosave()

    def _crop_template(self, element: Element) -> None:
        assert self.frame is not None
        page_name = self.page_var.get()
        x0, y0, x1, y1 = element.px(self.frame.width, self.frame.height)
        if x1 - x0 < 3 or y1 - y0 < 3:
            return
        TEMPLATES.mkdir(parents=True, exist_ok=True)
        stem = _safe_name(f"cal_{page_name}_{element.name}")
        path = TEMPLATES / f"{stem}.png"
        save_png(path, self.frame.image[y0:y1, x0:x1])
        element.template = stem

    def _recrop_template(self) -> None:
        if self.selected is None or self.frame is None:
            return
        self._crop_template(self.selected)
        self._update_score(self.selected)
        self._refresh_tree()
        score = self.elem_score.get()
        try:
            value = float(score)
        except ValueError:
            value = 0.0
        width, height = self._box_px_size(self.selected)
        problems = []
        if value and value < 0.95:
            problems.append(f"匹配分只有 {value:.3f}，容易和别的界面混淆")
        if width < 40 or height < 20:
            problems.append(f"框只有 {width}×{height} 像素，太小了，容易误命中")
        if problems:
            messagebox.showwarning(
                "模板不够好",
                "这块模板有问题：\n- " + "\n- ".join(problems)
                + "\n\n建议框住完整的一个图标/标题/按钮，别只框一小条。",
            )
        self.status.set(f"模板已重裁：{self.selected.template}（{width}×{height}，分数 {score}）")

    def _box_px_size(self, element: Element) -> tuple[int, int]:
        if self.frame is None:
            return (0, 0)
        x0, y0, x1, y1 = element.px(self.frame.width, self.frame.height)
        return (x1 - x0, y1 - y0)

    # ================= 保存 / 诊断 =================
    def _disk_changed(self) -> bool:
        """ui_map.toml 是否被别的程序/手动改过（防止把外部修改冲掉）。"""
        try:
            return self.uimap.path.exists() and self.uimap.path.stat().st_mtime != self.uimap._mtime
        except OSError:
            return False

    def save(self) -> None:
        if self._disk_changed():
            answer = messagebox.askyesnocancel(
                "ui_map.toml 已被外部修改",
                "磁盘上的 ui_map.toml 和本窗口载入时不一样了（可能刚手改过，或另一份在保存）。\n\n"
                "是 = 用本窗口的内容覆盖\n"
                "否 = 重新载入磁盘上的版本（本窗口未保存的修改会丢）\n"
                "取消 = 什么都不做",
            )
            if answer is None:
                return
            if answer is False:
                self.uimap.load(force=True)
                self._refresh_pages()
                self._redraw()
                self.status.set("已重新载入磁盘上的 ui_map.toml")
                return
        try:
            self.uimap.save()
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.status.set(f"已保存 {UI_MAP_FILE}（{len(self.uimap.pages)} 个页面）")

    def _diagnose_page(self) -> None:
        self.refresh(manual=True)
        if self.frame is None:
            return
        lines = ["== ui_map 页面匹配 =="]
        if not self.uimap.pages:
            lines.append("（还没有页面，先去「页面 / 区域」建一个）")
        for page, score in self.uimap.match_pages(self.frame.image):
            lines.append(f"  {page.name:16s} {score:.3f}{'  <-- 当前' if score >= self.uimap.threshold else ''}")
        old = self.pages_old.detect(self.frame)
        lines.append("")
        lines.append(f"== 旧规则 ==  {old.kind.value} {old.score:.3f}  {old.evidence}")
        self.diag_text.delete("1.0", "end")
        self.diag_text.insert("1.0", "\n".join(lines))
        self.status.set("诊断完成")

    def _verify_current_page(self) -> None:
        page_name = self.page_var.get()
        page = self.uimap.page(page_name)
        if page is None:
            messagebox.showwarning("提示", "先选页面")
            return
        if self.frame is None:
            self.refresh(manual=True)
            if self.frame is None:
                return
        image = self.frame.image.copy()
        lines = [f"== 验证页面「{page_name}」 =="]
        ok_count = 0
        for element in page.elements:
            x0, y0, x1, y1 = element.px(self.frame.width, self.frame.height)
            color = (0, 200, 255)
            detail = ""
            good = False
            if element.type in ("anchor", "image"):
                score = self.uimap.match_element(image, element)
                detail = f"匹配 {score:.3f}"
                good = score >= self.uimap.threshold
            elif element.type == "text":
                texts, matched = self.uimap.read_text(self.frame, element, self.ocr)
                read_as = "/".join(texts)[:40]
                verdict = "OK" if matched else "不符"
                detail = f"读作 {read_as!r} expect={element.expect or '-'} -> {verdict}"
                good = matched
            elif element.type == "list":
                detail = f"rows={element.rows} cols={element.cols}"
                good = True
            elif element.type == "drag":
                start, end = element.drag_points(self.frame.width, self.frame.height)
                detail = f"{start} -> {end}（{element.dx:+d},{element.dy:+d}）"
                good = bool(element.dx or element.dy)
            elif element.type == "digit":
                number, score = self.digits.read(
                    image, element.px(self.frame.width, self.frame.height)
                )
                detail = f"读到 {number}（{score:.3f}，已存模板 {self.digits.numbers}）"
                good = number is not None
            else:
                detail = f"-> {element.to or '（未填目标页）'}"
                good = bool(element.to)
            color = (80, 220, 120) if good else (60, 60, 240)
            if good:
                ok_count += 1
            elif element.optional:
                # 可选元素（比如"下一等级"只在可升级时才有）不计失败
                color = (160, 160, 160)
            mark = "OK " if good else ("OPT" if element.optional else "BAD")
            lines.append(f"  {mark} {element.name:20s} {element.type:6s} {detail}")
            import cv2

            cv2.rectangle(image, (x0, y0), (x1, y1), color, 2)
            cv2.putText(
                image, f"{element.name}", (x0, max(12, y0 - 4)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA,
            )
        path = REPORT_DIR / f"calib_{_safe_name(page_name)}.png"
        save_png(path, image)
        required = sum(1 for element in page.elements if not element.optional)
        lines.append(f"\n{ok_count}/{required} 通过（可选元素不计入）　标注图: {path}")
        self.diag_text.delete("1.0", "end")
        self.diag_text.insert("1.0", "\n".join(lines))
        self.status.set(f"验证完成：{ok_count}/{required} 通过")

    # ================= 自检 =================
    def _selftest(self) -> None:
        lines: list[str] = []
        game = self.locator.find(force=True)
        lines.append(f"窗口: {game if game else '未找到'}")
        if game:
            lines.append(
                f"  尺寸={game.size} 原点={game.origin} DPI={game.dpi} "
                f"前台={game.is_foreground} 最小化={game.is_minimized}"
            )
        for names in (["printwindow"], ["mss"], ["dxgi"]):
            cap = Capturer(names)
            frame = cap.grab(game) if game else None
            if frame is None:
                lines.append(f"抓帧 {names[0]:12s}: 失败 {cap.last_error}")
            else:
                lines.append(
                    f"抓帧 {names[0]:12s}: OK {frame.width}x{frame.height} "
                    f"均值={frame.image.mean():.1f} std={frame.image.std():.1f}"
                )
            cap.close()
        lines.append(f"OCR: {'可用' if self.ocr.enabled else '不可用'} 线程={self.ocr.threads}")
        lines.append(f"热键: {self.cfg.hotkeys.get('global', {})}")
        lines.append(f"ui_map: {UI_MAP_FILE} 页面 {len(self.uimap.pages)} 个")
        self.self_text.delete("1.0", "end")
        self.self_text.insert("1.0", "\n".join(lines))
        self.status.set("自检完成")

    # ================= 收尾 =================
    def close(self) -> None:
        self.capturer.close()
        self.root.destroy()


def _prompt(root: tk.Tk, title: str, label: str, initial: str = "") -> str | None:
    from tkinter import simpledialog

    value = simpledialog.askstring(title, label, initialvalue=initial, parent=root)
    return value.strip() if value else None


def _prompt_int(root: tk.Tk, title: str, label: str, initial: int = 0) -> int | None:
    from tkinter import simpledialog

    return simpledialog.askinteger(
        title, label, initialvalue=initial, minvalue=0, maxvalue=20, parent=root
    )


def _to_int(text: str, default: int) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def main() -> int:
    ensure_dirs()
    cfg = Config()

    from ..core.logging import setup_logging
    from ..core.paths import LOG_DIR

    log_cfg = cfg.app.get("log", {})
    setup_logging(LOG_DIR, log_cfg.get("level", "INFO"), int(log_cfg.get("keep_days", 7)))

    root = tk.Tk()
    app = CalibrationCenter(root, cfg)
    root.protocol("WM_DELETE_WINDOW", app.close)
    log.info("校准中心已打开（F5 抓图 / F2 切换框选方式）")
    print("校准中心已打开：F5 抓图，F2 切换「游戏上框/截图上框」，Ctrl+S 保存")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
