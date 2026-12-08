"""命令行入口。

    ilafk            启动挂机主程序
    ilafk probe      抓一帧并存图（检查采集是否正常）
    ilafk calibrate  图形化标定区域 / 裁剪模板
    ilafk record     录制真实鼠标轨迹（用于拟人标定）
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


def _selftest() -> int:
    from .tools.selftest import main as selftest_main

    return selftest_main()


def _replay(argv: list[str]) -> int:
    from .tools.replay import main as replay_main

    return replay_main(argv)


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
    sub.add_parser("fit", help="拟合拟人参数")
    sub.add_parser("selftest", help="M0 自检（窗口/抓帧/坐标）")
    replay = sub.add_parser("replay", help="离线复放一张截图，验证识别规则")
    replay.add_argument("image")
    replay.add_argument("--ocr", action="store_true")
    replay.add_argument("--annotate", action="store_true")
    replay.add_argument("--box")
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
    if args.cmd == "fit":
        return _fit()
    if args.cmd == "selftest":
        return _selftest()
    if args.cmd == "replay":
        rest = [args.image]
        if args.ocr:
            rest.append("--ocr")
        if args.annotate:
            rest.append("--annotate")
        if args.box:
            rest += ["--box", args.box]
        return _replay(rest)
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
