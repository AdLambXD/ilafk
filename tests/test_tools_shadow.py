"""影子对比（`ilafk shadow`）的测试。

不连真机、不读 `reports/`：会话目录全部用 `tmp_path` 现造，新识别用假 `Observer`。
真要跑一遍真实引擎是 `ilafk shadow <会话目录>` 的事，这里只验证读会话、对比、汇报、
报错口径（坏行/缺帧跳过、`--max-disagree` 退出码）和「只读」。
"""

from __future__ import annotations

import json
import logging

import cv2
import numpy as np
import pytest

from ilafk.__main__ import main as cli_main
from ilafk.core.capture import Frame
from ilafk.tools import shadow
from ilafk.tools.shadow import BLANK_NOTE, load_rows, summarise
from ilafk.ui.observation import PAGE_BASE_BUILD, PAGE_BASE_MAIN, PAGE_STAR_MAP, PAGE_UNKNOWN, Observation

MANIFEST = {
    "started_at": "2026-01-01T00:00:00",
    "ended_at": "2026-01-01T00:05:00",
    "frames": 3,
    "interval_s": 2.0,
    "format": "png",
    "quality": 92,
    "version": "0.1.0",
    "config_snapshot": {},
}

JSON_KEYS = {"session", "frames", "agree", "disagree", "blank_frames", "old_unknown", "new_unknown"}
DISAGREE_KEYS = {
    "index",
    "file",
    "old_page",
    "old_slug",
    "new_page",
    "new_modal",
    "old_score",
    "new_score",
}

SESSION_NAME = "session_20260101_000000"
TS_BASE = 100.0


class FakeObserver:
    """按帧的 `ts` 给出预设 `Observation`（ts 来自 meta.jsonl，不怕跳帧）。"""

    def __init__(self, by_ts: dict[float, Observation] | None = None) -> None:
        self.by_ts = dict(by_ts or {})
        self.seen: list[Frame] = []

    def observe(self, frame: Frame) -> Observation:
        self.seen.append(frame)
        return self.by_ts.get(frame.ts, Observation(page=PAGE_UNKNOWN, ts=frame.ts))


def ts_of(index: int) -> float:
    return TS_BASE + index


def write_frame(session, index: int) -> str:
    """写一张 32x24 的有纹理小图（纯色图会被 `is_blank` 判成黑帧，不是这里要测的）。"""
    name = f"frame_{index:05d}.png"
    image = np.full((24, 32, 3), 60, np.uint8)
    image[::4, :, 0] = 220
    image[:, ::8, 2] = 180
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    (session / name).write_bytes(buffer.tobytes())
    return name


def meta_line(index: int, page: str, score: float, *, file: str | None = None) -> str:
    return json.dumps(
        {
            "ts": ts_of(index),
            "index": index,
            "file": file if file is not None else f"frame_{index:05d}.png",
            "page": page,
            "score": score,
            "state": "ok",
            "w": 32,
            "h": 24,
        },
        ensure_ascii=False,
    )


def make_session(
    tmp_path,
    pages: list[tuple[str, float]],
    *,
    name: str = SESSION_NAME,
    manifest: bool = True,
    skip_files: frozenset[int] = frozenset(),
    extra_lines: tuple[str, ...] = (),
):
    """造一个会话目录：pages 里每项是 (旧中文页面名, 旧分数)，序号从 1 开始。"""
    session = tmp_path / name
    session.mkdir(parents=True)
    lines: list[str] = []
    for index, (page, score) in enumerate(pages, 1):
        if index not in skip_files:
            write_frame(session, index)
        lines.append(meta_line(index, page, score))
    lines.extend(extra_lines)
    (session / "meta.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if manifest:
        (session / "manifest.json").write_text(
            json.dumps({**MANIFEST, "frames": len(pages)}, ensure_ascii=False), encoding="utf-8"
        )
    return session


def three_frames(tmp_path, *, manifest: bool = True):
    """两帧一致、一帧不一致（旧认「星图」，新认不出来）。"""
    session = make_session(
        tmp_path,
        [("基地主界面", 0.93), ("基地建设", 0.88), ("星图", 0.71)],
        manifest=manifest,
    )
    observer = FakeObserver(
        {
            ts_of(1): Observation(page=PAGE_BASE_MAIN, score=0.91),
            ts_of(2): Observation(page=PAGE_BASE_BUILD, score=0.84),
            ts_of(3): Observation(page=PAGE_UNKNOWN, score=0.31, notes=["认不出页面（最像「星图」0.31）"]),
        }
    )
    return session, observer


def install(monkeypatch, observer: FakeObserver) -> FakeObserver:
    """让 `shadow.main` 用假 Observer：不初始化真 UiMap、不跑 OCR。"""
    monkeypatch.setattr(shadow, "Observer", lambda: observer)
    return observer


# ---------------------------------------------------------------- 对比


def test_two_agree_one_disagree(tmp_path) -> None:
    session, observer = three_frames(tmp_path)

    rows = load_rows(session, observer)
    report = summarise(rows, session.name)

    assert report.session == SESSION_NAME
    assert report.frames == 3
    assert report.agree == 2
    assert len(report.disagree) == 1
    assert [row.index for row in rows] == [1, 2, 3]
    assert all(row.agree for row in rows[:2])

    bad = report.disagree[0]
    assert bad.index == 3
    assert bad.file == "frame_00003.png"
    assert bad.old_page == "星图"  # 原文不改
    assert bad.old_slug == PAGE_STAR_MAP
    assert bad.new_page == PAGE_UNKNOWN
    assert bad.old_score == pytest.approx(0.71)
    assert bad.new_score == pytest.approx(0.31)
    assert bad.notes  # 新引擎的解释要带出来
    # 三个帧都真的喂给了新识别
    assert len(observer.seen) == 3


def test_base_main_old_name_maps_to_new_slug(tmp_path) -> None:
    """旧标签是中文「基地主界面」，新引擎给 slug `base_main` -> 一致。"""
    session = make_session(tmp_path, [("基地主界面", 0.90)])
    observer = FakeObserver({ts_of(1): Observation(page=PAGE_BASE_MAIN, score=0.95, modal="expand")})

    rows = load_rows(session, observer)
    row = rows[0]

    assert row.old_page == "基地主界面"
    assert row.old_slug == PAGE_BASE_MAIN
    assert row.new_page == PAGE_BASE_MAIN
    assert row.new_modal == "expand"
    assert row.agree is True
    assert summarise(rows, session.name).agree == 1


def test_unknown_unknown_agrees_but_is_counted_both_sides(tmp_path) -> None:
    """两边都认不出来算一致，但 old_unknown / new_unknown 各记一笔。"""
    session = make_session(tmp_path, [("unknown", 0.0)])
    observer = FakeObserver({ts_of(1): Observation(page=PAGE_UNKNOWN, score=0.0)})

    rows = load_rows(session, observer)
    report = summarise(rows, session.name)

    assert rows[0].agree is True
    assert report.agree == 1
    assert report.disagree == ()
    assert report.old_unknown == 1
    assert report.new_unknown == 1
    assert report.blank_frames == 0


def test_blank_frames_are_counted(tmp_path) -> None:
    session = make_session(tmp_path, [("unknown", 0.0), ("基地主界面", 0.9)])
    observer = FakeObserver(
        {
            ts_of(1): Observation(page=PAGE_UNKNOWN, ts=ts_of(1), blank=True, notes=["黑帧：画面无内容"]),
            ts_of(2): Observation(page=PAGE_BASE_MAIN, score=0.9),
        }
    )

    rows = load_rows(session, observer)
    report = summarise(rows, session.name)

    assert report.blank_frames == 1
    assert BLANK_NOTE in rows[0].notes
    assert BLANK_NOTE not in rows[1].notes


# ---------------------------------------------------------------- 容错


def test_missing_manifest_still_runs(tmp_path, capsys, monkeypatch) -> None:
    session, observer = three_frames(tmp_path, manifest=False)
    assert not (session / "manifest.json").exists()
    install(monkeypatch, observer)

    code = shadow.main([str(session)])
    printed = capsys.readouterr().out

    assert code == 0
    assert SESSION_NAME in printed  # 会话名退回目录名
    assert "帧数 3" in printed


def test_bad_line_and_missing_frame_are_skipped(tmp_path, caplog) -> None:
    """坏 JSON 行 + 缺帧文件：跳过、记 WARN、不抛异常。"""
    session = make_session(
        tmp_path,
        [("基地主界面", 0.9), ("基地建设", 0.8), ("星图", 0.7)],
        skip_files=frozenset({2}),
        extra_lines=("{这不是 JSON", json.dumps([1, 2])),
    )
    observer = FakeObserver(
        {
            ts_of(1): Observation(page=PAGE_BASE_MAIN, score=0.9),
            ts_of(2): Observation(page=PAGE_BASE_BUILD, score=0.8),
            ts_of(3): Observation(page=PAGE_STAR_MAP, score=0.7),
        }
    )

    with caplog.at_level(logging.WARNING, logger="ilafk.shadow"):
        rows = load_rows(session, observer)

    assert [row.index for row in rows] == [1, 3]
    assert summarise(rows, session.name).frames == 2
    assert len(observer.seen) == 2  # 缺帧那帧没有喂给识别
    warnings = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) >= 3  # 坏行、非对象行、缺帧各一条


def test_missing_meta_returns_empty_report(tmp_path, capsys, monkeypatch) -> None:
    session = tmp_path / "session_empty"
    session.mkdir()
    install(monkeypatch, FakeObserver())

    rows = load_rows(session, FakeObserver())
    assert rows == []

    code = shadow.main([str(session)])
    assert code == 1
    assert "没有可对比的帧" in capsys.readouterr().out


def test_unreadable_frame_file_is_skipped(tmp_path, caplog) -> None:
    session = make_session(tmp_path, [("基地主界面", 0.9)])
    (session / "frame_00001.png").write_bytes(b"not a png")

    with caplog.at_level(logging.WARNING, logger="ilafk.shadow"):
        rows = load_rows(session, FakeObserver())

    assert rows == []
    assert any("frame_00001.png" in record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------- 报告 / CLI


def test_reader_is_read_only(tmp_path, monkeypatch) -> None:
    """跑一遍不许冒出新文件，也不许改已有文件。"""
    session, observer = three_frames(tmp_path)
    install(monkeypatch, observer)
    before = {path.name: path.stat().st_mtime_ns for path in session.iterdir()}

    shadow.main([str(session), "--json"])

    after = {path.name: path.stat().st_mtime_ns for path in session.iterdir()}
    assert after == before
    assert len(load_rows(session, observer)) == 3  # 会话仍然完好


def test_format_report_shows_counts_modal_and_limit(tmp_path) -> None:
    session, observer = three_frames(tmp_path)
    report = summarise(load_rows(session, observer), session.name)

    text = shadow.format_report(report)
    assert "帧数 3" in text
    assert "一致 2（66.7%）" in text
    assert "旧认不出 0 帧" in text
    assert "新认不出 1 帧" in text
    assert "前 1 条不一致" in text
    assert "旧=星图(star_map 0.71)" in text
    assert "新=unknown" in text
    assert "modal=-" in text

    modal_session = make_session(tmp_path / "modal", [("星图", 0.6)], name="session_modal")
    modal_observer = FakeObserver({ts_of(1): Observation(page=PAGE_BASE_BUILD, score=0.9, modal="expand")})
    modal_report = summarise(load_rows(modal_session, modal_observer), modal_session.name)
    assert "modal=expand" in shadow.format_report(modal_report)


def test_limit_hides_extra_disagreements(tmp_path) -> None:
    session = make_session(tmp_path, [("星图", 0.7), ("基地建设", 0.8)])
    observer = FakeObserver({ts_of(1): Observation(page=PAGE_UNKNOWN), ts_of(2): Observation(page=PAGE_UNKNOWN)})
    report = summarise(load_rows(session, observer), session.name)

    text = shadow.format_report(report, limit=1)
    assert "前 1 条不一致" in text
    assert "另有 1 条未列出" in text


def test_json_output_is_parseable_with_all_keys(tmp_path, capsys, monkeypatch) -> None:
    session, observer = three_frames(tmp_path)
    install(monkeypatch, observer)

    code = shadow.main([str(session), "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)  # 混进别的东西就会炸

    assert code == 0
    assert set(data) >= JSON_KEYS
    assert data["session"] == SESSION_NAME
    assert data["frames"] == 3
    assert data["agree"] == 2
    assert data["blank_frames"] == 0
    assert data["old_unknown"] == 0
    assert data["new_unknown"] == 1
    assert len(data["disagree"]) == 1

    item = data["disagree"][0]
    assert set(item) >= DISAGREE_KEYS
    assert item["index"] == 3
    assert item["file"] == "frame_00003.png"
    assert item["old_page"] == "星图"
    assert item["old_slug"] == PAGE_STAR_MAP
    assert item["new_page"] == PAGE_UNKNOWN
    assert item["new_modal"] is None
    assert item["old_score"] == pytest.approx(0.71)
    assert item["new_score"] == pytest.approx(0.31)


def test_max_disagree_over_threshold_exits_2(tmp_path, capsys, monkeypatch) -> None:
    session, observer = three_frames(tmp_path)  # 1/3 不一致 ≈ 33%
    install(monkeypatch, observer)

    with pytest.raises(SystemExit) as exc:
        shadow.main([str(session), "--max-disagree", "0.1"])

    assert exc.value.code == 2
    assert "超过阈值" in capsys.readouterr().err


def test_max_disagree_under_threshold_returns_0(tmp_path, monkeypatch) -> None:
    session, observer = three_frames(tmp_path)
    install(monkeypatch, observer)

    assert shadow.main([str(session), "--max-disagree", "0.5"]) == 0
    assert shadow.main([str(session)]) == 0  # 不给阈值就不检查


def test_cli_subcommand_registered(tmp_path, capsys, monkeypatch) -> None:
    session, observer = three_frames(tmp_path)
    install(monkeypatch, observer)

    code = cli_main(["shadow", str(session), "--limit", "5"])
    printed = capsys.readouterr().out
    assert code == 0
    assert "会话 " + SESSION_NAME in printed
    assert "帧数 3" in printed

    with pytest.raises(SystemExit) as exc:
        cli_main(["shadow", "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for flag in ("--json", "--limit", "--max-disagree"):
        assert flag in help_text


def test_missing_session_dir_returns_1(tmp_path, capsys) -> None:
    code = shadow.main([str(tmp_path / "nope")])
    assert code == 1
    assert "会话目录不存在" in capsys.readouterr().out
