"""星图上的矿点图标识别（只读）。

游戏里矿点（资源点）在星图上画成一个亮绿色的小图标：两个折角括号 + 一个箭头。
它同时出现在两处：

  1. 单独一个，外面套一圈深色圆底 —— 一个矿点；
  2. 贴在「计划圈」方块的左上角 —— 表示这个圈里有矿。

图标本身很小（2560×1600 下大约 16×10 像素），所以这里的做法是
「颜色掩码 + 连通域形状过滤」，不做模板匹配 —— 模板在 8~20 像素这个尺寸上
对缩放和抗锯齿太敏感，实测漏检率很高。

等级数字不在图标上：放大到一定档位后数字才出现在图标旁边，
缩得太远时游戏根本不画。所以 level 允许为 None，扫描结果照常输出坐标。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np

log = logging.getLogger(__name__)

# 尺寸阈值标定用的参考分辨率（真机 2560×1600 下量出来的像素值）。
# 换分辨率时把 scale 传成「实际宽度 / REF_WIDTH」，不要指望阈值自己变。
REF_WIDTH = 2560.0

# 判定「亮绿」：在 BGR 三通道上直接算，比 HSV 更抗压缩噪声
GREEN_MIN_V = 110
GREEN_R_MARGIN = 34
GREEN_B_MARGIN = 20

# 图标尺寸（参考分辨率下的像素）。
# 同一档缩放下图标会分成两种大小：单独一个大一点（约 20×12），
# 贴在计划圈角落上的小一点（约 10×8），所以范围给宽。
ICON_W_MIN, ICON_W_MAX = 6, 44
ICON_H_MIN, ICON_H_MAX = 4, 28
# 图标常被拆成两块（折角括号 + 箭头），两块之间只隔 1~3 像素。
# 合并阈值按「框之间的缝隙不超过这么多像素」算，和缩放无关。
MERGE_GAP_PX = 3


@dataclass
class Icon:
    """屏幕坐标系里的矿点图标。"""

    x: int
    y: int
    w: int
    h: int
    area: int = 0

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    @property
    def size(self) -> int:
        return max(self.w, self.h)


@dataclass
class MineSite:
    """一个矿点：图标位置 + 可能的等级。"""

    x: int
    y: int
    w: int
    h: int
    level: int | None = None
    level_score: float = 0.0
    icons: int = 1
    extra: dict = field(default_factory=dict)

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2


def green_mask(image: np.ndarray) -> np.ndarray:
    """亮绿像素掩码（uint8，0/255）。"""
    b = image[:, :, 0].astype(np.int16)
    g = image[:, :, 1].astype(np.int16)
    r = image[:, :, 2].astype(np.int16)
    mask = (g >= GREEN_MIN_V) & (g - r >= GREEN_R_MARGIN) & (g - b >= GREEN_B_MARGIN)
    out = mask.astype(np.uint8) * 255
    out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    return out


def find_icons(
    image: np.ndarray,
    ui_boxes: list[tuple[int, int, int, int]] | None = None,
    scale: float = 1.0,
) -> list[Icon]:
    """找出画面里所有像矿点图标的绿色小块。

    ui_boxes 是像素坐标的排除区；scale 是相对 REF_WIDTH 的缩放系数
    （真机全屏帧直接传 width / markers.REF_WIDTH）。
    """
    if image is None or image.size == 0:
        return []
    scale = max(0.25, float(scale))
    w_min, w_max = ICON_W_MIN * scale, ICON_W_MAX * scale
    h_min, h_max = ICON_H_MIN * scale, ICON_H_MAX * scale
    area_min = max(10.0, w_min * h_min * 0.5)
    area_max = w_max * h_max * 1.2

    mask = green_mask(image)
    if ui_boxes:
        for x0, y0, x1, y1 in ui_boxes:
            mask[max(0, y0) : max(0, y1), max(0, x0) : max(0, x1)] = 0

    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    icons: list[Icon] = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index])
        if not (w_min <= w <= w_max and h_min <= h <= h_max):
            continue
        if not (area_min <= area <= area_max):
            continue
        aspect = w / max(1, h)
        if not 0.8 <= aspect <= 3.4:
            continue
        if not 0.22 <= area / (w * h) <= 0.99:
            continue
        icons.append(Icon(x=x, y=y, w=w, h=h, area=area))
    return merge_nearby(icons)


def merge_nearby(icons: list[Icon], gap: int = MERGE_GAP_PX) -> list[Icon]:
    """把被拆成两三块的同一个小图标合并成一个。

    同一图标的两块只隔 1~3 像素，而不同矿点之间至少隔开十几像素，
    所以只要「两个框之间的缝隙不超过 gap」就并起来。这个判定跟缩放无关。
    """
    if not icons:
        return []
    remaining = sorted(icons, key=lambda i: (i.x, i.y))
    merged: list[Icon] = []
    while remaining:
        base = remaining.pop(0)
        x0, y0, x1, y1 = base.x, base.y, base.x + base.w, base.y + base.h
        area = base.area
        changed = True
        while changed:
            changed = False
            keep: list[Icon] = []
            for other in remaining:
                ox0, oy0 = other.x, other.y
                ox1, oy1 = other.x + other.w, other.y + other.h
                if ox0 - x1 <= gap and x0 - ox1 <= gap and oy0 - y1 <= gap and y0 - oy1 <= gap:
                    x0, y0 = min(x0, ox0), min(y0, oy0)
                    x1, y1 = max(x1, ox1), max(y1, oy1)
                    area += other.area
                    changed = True
                else:
                    keep.append(other)
            remaining = keep
        merged.append(Icon(x=x0, y=y0, w=x1 - x0, h=y1 - y0, area=area))
    return merged


def group_sites(icons: list[Icon], link_px: int | None = None) -> list[MineSite]:
    """把挨得很近的图标归成一个矿点。

    同一个矿点（比如带圆底的那个）有时会露出两三个绿色小块；
    而不同矿点之间至少隔开十几像素。默认阈值取图标宽度的 2.5 倍。
    """
    if not icons:
        return []
    if link_px is None:
        typical = int(np.median([i.size for i in icons]))
        link_px = max(4, int(typical * 0.8))
    parent = list(range(len(icons)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(icons)):
        for j in range(i + 1, len(icons)):
            a, b = icons[i], icons[j]
            if abs(a.cx - b.cx) <= link_px and abs(a.cy - b.cy) <= link_px:
                parent[find(i)] = find(j)

    buckets: dict[int, list[Icon]] = {}
    for i, icon in enumerate(icons):
        buckets.setdefault(find(i), []).append(icon)

    sites: list[MineSite] = []
    for group in buckets.values():
        x0 = min(i.x for i in group)
        y0 = min(i.y for i in group)
        x1 = max(i.x + i.w for i in group)
        y1 = max(i.y + i.h for i in group)
        sites.append(
            MineSite(x=x0, y=y0, w=x1 - x0, h=y1 - y0, icons=len(group))
        )
    sites.sort(key=lambda s: (s.cy, s.cx))
    return sites


def default_ui_boxes(width: int, height: int) -> list[tuple[int, int, int, int]]:
    """仓库/界面上的绿色元素所在区域，扫描时排除掉。

    这些比例是按真机 2560×1600 量出来的，其它分辨率按比例缩放。
    """
    def box(fx0: float, fy0: float, fx1: float, fy1: float) -> tuple[int, int, int, int]:
        return (int(fx0 * width), int(fy0 * height), int(fx1 * width), int(fy1 * height))

    return [
        box(0.0, 0.0, 1.0, 0.055),      # 顶部资源条 / 坐标
        box(0.0, 0.05, 0.16, 0.28),     # 左上任务与计划面板
        box(0.86, 0.0, 1.0, 0.22),      # 右上角提示与雷达
        box(0.0, 0.86, 1.0, 1.0),       # 底部页签与舰队栏
        box(0.93, 0.55, 1.0, 0.90),     # 右下角按钮
    ]
