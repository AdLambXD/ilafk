"""速本方案（升级路线）。

一个方案 = 一组"按顺序升什么建筑、升到几级"，外加锁定名单。

    active = "速本"

    [profiles."速本"]
    note = "冲本路线"
    strict = false            # true = 路线没命中就不补位
    locked_buildings = []     # 永不升级的建筑（模糊匹配）

    [[profiles."速本".build_order]]
    name = "通用港口2"
    target_level = 4          # 0 = 不限等级

语义和参考项目的 profiles 一致：build_order 越靠前越优先；
建筑当前等级 >= target_level 就跳过；strict=false 时路线没命中就回退到"第一张能升的"。
"""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

from .paths import CONFIG_DIR

log = logging.getLogger(__name__)

PROFILES_FILE = CONFIG_DIR / "profiles.toml"

# 路线图条目的三种模式（00-conventions §12）
MODE_NORMAL = "normal"
MODE_PRIORITY = "priority"
MODE_NEVER = "never"
MODES = (MODE_NORMAL, MODE_PRIORITY, MODE_NEVER)


@dataclass
class Step:
    name: str
    target_level: int = 0
    mode: str = MODE_NORMAL
    enhance: bool = True

    def label(self) -> str:
        base = f"{self.name} → {self.target_level} 级" if self.target_level else f"{self.name}（不限）"
        if self.mode == MODE_NEVER:
            return f"{base}（不升）"
        if self.mode == MODE_PRIORITY:
            return f"{base}（优先）"
        return base


@dataclass
class Profile:
    name: str
    note: str = ""
    strict: bool = False
    locked_buildings: list[str] = field(default_factory=list)
    build_order: list[Step] = field(default_factory=list)
    # 名单外的建筑是否允许点（默认不允许：历史上误点横幅就是从这里钻进去的）
    allow_unknown: bool = False


    def order_names(self) -> list[str]:
        return [step.name for step in self.build_order]

    def targets(self) -> dict[str, int]:
        return {step.name: step.target_level for step in self.build_order}

    def modes(self) -> dict[str, str]:
        return {step.name: step.mode for step in self.build_order}

    def enhance_flags(self) -> dict[str, bool]:
        return {step.name: step.enhance for step in self.build_order}



class Profiles:
    """config/profiles.toml 的读写。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or PROFILES_FILE
        self.active = ""
        self.profiles: dict[str, Profile] = {}

    # ---------------- 读写 ----------------
    def load(self, force: bool = False) -> None:
        if not self.path.exists():
            return
        with self.path.open("rb") as fh:
            data = tomllib.load(fh)
        self.active = str(data.get("active") or "")
        profiles: dict[str, Profile] = {}
        for name, raw in (data.get("profiles") or {}).items():
            steps = []
            for entry in raw.get("build_order") or []:
                step_name = str(entry.get("name", "")).strip()
                if not step_name:
                    continue
                mode = str(entry.get("mode") or MODE_NORMAL).strip().lower()
                if mode not in MODES:
                    log.warning(
                        "方案「%s」里「%s」的 mode=%r 不认识，按 normal 处理",
                        name,
                        step_name,
                        entry.get("mode"),
                    )
                    mode = MODE_NORMAL
                steps.append(
                    Step(
                        name=step_name,
                        target_level=int(entry.get("target_level", 0) or 0),
                        mode=mode,
                        enhance=bool(entry.get("enhance", True)),
                    )
                )
            profiles[str(name)] = Profile(
                name=str(name),
                note=str(raw.get("note") or ""),
                strict=bool(raw.get("strict", False)),
                locked_buildings=[str(x) for x in raw.get("locked_buildings") or []],
                build_order=steps,
                allow_unknown=bool(raw.get("allow_unknown", False)),
            )
        self.profiles = profiles

    def save(self) -> None:
        data: dict = {"active": self.active, "profiles": {}}
        for profile in self.profiles.values():
            entry: dict = {
                "note": profile.note,
                "strict": bool(profile.strict),
                "locked_buildings": list(profile.locked_buildings),
            }
            # 默认值不落盘：配置文件里只出现"与默认不同"的字段，读起来才不吵
            if profile.allow_unknown:
                entry["allow_unknown"] = True
            steps: list[dict] = []
            for step in profile.build_order:
                item: dict = {"name": step.name, "target_level": int(step.target_level)}
                if step.mode != MODE_NORMAL:
                    item["mode"] = step.mode
                if not step.enhance:
                    item["enhance"] = False
                steps.append(item)
            entry["build_order"] = steps
            data["profiles"][profile.name] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("wb") as fh:
            tomli_w.dump(data, fh)

    # ---------------- 查询 ----------------
    def active_profile(self) -> Profile | None:
        if not self.active:
            return None
        return self.profiles.get(self.active)

    def get(self, name: str) -> Profile | None:
        return self.profiles.get(name)

    def page(self, name: str, create: bool = False) -> Profile | None:
        if name not in self.profiles and create:
            self.profiles[name] = Profile(name=name)
        return self.profiles.get(name)

    def delete(self, name: str) -> None:
        self.profiles.pop(name, None)
        if self.active == name:
            self.active = ""

    def copy(self, source: str, target: str) -> Profile | None:
        origin = self.profiles.get(source)
        if origin is None or not target.strip():
            return None
        clone = Profile(
            name=target,
            note=f"复制自 {source}",
            strict=origin.strict,
            locked_buildings=list(origin.locked_buildings),
            build_order=[
                Step(step.name, step.target_level, step.mode, step.enhance) for step in origin.build_order
            ],
            allow_unknown=origin.allow_unknown,
        )
        self.profiles[target] = clone
        return clone

    def unique_name(self, base: str) -> str:
        base = base.strip() or "方案"
        if base not in self.profiles:
            return base
        index = 2
        while f"{base}{index}" in self.profiles:
            index += 1
        return f"{base}{index}"

    # ---------------- 给升级模块用 ----------------
    def order(self) -> list[str]:
        profile = self.active_profile()
        return profile.order_names() if profile else []

    def targets(self) -> dict[str, int]:
        profile = self.active_profile()
        return profile.targets() if profile else {}

    def modes(self) -> dict[str, str]:
        profile = self.active_profile()
        return profile.modes() if profile else {}

    def allow_unknown(self) -> bool:
        profile = self.active_profile()
        return bool(profile.allow_unknown) if profile else False

    def locked(self, extra: list[str] | None = None) -> list[str]:
        profile = self.active_profile()
        merged = list(profile.locked_buildings) if profile else []
        merged += list(extra or [])
        return merged

    def strict(self) -> bool:
        profile = self.active_profile()
        return bool(profile.strict) if profile else False
