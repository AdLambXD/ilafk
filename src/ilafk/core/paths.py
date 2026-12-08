"""项目路径集中管理。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("ILAFK_ROOT") or Path(__file__).resolve().parents[3])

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
