"""洛克王国材料统计器 - 分轮采集入口（阶段 4）。

用法（从项目根目录运行）：
    python main.py --phase before              开启新任务并采集 BEFORE
    python main.py --phase after               续接当前任务采集 AFTER
    python main.py --phase before --task-id X  用指定 task_id 采集

热键（保持手动截图，不模拟任何输入）：
    Ctrl+Alt+S      截一张（用户手动滚动背包后按）
    Ctrl+Alt+Enter  结束本轮，写 manifest.json 并退出
    Ctrl+C          提前退出（已截帧仍写 manifest）

每个进程只采集一轮，BEFORE / AFTER 分别运行，帧存到
data/tasks/<task_id>/<phase>/，避免两轮混用。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime

from inventory import manifest, task
from modules import capture


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="洛克王国材料统计器 - 分轮采集")
    parser.add_argument(
        "--phase",
        required=True,
        choices=[task.PHASE_BEFORE, task.PHASE_AFTER],
        help="本轮采集阶段：before（采集前）或 after（采集后）",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="任务 ID（默认：before 自动生成时间戳，after 续接当前任务）",
    )
    return parser.parse_args(argv)


def prepare_round(
    phase: str,
    task_id: str | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """决定 task_id 与轮次目录并确保目录存在。"""
    resolved = task.resolve_task_id(phase, explicit=task_id, now=now)
    directory = task.round_directory(resolved, phase)
    os.makedirs(directory, exist_ok=True)
    return resolved, directory


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        task_id, directory = prepare_round(args.phase, args.task_id)
    except ValueError as exc:
        print(f"[main] 参数错误：{exc}")
        return 2

    print(f"洛克王国材料统计器 - {args.phase.upper()} 采集")
    print(f"  任务：{task_id}")
    print(f"  本轮目录：{directory}")
    print("  热键：Ctrl+Alt+S 截图 / Ctrl+Alt+Enter 结束本轮并退出 / Ctrl+C 提前退出")
    print()

    finished = False

    def _write_manifest() -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        path = manifest.write_manifest(task_id, args.phase, directory)
        if path:
            print(f"[main] 本轮清单已写入：{path}")
        else:
            print("[main] 清单写入失败，请检查目录权限")

    listener, _session = capture.start_manual_capture_hotkey(
        directory=directory,
        on_finish=lambda _: _write_manifest(),
        restart_on_finish=False,
    )
    try:
        while not finished:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[main] 提前退出，写入已截帧清单...")
        _session.finish()
        _write_manifest()
    finally:
        try:
            listener.stop()
        except Exception:
            pass
        print("已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
