"""影子对比：把一次录像会话逐帧跑一遍新识别，和录像时的旧识别对比（只读）。

用法：
    uv run ilafk shadow data/sessions/session_20261210_153000
    uv run ilafk shadow data/sessions/xxx --limit 30          # 多列几条不一致
    uv run ilafk shadow data/sessions/xxx --json              # 机器可读，含全部不一致帧
    uv run ilafk shadow data/sessions/xxx --max-disagree 0.1  # 不一致 >10% 退出码 2（回归闸门）

两种识别：
    旧 = 录像时 `PageDetector` 写进 meta.jsonl 的 `page` 字段（中文页面名或 unknown）
    新 = 现在的 `ui.Observer.observe(frame)`（英文 slug）

一致的定义是 `page_id(旧中文名) == 新 slug`。两边都认不出来（unknown == unknown）
也算一致：那说明这一页两边都缺，不该算成「新引擎更差」。所以报告里另外单列
`old_unknown` / `new_unknown` 两个数，谁更瞎一眼就能看出来。

只读：不写任何文件，不改会话目录。坏行、缺帧、读不出的图只记 WARN 跳过，整体不失败。
`manifest.json` 缺失也能跑（会话名用目录名）。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..core.capture import Frame
from ..ui.observation import PAGE_UNKNOWN, page_id
from ..ui.observer import Observer

log = logging.getLogger("ilafk.shadow")

# FrameRow 没有 blank 字段（接口固定），黑帧靠这条 note 标记，`summarise` 按它计数。
BLANK_NOTE = "新引擎判为黑帧"


@dataclass(frozen=True)
class FrameRow:
    index: int
    file: str
    old_page: str  # 中文页面名或 "unknown"（原文，不改）
    old_slug: str  # page_id(old_page) 的结果
    new_page: str  # Observation.page（slug）
    new_modal: str | None
    old_score: float
    new_score: float
    agree: bool  # old_slug == new_page
    notes: tuple[str, ...]


@dataclass(frozen=True)
class ShadowReport:
    session: str
    frames: int
    agree: int
    disagree: tuple[FrameRow, ...]
    blank_frames: int
    old_unknown: int
    new_unknown: int


# ---------------------------------------------------------------- 读会话


def _read_image(path: Path) -> np.ndarray | None:
    """读帧文件。本机 `cv2.imread` 打不开中文路径，只能 fromfile + imdecode。"""
    try:
        buffer = np.fromfile(str(path), dtype=np.uint8)
    except OSError as exc:
        log.warning("读不到帧文件 %s: %s", path.name, exc)
        return None
    if buffer.size == 0:
        log.warning("帧文件是空的: %s", path.name)
        return None
    image = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if image is None:
        log.warning("帧文件解不开（不是图？）: %s", path.name)
    return image


def _as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _frame_path(session: Path, meta: dict, index: int) -> Path | None:
    """meta 里的 file 优先；没写 file 就按 index 找 frame_00001.png/.jpg。找不到返回 None。"""
    name = meta.get("file")
    if isinstance(name, str) and name:
        path = session / name
        return path if path.is_file() else None
    if index > 0:
        for suffix in (".png", ".jpg"):
            path = session / f"frame_{index:05d}{suffix}"
            if path.is_file():
                return path
        matches = sorted(candidate for candidate in session.glob(f"frame_{index:05d}.*") if candidate.is_file())
        if matches:
            return matches[0]
    return None


def load_rows(session_dir: Path, observer) -> list[FrameRow]:
    """逐帧：读 meta -> 读图 -> 新识别 -> 和旧标签对比。坏行/缺帧只 WARN 跳过。"""
    session = Path(session_dir)
    meta_path = session / "meta.jsonl"
    if not meta_path.is_file():
        log.warning("会话里没有 meta.jsonl: %s", session)
        return []

    rows: list[FrameRow] = []
    text = meta_path.read_text(encoding="utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            meta = json.loads(line)
        except json.JSONDecodeError as exc:
            log.warning("meta.jsonl:%d 坏行，跳过（%s）", lineno, exc)
            continue
        if not isinstance(meta, dict):
            log.warning("meta.jsonl:%d 不是对象，跳过", lineno)
            continue

        index = _as_int(meta.get("index"))
        path = _frame_path(session, meta, index)
        if path is None:
            log.warning("meta.jsonl:%d 的帧文件缺失，跳过（index=%d file=%r）", lineno, index, meta.get("file"))
            continue
        image = _read_image(path)
        if image is None:
            continue

        height, width = image.shape[:2]
        frame = Frame(image=image, ts=_as_float(meta.get("ts")), rect=(0, 0, width, height), backend="file")
        try:
            observation = observer.observe(frame)
        except Exception as exc:  # 一帧读崩了不该让整次对比失败
            log.warning("第 %d 帧新识别失败，跳过: %s", index, exc)
            continue

        old_page = str(meta.get("page") or PAGE_UNKNOWN)
        old_slug = page_id(old_page)
        new_page = str(observation.page or PAGE_UNKNOWN)
        notes = [str(note) for note in observation.notes]
        if observation.blank and BLANK_NOTE not in notes:
            notes.append(BLANK_NOTE)
        rows.append(
            FrameRow(
                index=index,
                file=path.name,
                old_page=old_page,
                old_slug=old_slug,
                new_page=new_page,
                new_modal=observation.modal,
                old_score=_as_float(meta.get("score")),
                new_score=float(observation.score),
                agree=old_slug == new_page,
                notes=tuple(notes),
            )
        )
    return rows


# ---------------------------------------------------------------- 汇总


def summarise(rows: list[FrameRow], session: str) -> ShadowReport:
    disagree = tuple(row for row in rows if not row.agree)
    return ShadowReport(
        session=session,
        frames=len(rows),
        agree=len(rows) - len(disagree),
        disagree=disagree,
        blank_frames=sum(1 for row in rows if BLANK_NOTE in row.notes),
        old_unknown=sum(1 for row in rows if row.old_slug == PAGE_UNKNOWN),
        new_unknown=sum(1 for row in rows if row.new_page == PAGE_UNKNOWN),
    )


def report_dict(report: ShadowReport) -> dict:
    """`--json` 的内容：含全部不一致帧（不受 --limit 限制），方便当回归闸门。"""
    return {
        "session": report.session,
        "frames": report.frames,
        "agree": report.agree,
        "disagree": [
            {
                "index": row.index,
                "file": row.file,
                "old_page": row.old_page,
                "old_slug": row.old_slug,
                "new_page": row.new_page,
                "new_modal": row.new_modal,
                "old_score": round(row.old_score, 4),
                "new_score": round(row.new_score, 4),
                "notes": list(row.notes),
            }
            for row in report.disagree
        ],
        "blank_frames": report.blank_frames,
        "old_unknown": report.old_unknown,
        "new_unknown": report.new_unknown,
    }


def format_report(report: ShadowReport, limit: int = 10) -> str:
    lines = [f"会话 {report.session}"]
    if report.frames <= 0:
        lines.append("没有可对比的帧（meta.jsonl 缺失、全是坏行，或帧文件都读不到）")
        return "\n".join(lines)

    rate = report.agree / report.frames * 100.0
    lines.append(
        f"帧数 {report.frames}  一致 {report.agree}（{rate:.1f}%）"
        f"  不一致 {len(report.disagree)}  黑帧 {report.blank_frames}"
    )
    lines.append(f"旧认不出 {report.old_unknown} 帧  新认不出 {report.new_unknown} 帧")
    if not report.disagree:
        lines.append("没有不一致的帧")
        return "\n".join(lines)

    shown = report.disagree[: max(0, int(limit))]
    lines.append("")
    lines.append(f"前 {len(shown)} 条不一致：")
    for row in shown:
        modal = row.new_modal or "-"
        lines.append(
            f"  [{row.index:05d}] {row.file}"
            f"  旧={row.old_page}({row.old_slug} {row.old_score:.2f})"
            f"  新={row.new_page} modal={modal} ({row.new_score:.2f})"
        )
    hidden = len(report.disagree) - len(shown)
    if hidden > 0:
        lines.append(f"  …… 另有 {hidden} 条未列出（--limit 调大或 --json 看全部）")
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI


def _read_manifest(session: Path) -> dict:
    """manifest.json 能读就读（只用于报告的抬头），缺了/坏了不影响对比。"""
    path = session / "manifest.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("manifest.json 读不出来，忽略: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ilafk shadow",
        description="影子对比：把一次录像逐帧跑新识别，和录像时的旧识别对比（只读）",
    )
    parser.add_argument("session", help="会话目录（ilafk session 的产物）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（含全部不一致帧，便于脚本 / 回归闸门）")
    parser.add_argument("--limit", type=int, default=10, help="人类可读报告里最多列出多少条不一致（默认 10）")
    parser.add_argument(
        "--max-disagree",
        type=float,
        default=None,
        help="不一致比例超过它就退出码 2（0.1 = 10%；默认不检查）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    session = Path(args.session)
    if not session.is_dir():
        print(f"会话目录不存在: {session}")
        return 1

    rows = load_rows(session, Observer())
    report = summarise(rows, session.name)

    if args.json:
        print(json.dumps(report_dict(report), ensure_ascii=False, indent=2))
    else:
        manifest = _read_manifest(session)
        if manifest:
            print(
                f"录像 {manifest.get('format', '?')} 每 {manifest.get('interval_s', '?')}s 一帧"
                f"  {manifest.get('started_at', '?')} ~ {manifest.get('ended_at', '?')}"
                f"  版本 {manifest.get('version', '?')}"
            )
        print(format_report(report, limit=args.limit))

    if not rows:
        return 1

    if args.max_disagree is not None:
        ratio = len(report.disagree) / report.frames
        threshold = float(args.max_disagree)
        if ratio > threshold:
            message = f"不一致 {ratio:.1%}（{len(report.disagree)}/{report.frames}）超过阈值 {threshold:.1%}"
            print(message, file=sys.stderr)
            raise SystemExit(2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
