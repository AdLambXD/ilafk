"""会话录像：定时把画面帧和元数据落盘，给「影子模式」攒数据。

用法：
    uv run ilafk session                      # 每 2 秒一帧，存到 data/sessions/session_<时间戳>/
    uv run ilafk session --interval 1.0       # 每 1 秒一帧
    uv run ilafk session --format jpg         # 存 jpg（体积约为 png 的 1/6，识别分数几乎不掉）
    uv run ilafk session --format jpg --quality 92
    uv run ilafk session --max-gb 8 --out D:\\sessions
    uv run ilafk session --seconds 60         # 录 60 秒自动停
    Ctrl+C 停止（会先写完 manifest.json 再退）

产物：
    session_20261210_153000/
      frame_00001.png ...   全分辨率画面（BGR PNG；--format jpg 则是 .jpg）
      meta.jsonl            每行一帧 {ts, index, file, page, score, state, w, h}
      manifest.json         {started_at, ended_at, frames, interval_s, format, quality, version, config_snapshot}

这里只负责存帧和记录，不做任何业务判断（不点、不升级、不做决策）。
页面标签只是给数据事后筛选用，识别不出来就记 unknown。
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import IO, Any

import cv2
import numpy as np

from .. import __version__
from ..core.capture import Capturer, Frame
from ..core.config import Config
from ..core.logging import setup_logging
from ..core.pages import PageDetector
from ..core.paths import DATA_DIR, LOG_DIR, ensure_dirs
from ..core.vision import save_png
from ..core.window import WindowLocator

log = logging.getLogger("ilafk.session")

DEFAULT_INTERVAL = 2.0
DEFAULT_MAX_GB = 8.0
DEFAULT_FORMAT = "png"
DEFAULT_QUALITY = 92

SUFFIX = {"png": ".png", "jpg": ".jpg"}


def save_jpg(path: Path, image: np.ndarray, quality: int = DEFAULT_QUALITY) -> None:
    """JPEG 落盘：2560x1600 一帧约 0.7MB（png 约 4.6MB），识别分数几乎不掉。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    params = [int(cv2.IMWRITE_JPEG_QUALITY), max(1, min(100, int(quality)))]
    ok, buf = cv2.imencode(".jpg", image, params)
    if not ok:
        raise OSError("JPEG 编码失败")
    buf.tofile(str(path))


def save_frame(path: Path, image: np.ndarray, fmt: str = DEFAULT_FORMAT, quality: int = DEFAULT_QUALITY) -> None:
    if fmt == "jpg":
        save_jpg(path, image, quality)
    else:
        save_png(path, image)



def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for entry in path.rglob("*"):
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except OSError:
            continue
    return total


class SessionRecorder:
    """定时抓帧 -> PNG/JPG + meta.jsonl，结束时写 manifest.json。

    只存不判：不做任何业务决策。抓帧/写盘失败都只记 warning，进程继续跑。
    时钟和 sleep 可注入，测试里不用真的等 2 秒。
    """

    def __init__(
        self,
        root: Path,
        grab: Callable[[], Frame | None],
        *,
        interval: float = DEFAULT_INTERVAL,
        max_gb: float = DEFAULT_MAX_GB,
        format: str = DEFAULT_FORMAT,
        quality: int = DEFAULT_QUALITY,
        labeler: Callable[[Frame], tuple[str, float]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        config_snapshot: dict[str, Any] | None = None,
    ) -> None:
        fmt = str(format).lower().lstrip(".")
        if fmt not in SUFFIX:
            raise ValueError(f"不支持的格式: {format}（可选 {', '.join(SUFFIX)}）")
        self.root = Path(root)
        self.grab = grab
        self.interval = max(0.05, float(interval))
        self.max_gb = float(max_gb)
        self.format = fmt
        self.quality = max(1, min(100, int(quality)))
        self.labeler = labeler
        self.clock = clock
        self.sleep = sleep
        self.config_snapshot = dict(config_snapshot or {})

        self.session_dir: Path | None = None
        self.started_at = ""
        self.ended_at = ""
        self.frames = 0
        self.failures = 0
        self._meta: IO[str] | None = None
        self._stop = threading.Event()

    # ---------------- 生命周期 ----------------
    def start(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = self.root / f"session_{stamp}"
        suffix = 1
        while path.exists():  # 同一秒内重复启动也不覆盖
            path = self.root / f"session_{stamp}_{suffix}"
            suffix += 1
        path.mkdir(parents=True)
        self.session_dir = path
        self.started_at = _now_iso()
        self._meta = (path / "meta.jsonl").open("a", encoding="utf-8")
        return path

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        """收尾：关 meta、写 manifest（可重复调用）。"""
        self._stop.set()
        if self._meta is not None:
            try:
                self._meta.close()
            except OSError:  # pragma: no cover
                pass
            self._meta = None
        if self.session_dir is None:
            return
        self.ended_at = _now_iso()
        manifest = {
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "frames": self.frames,
            "interval_s": self.interval,
            "format": self.format,
            "quality": self.quality,
            "version": __version__,
            "config_snapshot": self.config_snapshot,
        }
        path = self.session_dir / "manifest.json"
        try:
            path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            log.warning("manifest 写入失败: %s", exc)

    # ---------------- 单帧 ----------------
    def capture(self) -> int | None:
        """抓一帧并落盘，成功返回帧序号，失败返回 None（不抛异常）。"""
        if self.session_dir is None or self._meta is None:
            raise RuntimeError("先调用 start()")
        try:
            frame = self.grab()
        except Exception as exc:  # 抓帧后端抽风也不能让录像停
            log.warning("抓帧异常: %s", exc)
            self.failures += 1
            return None
        if frame is None:
            self.failures += 1
            log.warning("抓帧失败，跳过本轮")
            return None

        index = self.frames + 1
        image_path = self.session_dir / f"frame_{index:05d}{SUFFIX[self.format]}"
        page, score = self._label(frame)
        meta = {
            "ts": float(frame.ts) if frame.ts else round(time.time(), 3),
            "index": index,
            "file": image_path.name,
            "page": page,
            "score": round(float(score), 4),
            "state": "blank" if frame.blank() else "ok",
            "w": int(frame.width),
            "h": int(frame.height),
        }
        try:
            save_frame(image_path, frame.image, self.format, self.quality)
            if not image_path.exists():
                raise OSError(f"{image_path.suffix} 没写出来")
            self._meta.write(json.dumps(meta, ensure_ascii=False) + "\n")
            self._meta.flush()
        except Exception as exc:
            self.failures += 1
            log.warning("第 %d 帧写入失败，跳过: %s", index, exc)
            try:
                image_path.unlink(missing_ok=True)
            except OSError:  # pragma: no cover
                pass
            return None

        self.frames = index
        self._prune()
        return index

    def _label(self, frame: Frame) -> tuple[str, float]:
        if self.labeler is None:
            return "unknown", 0.0
        try:
            page, score = self.labeler(frame)
            return str(page), float(score)
        except Exception as exc:  # 标签失败不影响存帧
            log.warning("页面识别失败，按 unknown 记录: %s", exc)
            return "unknown", 0.0

    # ---------------- 容量 ----------------
    def _prune(self) -> None:
        """按会话目录最旧优先删；当前正在写的会话永远不删。"""
        limit = int(self.max_gb * 1024**3)
        if limit <= 0:  # 0/负数 = 不限
            return
        total = _dir_size(self.root)
        if total <= limit:
            return
        current = self.session_dir.resolve() if self.session_dir else None
        for path in sorted(p for p in self.root.iterdir() if p.is_dir() and p.name.startswith("session_")):
            if current is not None and path.resolve() == current:
                continue
            size = _dir_size(path)
            shutil.rmtree(path, ignore_errors=True)
            total -= size
            log.info("超过上限 %.2fGB，已删除最旧会话 %s", self.max_gb, path.name)
            if total <= limit:
                return
        if total > limit:
            log.warning("会话目录已超过 %.2fGB，但只剩当前会话，停止清理", self.max_gb)

    # ---------------- 主循环 ----------------
    def run(self, max_frames: int | None = None, duration: float | None = None) -> Path:
        """录到 Ctrl+C / stop() / max_frames / duration 为止，返回会话目录。"""
        path = self.start()
        log.info("开始录像: %s（间隔 %.1fs，上限 %.2fGB）", path, self.interval, self.max_gb)
        deadline = self.clock() + float(duration) if duration else None
        attempts = 0
        try:
            while not self._stop.is_set():
                if max_frames is not None and attempts >= max_frames:
                    break
                if deadline is not None and self.clock() >= deadline:
                    break
                attempts += 1
                self.capture()
                if max_frames is not None and attempts >= max_frames:
                    break
                if deadline is not None and self.clock() >= deadline:
                    break
                self.sleep(self.interval)
        except KeyboardInterrupt:
            log.info("收到 Ctrl+C，正在收尾")
        finally:
            self.close()
        log.info("录像结束: %s 共 %d 帧（失败 %d 次）", path, self.frames, self.failures)
        return path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ilafk session",
        description="会话录像：定时存帧 + 元数据（影子模式数据），Ctrl+C 收尾",
    )
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL, help="每隔多少秒存一帧（默认 2.0）")
    parser.add_argument(
        "--max-gb", type=float, default=DEFAULT_MAX_GB, help="会话目录总大小上限，超出按最旧会话删除（默认 8.0）"
    )
    parser.add_argument(
        "--format",
        choices=sorted(SUFFIX),
        default=DEFAULT_FORMAT,
        help="帧格式：png（无损，约 4.6MB/帧）或 jpg（约 0.7MB/帧，默认 png）",
    )
    parser.add_argument(
        "--quality", type=int, default=DEFAULT_QUALITY, help="jpg 质量 1~100（默认 92，仅 --format jpg 生效）"
    )
    parser.add_argument("--out", default=None, help="会话根目录（默认 data/sessions）")
    parser.add_argument("--seconds", type=float, default=0.0, help="录多少秒后自动停（0 = 一直录到 Ctrl+C）")
    parser.add_argument("--no-detect", action="store_true", help="不做页面识别，page 一律记 unknown")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    ensure_dirs()
    cfg = Config()
    setup_logging(LOG_DIR, cfg.app.get("log", {}).get("level", "INFO"))

    root = Path(args.out) if args.out else DATA_DIR / "sessions"
    window_cfg = cfg.app.get("window", {})
    capture_cfg = cfg.app.get("capture", {})
    backends = list(capture_cfg.get("backends", ["printwindow", "mss"]))

    locator = WindowLocator(window_cfg.get("process", "infinite_lagrange_cn.exe"), window_cfg.get("title", ""))
    window = locator.find(force=True)
    if window is None:
        print("找不到游戏窗口")
        return 1
    width, height = window.size
    print(f"窗口: {window.title} {width}x{height} dpi={window.dpi}")

    detector: PageDetector | None = None
    if not args.no_detect:
        try:
            detector = PageDetector()
        except Exception as exc:
            log.warning("页面识别不可用，page 一律记 unknown: %s", exc)

    def label(frame: Frame) -> tuple[str, float]:
        if detector is None:
            return "unknown", 0.0
        det = detector.detect(frame, None)
        return det.kind.value, det.score

    capturer = Capturer(backends)
    recorder = SessionRecorder(
        root,
        lambda: capturer.grab(window),
        interval=args.interval,
        max_gb=args.max_gb,
        format=args.format,
        quality=args.quality,
        labeler=label if detector is not None else None,
        config_snapshot={
            "interval_s": args.interval,
            "max_gb": args.max_gb,
            "format": args.format,
            "quality": args.quality,
            "out": str(root),
            "detect": detector is not None,
            "capture_backends": backends,
            "window": {
                "process": window_cfg.get("process", "infinite_lagrange_cn.exe"),
                "title": window.title,
                "size": [width, height],
                "dpi": window.dpi,
            },
        },
    )
    suffix = f"质量 {recorder.quality}" if recorder.format == "jpg" else "无损"
    print(f"输出: {root}（格式 {recorder.format}，{suffix}）")
    try:
        path = recorder.run(duration=args.seconds or None)
    finally:
        capturer.close()
    print(f"已保存 {recorder.frames} 帧（失败 {recorder.failures} 次） -> {path}")
    print(f"清单: {path / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
