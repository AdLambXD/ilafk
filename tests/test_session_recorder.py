"""会话录像器（ilafk session）与离线回放（ilafk replay --session）的测试。

不需要真实游戏窗口：抓帧和时钟都是假的。

实测（2560x1600 真机帧，PageDetector.detect 同一帧）：
    png        4,616,313 B   基地主界面 score=0.9162
    jpg q95    1,230,083 B   score=0.9028  (-0.0134)
    jpg q92      942,451 B   score=0.9018  (-0.0144)   ← 默认质量
    jpg q85      687,633 B   score=0.8990  (-0.0172)
即 q92 体积约为 png 的 1/4.9，分数只掉 0.014（< 0.02，不掉档）。
"""

from __future__ import annotations

import json
import logging

import numpy as np
import pytest

from ilafk.__main__ import main as cli_main
from ilafk.core.capture import Frame
from ilafk.core.vision import save_png
from ilafk.tools import replay, session_recorder
from ilafk.tools.session_recorder import SessionRecorder, save_jpg

META_KEYS = {"ts", "index", "file", "page", "score", "state", "w", "h"}
MANIFEST_KEYS = {
    "started_at",
    "ended_at",
    "frames",
    "interval_s",
    "format",
    "quality",
    "version",
    "config_snapshot",
}


class FakeClock:
    """假时钟：sleep 只把时间往前拨，不真的等。"""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))


def fake_grab(clock: FakeClock, size: tuple[int, int] = (48, 64)):
    """合成帧：带渐变的纯色图，避免被 Frame.blank() 判成黑屏。"""
    height, width = size
    state = {"n": 0}

    def grab() -> Frame:
        state["n"] += 1
        image = np.zeros((height, width, 3), np.uint8)
        image[:, :, 1] = (np.arange(width) * 4 + state["n"] * 7) % 256
        image[:, :, 2] = 200
        return Frame(image=image, ts=clock(), rect=(0, 0, width, height), backend="fake")

    return grab


def make_recorder(tmp_path, clock: FakeClock, **kwargs) -> SessionRecorder:
    kwargs.setdefault("interval", 2.0)
    kwargs.setdefault("max_gb", 100.0)
    return SessionRecorder(
        tmp_path / "sessions",
        fake_grab(clock),
        clock=clock,
        sleep=clock.sleep,
        **kwargs,
    )


def read_meta(session) -> list[dict]:
    lines = (session / "meta.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


# ---------------- 录像 ----------------
def test_twelve_frames_have_png_meta_and_manifest(tmp_path):
    clock = FakeClock()
    recorder = make_recorder(tmp_path, clock)
    path = recorder.run(max_frames=12)

    assert path.parent == tmp_path / "sessions"
    assert path.name.startswith("session_")
    pngs = sorted(p.name for p in path.glob("frame_*.png"))
    assert pngs == [f"frame_{index:05d}.png" for index in range(1, 13)]

    rows = read_meta(path)
    assert len(rows) == 12
    for expected, row in enumerate(rows, 1):
        assert set(row) == META_KEYS
        assert row["index"] == expected
        assert row["file"] == f"frame_{expected:05d}.png"
        assert (path / row["file"]).exists()
        assert row["w"] == 64 and row["h"] == 48
        assert isinstance(row["ts"], (int, float)) and row["ts"] >= 1000.0
        assert row["page"] == "unknown" and row["score"] == 0.0
        assert row["state"] == "ok"

    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) == MANIFEST_KEYS
    assert manifest["frames"] == 12
    assert manifest["interval_s"] == 2.0
    assert manifest["format"] == "png"
    assert manifest["quality"] == 92
    assert manifest["started_at"] and manifest["ended_at"]
    assert isinstance(manifest["config_snapshot"], dict)
    # 12 帧只等了 11 个间隔；时间戳按假时钟走
    assert clock.now == pytest.approx(1000.0 + 11 * 2.0)
    assert rows[-1]["ts"] == pytest.approx(clock.now)


def test_jpg_format_writes_jpg_and_replay_reads_it(tmp_path, capsys):
    clock = FakeClock()
    recorder = make_recorder(tmp_path, clock, format="jpg", quality=92)
    path = recorder.run(max_frames=3)

    suffixes = {p.suffix for p in path.glob("frame_*")}
    assert suffixes == {".jpg"}
    assert len(list(path.glob("frame_*.jpg"))) == 3
    assert not list(path.glob("frame_*.png"))

    rows = read_meta(path)
    assert [row["file"] for row in rows] == [f"frame_{index:05d}.jpg" for index in (1, 2, 3)]
    assert all((path / row["file"]).exists() for row in rows)

    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "jpg"
    assert manifest["quality"] == 92
    assert manifest["frames"] == 3

    out = tmp_path / "jpg.jsonl"
    code = replay.main(["--session", str(path), "--json", str(out)])
    printed = capsys.readouterr().out
    assert code == 0
    assert "共 3 帧" in printed
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert [json.loads(line)["frame"] for line in lines] == [f"frame_{index:05d}.jpg" for index in (1, 2, 3)]


def test_unknown_format_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        SessionRecorder(tmp_path / "sessions", fake_grab(FakeClock()), format="bmp")


def test_labeler_is_recorded_and_failure_falls_back(tmp_path):
    clock = FakeClock()

    def label(frame: Frame) -> tuple[str, float]:
        if frame.ts > 1000.0:
            raise RuntimeError("识别炸了")
        return "基地主界面", 0.987

    recorder = make_recorder(tmp_path, clock, labeler=label)
    path = recorder.run(max_frames=3)

    rows = read_meta(path)
    assert rows[0]["page"] == "基地主界面" and rows[0]["score"] == 0.987
    assert rows[1]["page"] == "unknown" and rows[1]["score"] == 0.0
    assert len(list(path.glob("frame_*.png"))) == 3


def test_frame_write_failure_is_warned_and_skipped(tmp_path, monkeypatch, caplog):
    clock = FakeClock()
    real_save = session_recorder.save_png
    calls = {"n": 0}

    def flaky(path, image):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("磁盘满（测试）")
        real_save(path, image)

    monkeypatch.setattr(session_recorder, "save_png", flaky)

    recorder = make_recorder(tmp_path, clock)
    with caplog.at_level(logging.WARNING, logger="ilafk.session"):
        path = recorder.run(max_frames=3)

    assert recorder.failures == 1
    assert recorder.frames == 2
    assert len(list(path.glob("frame_*.png"))) == 2
    assert len(read_meta(path)) == 2
    assert "写入失败" in caplog.text
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["frames"] == 2


def test_keyboard_interrupt_still_writes_manifest(tmp_path):
    clock = FakeClock()
    base = fake_grab(clock)
    calls = {"n": 0}

    def grab():
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt  # 模拟 Ctrl+C 落在抓帧中途
        return base()

    recorder = SessionRecorder(
        tmp_path / "sessions", grab, interval=2.0, max_gb=100.0, clock=clock, sleep=clock.sleep
    )
    path = recorder.run(max_frames=10)

    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["frames"] == 1
    assert manifest["ended_at"]
    assert len(read_meta(path)) == 1


def test_prune_deletes_oldest_session(tmp_path):
    root = tmp_path / "sessions"
    oldest = root / "session_20200101_000000"
    oldest.mkdir(parents=True)
    (oldest / "frame_00001.png").write_bytes(b"x" * 500_000)
    newer = root / "session_20200102_000000"
    newer.mkdir()
    (newer / "frame_00001.png").write_bytes(b"y" * 1_000)

    clock = FakeClock()
    recorder = make_recorder(tmp_path, clock, max_gb=30_000 / 1024**3)  # 只够 30KB
    path = recorder.run(max_frames=12)

    assert not oldest.exists()  # 最旧的被删
    assert newer.exists()  # 删掉最旧的就够了，别多删
    assert path.exists()  # 当前会话永远保留
    assert len(read_meta(path)) == 12
    assert json.loads((path / "manifest.json").read_text(encoding="utf-8"))["frames"] == 12


def test_prune_keeps_everything_under_limit(tmp_path):
    root = tmp_path / "sessions"
    older = root / "session_20200101_000000"
    older.mkdir(parents=True)
    (older / "frame_00001.png").write_bytes(b"x" * 100)

    clock = FakeClock()
    recorder = make_recorder(tmp_path, clock, max_gb=1.0)
    recorder.run(max_frames=3)

    assert older.exists()


# ---------------- 回放 ----------------
def write_session(session, frames: int = 3) -> None:
    session.mkdir(parents=True)
    meta_lines = []
    for index in range(1, frames + 1):
        image = np.zeros((40, 50, 3), np.uint8)
        image[:, :, 0] = (np.arange(50) * 3 + index) % 256
        save_png(session / f"frame_{index:05d}.png", image)
        meta_lines.append(
            json.dumps(
                {
                    "ts": 1000.0 + index,
                    "index": index,
                    "page": "基地主界面",
                    "score": 0.99,
                    "state": "ok",
                    "w": 50,
                    "h": 40,
                },
                ensure_ascii=False,
            )
        )
    (session / "meta.jsonl").write_text("\n".join(meta_lines) + "\n", encoding="utf-8")


def test_replay_session_prints_frames_and_writes_jsonl(tmp_path, capsys):
    session = tmp_path / "session_20261210_153000"
    write_session(session, frames=3)
    out = tmp_path / "out" / "replay.jsonl"

    code = replay.main(["--session", str(session), "--json", str(out)])

    printed = capsys.readouterr().out
    assert code == 0
    assert "共 3 帧" in printed
    assert "页面识别" not in printed  # 会话模式不该走单图那套输出

    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    rows = [json.loads(line) for line in lines]
    assert [row["index"] for row in rows] == [1, 2, 3]
    assert [row["frame"] for row in rows] == [f"frame_{i:05d}.png" for i in (1, 2, 3)]
    assert all(row["page"] for row in rows)


def test_replay_session_without_meta_falls_back_to_png_names(tmp_path, capsys):
    session = tmp_path / "session_20261210_160000"
    write_session(session, frames=2)
    (session / "meta.jsonl").unlink()

    code = replay.main(["--session", str(session)])

    printed = capsys.readouterr().out
    assert code == 0
    assert "共 2 帧" in printed


def test_replay_single_image_is_unchanged(tmp_path, capsys):
    image = np.zeros((60, 80, 3), np.uint8)
    image[:, :, 1] = np.arange(80) % 256
    path = tmp_path / "shot.png"
    save_png(path, image)

    code = replay.main([str(path)])

    printed = capsys.readouterr().out
    assert code == 0
    assert f"图片 {path}" in printed
    assert "页面识别" in printed
    assert "区域坐标" in printed


def test_replay_session_finds_jpg_without_file_field(tmp_path, capsys):
    session = tmp_path / "session_20261210_170000"
    session.mkdir()
    image = np.zeros((40, 50, 3), np.uint8)
    image[:, :, 2] = np.arange(50) % 256
    save_jpg(session / "frame_00001.jpg", image, 92)
    meta = {"ts": 1001.0, "index": 1, "page": "unknown", "score": 0.0, "state": "ok", "w": 50, "h": 40}
    (session / "meta.jsonl").write_text(json.dumps(meta) + "\n", encoding="utf-8")

    code = replay.main(["--session", str(session)])

    printed = capsys.readouterr().out
    assert code == 0
    assert "共 1 帧" in printed
    assert "读不到" not in printed


def test_replay_json_without_session_is_rejected(tmp_path, capsys):
    image = np.zeros((20, 20, 3), np.uint8)
    path = tmp_path / "shot.png"
    save_png(path, image)

    code = replay.main([str(path), "--json", str(tmp_path / "out.jsonl")])

    assert code == 2
    assert "--session" in capsys.readouterr().out


# ---------------- 命令行 ----------------
def test_session_subcommand_help_lists_options(capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main(["session", "--help"])

    assert exc.value.code == 0
    printed = capsys.readouterr().out
    for flag in ("--interval", "--max-gb", "--format", "--quality", "--out", "--seconds", "--no-detect"):
        assert flag in printed
    assert "默认 8.0" in printed
    assert "默认 92" in printed
