"""录制真实鼠标/键盘轨迹，用于拟人参数标定。

用法：
    uv run ilafk record 120
说明：
    运行后请像平常一样操作（移动、点击、滚动、打字），
    不要刻意放慢或加速。数据写到 data/human_samples/。
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

from ..core.paths import DATA_DIR, ensure_dirs
from ..core.safety import RealInputWatcher


def main(seconds: int = 90) -> int:
    ensure_dirs()
    out_dir = DATA_DIR / "human_samples"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"session_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"

    events: list[dict] = []
    last_emit = 0.0

    def on_event(kind: str, detail: str) -> None:
        nonlocal last_emit
        now = time.perf_counter()
        # 限流：鼠标移动最多 200Hz，避免钩子回调拖慢手感
        if kind == "mouse-move" and now - last_emit < 0.005:
            return
        last_emit = now
        record = {"t": round(now, 4), "k": kind}
        if kind.startswith("mouse") and "," in detail:
            x, y = detail.split(",", 1)
            record["x"] = int(x)
            record["y"] = int(y)
        elif kind == "key-down":
            record["vk"] = int(detail or 0)
        events.append(record)

    watcher = RealInputWatcher(on_event=on_event)
    watcher.start()
    print(f"开始录制 {seconds} 秒 —— 请正常操作鼠标键盘（移动/点击/滚动）")
    print("不要刻意放慢，也不要碰这个窗口。")
    start = time.perf_counter()
    try:
        while True:
            elapsed = time.perf_counter() - start
            if elapsed >= seconds:
                break
            time.sleep(0.2)
            print(f"\r剩余 {max(0, seconds - elapsed):5.1f}s  已记录 {len(events):6d} 条", end="")
    except KeyboardInterrupt:
        print("\n提前结束")
    finally:
        watcher.stop()

    with path.open("w", encoding="utf-8") as fh:
        for record in events:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"\n已保存 {len(events)} 条 -> {path}")
    print("下一步：uv run ilafk fit")
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 90))
