"""项目路径集中管理。"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _default_root() -> Path:
    """打包成 exe 后，数据目录放在 exe 旁边（可写、方便换标定）。

    PyInstaller 会把包塞进 exe 同目录的 _internal/，而 assets/config 是
    随压缩包解压到 exe 旁边的；所以打包态不能用 __file__ 推项目根。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


ROOT = Path(os.environ.get("ILAFK_ROOT") or _default_root())

CONFIG_DIR = ROOT / "config"
ASSETS = ROOT / "assets"
TEMPLATES = ASSETS / "templates"
REGIONS_FILE = ASSETS / "regions.toml"
UI_MAP_FILE = ASSETS / "ui_map.toml"

LOG_DIR = ROOT / "logs"
DATA_DIR = ROOT / "data"
REPORT_DIR = ROOT / "reports"
STATE_FILE = ROOT / "state.json"


def ensure_dirs() -> None:
    for path in (TEMPLATES, LOG_DIR, DATA_DIR, REPORT_DIR):
        path.mkdir(parents=True, exist_ok=True)
