"""统一启动入口：桌面看板 / 采集 CLI / 分析 CLI。

用法：
    python app_main.py                              # 桌面看板（源码运行）
    python app_main.py --check                      # 环境与任务状态检查
    python app_main.py --cli-capture --phase before # 采集 CLI
    python app_main.py --cli-analyze --task-id X    # 分析 CLI

打包后同一 exe 通过 ``--cli-capture`` / ``--cli-analyze`` 自调用，
无需外部 Python 解释器或脚本文件。
"""

from __future__ import annotations

import os
import sys


def ensure_stdio() -> None:
    """无控制台窗口模式下 stdout/stderr 可能为 None；并统一输出为 UTF-8。

    打包为窗口程序后，子进程通过管道把日志回传桌面端状态栏，
    父进程按 UTF-8 解码，因此这里显式重配编码，避免系统默认 GBK 乱码。
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def dispatch(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--cli-capture":
        from main import main as capture_main

        return capture_main(args[1:])
    if args and args[0] == "--cli-analyze":
        from analyze import main as analyze_main

        return analyze_main(args[1:])

    from desktop import main as desktop_main

    return desktop_main(args)


def main(argv: list[str] | None = None) -> int:
    ensure_stdio()
    return dispatch(argv)


if __name__ == "__main__":
    sys.exit(main())
