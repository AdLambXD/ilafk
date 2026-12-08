"""归一化坐标与裁剪框工具。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Box:
    """归一化矩形（0~1），跨分辨率复用。"""

    x1: float
    y1: float
    x2: float
    y2: float

    def to_px(self, width: int, height: int) -> tuple[int, int, int, int]:
        return (
            int(round(self.x1 * width)),
            int(round(self.y1 * height)),
            int(round(self.x2 * width)),
            int(round(self.y2 * height)),
        )

    @property
    def center(self) -> tuple[float, float]:
        return (self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0

    @classmethod
    def from_px(cls, x1: int, y1: int, x2: int, y2: int, width: int, height: int) -> "Box":
        return cls(x1 / width, y1 / height, x2 / width, y2 / height)

    @classmethod
    def from_list(cls, values: list[float]) -> "Box":
        if len(values) != 4:
            raise ValueError(f"Box 需要 4 个值，收到 {values!r}")
        return cls(*(float(v) for v in values))

    def as_list(self) -> list[float]:
        return [round(self.x1, 6), round(self.y1, 6), round(self.x2, 6), round(self.y2, 6)]


def px_to_norm(x: int, y: int, width: int, height: int) -> tuple[float, float]:
    return x / max(1, width), y / max(1, height)


def norm_to_px(nx: float, ny: float, width: int, height: int) -> tuple[int, int]:
    return int(round(nx * (width - 1))), int(round(ny * (height - 1)))
