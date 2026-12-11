"""按钮能不能点：按橙色实心块判定（界面知识，不是业务判断）。

为什么不用固定框：建筑详情左侧信息面板的属性行数不一样（主力舰生产线 2 行、
通用港口3 3 行），面板一高，橙色按钮就整体往下挪一行，固定框会正好落在按钮下面。
所以只在"搜索区"里按颜色找实心橙色长条。

阈值来自旧 `modules/upgrade.py` 的真机实测（2026-12-07）：
可点 —— 升级 0.64、强化 0.65；不可点 —— 0.00~0.03。
"""

from __future__ import annotations

import cv2
import numpy as np

from .observation import ButtonState

# 橙色按钮的 HSV 区间（OpenCV: H 0~180）。
ORANGE_LO = (10, 120, 150)
ORANGE_HI = (30, 255, 255)

# 红色字（扩建条件未满足、资源不足）——两段是因为红色跨过 H=0。
RED_LO_A = (0, 140, 110)
RED_HI_A = (8, 255, 255)
RED_LO_B = (172, 140, 110)
RED_HI_B = (180, 255, 255)

# 橙色像素占比下限：低于这个数就是灰按钮（点不动）。
RATIO_MIN = 0.15

# 实心橙色块的最小形状：圆角长条按钮，宽高比 1.8~9、填充率 55%+。
# 「等级达到上限」这类文字是单个字块（宽高比≈1、填充率低），会被滤掉。
BUTTON_MIN_AREA = 3000
BUTTON_MIN_W = 80
BUTTON_MIN_H = 30
BUTTON_RATIO = (1.8, 9.0)
BUTTON_MIN_FILL = 0.55

# 归一化搜索区（真机 2560x1600 实测）。
LEVEL_SEARCH = (0.10, 0.30, 0.36, 0.80)      # 详情页左侧「升级 / 建造」
ENHANCE_SEARCH = (0.34, 0.80, 0.78, 0.995)   # 详情页底部「强化」


def pick_button_box(stats: list[tuple[int, int, int, int, int]]) -> tuple[int, int, int, int] | None:
    """从橙色连通域里挑「实心宽按钮」，返回相对坐标 (x, y, w, h)。

    stats 是 `cv2.connectedComponentsWithStats` 的 (x, y, w, h, area)。
    """
    best: tuple[int, int, int, int, int] | None = None
    for x, y, w, h, area in stats:
        if area < BUTTON_MIN_AREA or w < BUTTON_MIN_W or h < BUTTON_MIN_H:
            continue
        ratio = w / max(1, h)
        fill = area / float(w * h)
        if not BUTTON_RATIO[0] <= ratio <= BUTTON_RATIO[1] or fill < BUTTON_MIN_FILL:
            continue
        if best is None or area > best[4]:
            best = (x, y, w, h, area)
    return None if best is None else best[:4]


def ratio(image: np.ndarray, hsv_lo, hsv_hi, box: tuple[int, int, int, int] | None = None) -> float:
    """框内落在 HSV 区间的像素占比；框为空返回 0.0。"""
    roi = image if box is None else image[max(0, box[1]) : max(0, box[3]), max(0, box[0]) : max(0, box[2])]
    if roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_lo, np.uint8), np.array(hsv_hi, np.uint8))
    return float(np.count_nonzero(mask)) / float(mask.size)


def orange_ratio(image: np.ndarray, box: tuple[int, int, int, int] | None = None) -> float:
    return ratio(image, ORANGE_LO, ORANGE_HI, box)


def red_ratio(image: np.ndarray, box: tuple[int, int, int, int] | None = None) -> float:
    """红色文字占比：扩建条件没满足、资源不足都靠它判。"""
    roi = image if box is None else image[max(0, box[1]) : max(0, box[3]), max(0, box[0]) : max(0, box[2])]
    if roi.size == 0:
        return 0.0
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(RED_LO_A, np.uint8), np.array(RED_HI_A, np.uint8))
    mask |= cv2.inRange(hsv, np.array(RED_LO_B, np.uint8), np.array(RED_HI_B, np.uint8))
    return float(np.count_nonzero(mask)) / float(mask.size)


def find_solid_button(
    image: np.ndarray, search: tuple[float, float, float, float]
) -> tuple[int, int, int, int] | None:
    """在归一化搜索区里找实心橙色按钮，返回像素坐标 (x1, y1, x2, y2)。"""
    height, width = image.shape[:2]
    x0, y0 = int(search[0] * width), int(search[1] * height)
    x1, y1 = int(search[2] * width), int(search[3] * height)
    roi = image[max(0, y0) : max(0, y1), max(0, x0) : max(0, x1)]
    if roi.size == 0:
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(ORANGE_LO, np.uint8), np.array(ORANGE_HI, np.uint8))
    count, _labels, stats, _centers = cv2.connectedComponentsWithStats(mask, 8)
    boxes = [tuple(int(v) for v in stats[i]) for i in range(1, count)]
    box = pick_button_box(boxes)
    if box is None:
        return None
    bx, by, bw, bh = box
    return (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)


def button_state(
    image: np.ndarray,
    search: tuple[float, float, float, float],
    fallback_box: tuple[float, float, float, float] | None = None,
    min_ratio: float = RATIO_MIN,
) -> ButtonState:
    """读一个橙色按钮的状态。

    先按颜色在 `search` 区里找；找不到再用 `fallback_box`（归一化，
    `ui.toml` 里的标定框）量橙色占比。两种都读不出来时
    `enabled=None`（看不出灰/亮），调用方必须按"不确定"处理，不能默认能点。
    """
    height, width = image.shape[:2]
    found = find_solid_button(image, search)
    if found is not None:
        x1, y1, x2, y2 = found
        return ButtonState(
            present=True,
            enabled=True,
            box=(x1 / width, y1 / height, x2 / width, y2 / height),
        )
    if fallback_box is None:
        return ButtonState(present=False, enabled=None)
    box = (
        int(fallback_box[0] * width),
        int(fallback_box[1] * height),
        int(fallback_box[2] * width),
        int(fallback_box[3] * height),
    )
    got = orange_ratio(image, box)
    return ButtonState(
        present=got >= min_ratio,
        enabled=got >= min_ratio,
        box=fallback_box,
    )
