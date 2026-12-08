"""配置读写（TOML）。"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

from .paths import CONFIG_DIR, REGIONS_FILE

log = logging.getLogger(__name__)

SECTIONS = ("app", "hotkeys", "human", "upgrade", "profiles", "mines")


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        tomli_w.dump(data, fh)


class Config:
    """按文件分段的配置；改配置不需要重启（下次读取自动生效）。"""

    def __init__(self, root: Path | None = None, auto_reload: bool = True) -> None:
        self.root = root or CONFIG_DIR
        self.auto_reload = auto_reload
        self._cache: dict[str, tuple[float, dict]] = {}
        self.sections: dict[str, dict] = {}
        for name in SECTIONS:
            self.sections[name] = self.get(name)

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.toml"

    def get(self, name: str) -> dict[str, Any]:
        path = self._path(name)
        if not path.exists():
            return {}
        mtime = path.stat().st_mtime
        cached = self._cache.get(name)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            data = _read(path)
        except Exception as exc:
            log.error("配置解析失败 %s: %s", path.name, exc)
            return cached[1] if cached else {}
        self._cache[name] = (mtime, data)
        return data

    def reload(self) -> None:
        for name in SECTIONS:
            self.sections[name] = self.get(name)

    def set(self, name: str, data: dict[str, Any]) -> None:
        _write(self._path(name), data)
        self._cache.pop(name, None)
        self.sections[name] = self.get(name)

    # ---------------- 常用快捷方式 ----------------
    @property
    def app(self) -> dict:
        return self.get("app")

    @property
    def hotkeys(self) -> dict:
        return self.get("hotkeys")

    @property
    def human(self) -> dict:
        return self.get("human")

    @property
    def upgrade(self) -> dict:
        return self.get("upgrade")

    @property
    def profiles(self) -> dict:
        return self.get("profiles")

    @property
    def mines(self) -> dict:
        return self.get("mines")

    def region(self, name: str) -> list[float] | None:
        regions = _read(REGIONS_FILE)
        value = regions.get(name)
        if isinstance(value, dict):
            value = value.get("box")
        if isinstance(value, list) and len(value) == 4:
            return [float(v) for v in value]
        return None

    def save_region(self, name: str, box: list[float], template: str | None = None) -> None:
        regions = _read(REGIONS_FILE)
        entry: dict[str, Any] = {"box": [round(float(v), 6) for v in box]}
        if template:
            entry["template"] = template
        regions[name] = entry
        _write(REGIONS_FILE, regions)
