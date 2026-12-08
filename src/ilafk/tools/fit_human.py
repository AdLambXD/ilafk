"""用录制的真实鼠标数据拟合拟人参数，写回 config/human.toml。

指标：
  - Fitts 时长模型 a、b
  - 轨迹弯曲度（最大离弦距离 / 弦长）
  - 点击按住时长
  - 动作间隔（近似反应时间）
  - 轨迹抖动幅度
"""

from __future__ import annotations

import itertools
import json
import math
import sys
from pathlib import Path

import tomli_w

from ..core.paths import CONFIG_DIR, DATA_DIR


def load_events(path: Path) -> list[dict]:
    events: list[dict] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def build_segments(events: list[dict], gap: float = 0.25) -> list[list[dict]]:
    segments: list[list[dict]] = []
    current: list[dict] = []
    for event in events:
        if event["k"] != "mouse-move":
            if current:
                segments.append(current)
                current = []
            continue
        if current and event["t"] - current[-1]["t"] > gap:
            segments.append(current)
            current = []
        current.append(event)
    if current:
        segments.append(current)
    return segments


def curvature(points: list[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    x1, y1 = points[0]
    x2, y2 = points[-1]
    dx, dy = x2 - x1, y2 - y1
    norm = math.hypot(dx, dy)
    if norm < 1e-6:
        return 0.0
    max_dev = 0.0
    for px, py in points:
        dev = abs(dy * (px - x1) - dx * (py - y1)) / norm
        max_dev = max(max_dev, dev)
    return max_dev / norm


def fit() -> dict:
    sample_dir = DATA_DIR / "human_samples"
    files = sorted(sample_dir.glob("session_*.jsonl")) if sample_dir.exists() else []
    if not files:
        raise SystemExit("没有录制数据，先运行: uv run ilafk record 120")

    segments: list[list[dict]] = []
    holds: list[float] = []
    action_gaps: list[float] = []
    for path in files:
        events = load_events(path)
        segments.extend(build_segments(events))
        # 点击按住时长
        down_ts = None
        for event in events:
            if event["k"] == "mouse-left-down":
                down_ts = event["t"]
            elif event["k"] == "mouse-left-up" and down_ts is not None:
                holds.append(event["t"] - down_ts)
                down_ts = None
        # 动作间隔
        stamps = [e["t"] for e in events if e["k"] in ("mouse-left-down", "mouse-wheel", "key-down")]
        action_gaps.extend(b - a for a, b in itertools.pairwise(stamps) if 0 < b - a < 3.0)

    usable = []
    for seg in segments:
        if len(seg) < 4:
            continue
        points = [(e["x"], e["y"]) for e in seg]
        distance = math.hypot(points[-1][0] - points[0][0], points[-1][1] - points[0][1])
        duration = seg[-1]["t"] - seg[0]["t"]
        if distance < 40 or duration <= 0.02:
            continue
        usable.append((distance, duration, curvature(points)))

    if len(usable) < 5:
        raise SystemExit("有效轨迹太少，多录一会儿（建议 120 秒以上，动作大一点）")

    # 最小二乘拟合 T = a + b * log2(D/20 + 1)
    xs = [math.log2(d / 20.0 + 1.0) for d, _, _ in usable]
    ys = [t for _, t, _ in usable]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    var_x = sum((x - mean_x) ** 2 for x in xs)
    b = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / var_x if var_x > 1e-9 else 0.12
    a = mean_y - b * mean_x
    b = max(0.03, min(0.4, b))
    a = max(0.02, min(0.3, a))

    curves = sorted(c for _, _, c in usable)
    bow_mid = curves[len(curves) // 2]
    bow = (max(0.02, bow_mid * 0.6), max(0.06, bow_mid * 1.6))

    hold_sorted = sorted(holds) or [0.09]
    click_hold = (
        int(max(30, hold_sorted[len(hold_sorted) // 5] * 1000)),
        int(max(50, hold_sorted[-max(1, len(hold_sorted) // 5)] * 1000)),
    )

    gaps = sorted(g for g in action_gaps if 0.05 < g < 2.5) or [0.3]
    reaction = (
        int(max(80, gaps[len(gaps) // 5] * 1000)),
        int(max(150, gaps[-max(1, len(gaps) // 5)] * 1000)),
    )

    speeds = [d / t for d, t, _ in usable]
    speed = sorted(speeds)[len(speeds) // 2] / 900.0
    speed = max(0.6, min(1.6, speed))

    profile = {
        "speed": round(speed, 3),
        "bezier_bow": [round(bow[0], 3), round(bow[1], 3)],
        "tremor_px": 0.7,
        "tremor_hz": 9.0,
        "overshoot_prob": 0.12,
        "overshoot_px": [2, 6],
        "click_hold_ms": list(click_hold),
        "reaction_ms": list(reaction),
        "pause_prob": 0.15,
        "micro_move_s": [20.0, 90.0],
        "fatigue_per_hour": 0.08,
    }
    return {
        "samples": len(usable),
        "fitts": {"a": round(a, 4), "b": round(b, 4)},
        "profile": profile,
    }


def main() -> int:
    result = fit()
    path = CONFIG_DIR / "human.toml"
    import tomllib

    with path.open("rb") as fh:
        data = tomllib.load(fh)
    data.setdefault("fitted", {})
    data["fitted"] = {"enabled": True, **result}
    with path.open("wb") as fh:
        tomli_w.dump(data, fh)
    print(f"拟合完成：使用 {result['samples']} 段轨迹")
    print(f"  Fitts a={result['fitts']['a']} b={result['fitts']['b']}")
    print(f"  参数: {result['profile']}")
    print(f"已写入 {path}（fitted.enabled = true）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
