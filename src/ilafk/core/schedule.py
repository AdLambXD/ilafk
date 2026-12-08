"""调度：非均匀间隔 + 指数退避。"""

from __future__ import annotations

import random
import time


class Ticker:
    """每个模块一个，避免固定节奏（固定节奏本身就容易被看出来）。"""

    def __init__(
        self,
        interval_s: float,
        jitter: float = 0.35,
        backoff_factor: float = 1.7,
        backoff_max: float = 180.0,
    ) -> None:
        self.base_interval = max(0.2, float(interval_s))
        self.jitter = jitter
        self.backoff_factor = backoff_factor
        self.backoff_max = backoff_max
        self.rng = random.Random()
        self._next = 0.0
        self._backoff = 1.0

    def due(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self._next == 0.0:
            self._next = now
        return now >= self._next

    def reset(self, success: bool = True) -> None:
        if success:
            self._backoff = 1.0
        else:
            self._backoff = min(self.backoff_max, self._backoff * self.backoff_factor)
        interval = self.base_interval * self._backoff
        interval *= 1.0 + self.rng.uniform(-self.jitter, self.jitter)
        self._next = time.monotonic() + max(0.2, interval)

    def skip(self, seconds: float) -> None:
        self._next = time.monotonic() + max(0.0, seconds)

    def next_in(self, now: float | None = None) -> float:
        """还有多少秒到期（给 HUD 显示用）。"""
        now = time.monotonic() if now is None else now
        return max(0.0, self._next - now)

    @property
    def backoff(self) -> float:
        return self._backoff
