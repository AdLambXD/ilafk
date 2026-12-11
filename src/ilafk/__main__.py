"""命令行入口。

    ilafk            启动挂机主程序
    ilafk probe      抓一帧并存图（检查采集是否正常）
    ilafk calibrate  图形化标定区域 / 裁剪模板
    ilafk record     录制真实鼠标轨迹（用于拟人标定）
    ilafk session    录会话：定时存帧 + 元数据（影子模式数据）
    ilafk shadow     影子对比：一次录像的旧识别 vs 新识别逐帧 diff（只读）
    ilafk fit        用录制数据拟合拟人参数
"""

from __future__ import annotations

import argparse
import sys

from .core import win32


def _run() -> int:
    from .app import main as app_main

    return app_main()


def _probe() -> int:
    from .tools.probe import main as probe_main

    return probe_main()


def _calibrate() -> int:
    from .tools.calibrate import main as calibrate_main

    return calibrate_main()


def _record(args) -> int:
    from .tools.record_human import main as record_main

    return record_main(args.seconds)


def _fit() -> int:
    from .tools.fit_human import main as fit_main

    return fit_main()


def _session(argv: list[str]) -> int:
    from .tools.session_recorder import main as session_main

    return session_main(argv)


def _selftest() -> int:
    from .tools.selftest import main as selftest_main

    return selftest_main()


def _replay(argv: list[str]) -> int:
    from .tools.replay import main as replay_main

    return replay_main(argv)


def _shadow(argv: list[str]) -> int:
    from .tools.shadow import main as shadow_main

    return shadow_main(argv)


def _clicktest(argv: list[str]) -> int:
    from .tools.clicktest import main as clicktest_main

    return clicktest_main(argv)


def _uimap(argv: list[str]) -> int:
    from .tools.uimap_cli import main as uimap_main

    return uimap_main(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(prog="ilafk", description="星际猎人 PC 视觉自动化助手")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="启动挂机主程序")
    sub.add_parser("probe", help="抓一帧调试图")
    sub.add_parser("calibrate", help="图形化标定")
    record = sub.add_parser("record", help="录制真实鼠标轨迹")
    record.add_argument("seconds", nargs="?", type=int, default=90)
    session = sub.add_parser("session", help="录会话：定时存帧 + 元数据（影子模式数据）")
    session.add_argument("--interval", type=float, default=2.0, help="每隔多少秒存一帧（默认 2.0）")
    session.add_argument(
        "--max-gb", type=float, default=8.0, help="会话目录总大小上限，超出按最旧会话删除（默认 8.0）"
    )
    session.add_argument(
        "--format", choices=["png", "jpg"], default="png", help="帧格式：png（无损）或 jpg（省磁盘，默认 png）"
    )
    session.add_argument("--quality", type=int, default=92, help="jpg 质量 1~100（默认 92，仅 --format jpg 生效）")
    session.add_argument("--out", default=None, help="会话根目录（默认 data/sessions）")
    session.add_argument("--seconds", type=float, default=0.0, help="录多少秒后自动停（0 = 一直录到 Ctrl+C）")
    session.add_argument("--no-detect", action="store_true", help="不做页面识别，page 一律记 unknown")
    sub.add_parser("fit", help="拟合拟人参数")
    sub.add_parser("selftest", help="M0 自检（窗口/抓帧/坐标）")
    replay = sub.add_parser("replay", help="离线复放一张截图或一段会话录像，验证识别规则")
    replay.add_argument("image", nargs="?")
    replay.add_argument("--ocr", action="store_true")
    replay.add_argument("--annotate", action="store_true")
    replay.add_argument("--box")
    replay.add_argument("--session", help="会话目录（ilafk session 的产物）")
    replay.add_argument("--json", help="把逐帧结论写成 jsonl")
    shadow = sub.add_parser("shadow", help="影子对比：一次录像的旧识别 vs 新识别逐帧 diff（只读）")
    shadow.add_argument("session", help="会话目录（ilafk session 的产物）")
    shadow.add_argument("--json", action="store_true", help="输出 JSON（含全部不一致帧）")
    shadow.add_argument("--limit", type=int, default=10, help="人类可读报告里最多列多少条不一致（默认 10）")
    shadow.add_argument(
        "--max-disagree", type=float, default=None, help="不一致比例超过它就退出码 2（默认不检查）"
    )
    clicktest = sub.add_parser("clicktest", help="输入自检（移动/点击）")
    clicktest.add_argument("--click", nargs=2, type=int, metavar=("X", "Y"))
    uimap_cmd = sub.add_parser("uimap", help="界面地图：list / verify")
    uimap_cmd.add_argument("action", nargs="?", default="list")
    uimap_cmd.add_argument("--image")

    args = parser.parse_args(argv)
    win32.enable_dpi_awareness()
    if args.cmd in (None, "run"):
        return _run()
    if args.cmd == "probe":
        return _probe()
    if args.cmd == "calibrate":
        return _calibrate()
    if args.cmd == "record":
        return _record(args)
    if args.cmd == "session":
        rest = [
            "--interval",
            str(args.interval),
            "--max-gb",
            str(args.max_gb),
            "--format",
            args.format,
            "--quality",
            str(args.quality),
        ]
        if args.out:
            rest += ["--out", args.out]
        if args.seconds:
            rest += ["--seconds", str(args.seconds)]
        if args.no_detect:
            rest.append("--no-detect")
        return _session(rest)
    if args.cmd == "fit":
        return _fit()
    if args.cmd == "selftest":
        return _selftest()
    if args.cmd == "replay":
        rest: list[str] = []
        if args.session:
            rest += ["--session", args.session]
        if args.image:
            rest.append(args.image)
        if args.ocr:
            rest.append("--ocr")
        if args.annotate:
            rest.append("--annotate")
        if args.box:
            rest += ["--box", args.box]
        if args.json:
            rest += ["--json", args.json]
        return _replay(rest)
    if args.cmd == "shadow":
        rest = [args.session]
        if args.json:
            rest.append("--json")
        if args.limit is not None:
            rest += ["--limit", str(args.limit)]
        if args.max_disagree is not None:
            rest += ["--max-disagree", str(args.max_disagree)]
        return _shadow(rest)
    if args.cmd == "clicktest":
        rest: list[str] = []
        if args.click:
            rest = ["--click", str(args.click[0]), str(args.click[1])]
        return _clicktest(rest)
    if args.cmd == "uimap":
        rest = [args.action]
        if args.image:
            rest += ["--image", args.image]
        return _uimap(rest)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
