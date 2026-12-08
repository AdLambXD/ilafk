"""状态持久化（原子写）。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from .paths import STATE_FILE

log = logging.getLogger(__name__)


class StateStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or STATE_FILE
        self.data: dict[str, Any] = {}
        self.load()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.data = {}
            return self.data
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("状态文件损坏，已重置: %s", exc)
            self.data = {}
        return self.data

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, flush: bool = False) -> None:
        self.data[key] = value
        if flush:
            self.save()

    def update(self, values: dict[str, Any], flush: bool = False) -> None:
        self.data.update(values)
        if flush:
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
