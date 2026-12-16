"""洛克王国采集物计算器 - 分轮采集入口（阶段 4）。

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
from typing import Any, Callable

from inventory import manifest, task
from modules import capture


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="洛克王国采集物计算器 - 分轮采集")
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


def finalize_once(state: dict[str, Any], writer: Callable[[], Any]) -> Any:
    """写manifest 并保证「先写完、后标记结束」。

    热键回调运行在 pynput 监听线程，主循环靠 state["finished"] 决定是否退出。
    若先置位再写，主循环可能在文件落盘前退出并停止监听线程，导致清单丢失。
    这里把置位放到 writer 之后，并用 finally 保证 writer 抛错时也能退出循环，
    同时用 state["finished"] 保证 Ctrl+Alt+Enter 与 Ctrl+C 只写一次。
    """
    if state.get("finished"):
        return None
    try:
        return writer()
    finally:
        state["finished"] = True


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        task_id, directory = prepare_round(args.phase, args.task_id)
    except ValueError as exc:
        print(f"[main] 参数错误：{exc}")
        return 2

    print(f"洛克王国采集物计算器 - {args.phase.upper()} 采集")
    print(f"  任务：{task_id}")
    print(f"  本轮目录：{directory}")
    print("  热键：Ctrl+Alt+S 截图 / Ctrl+Alt+Enter 结束本轮并退出 / Ctrl+C 提前退出")
    print()

    state: dict[str, Any] = {"finished": False}

    def _write_manifest() -> None:
        def _do_write() -> str | None:
            path = manifest.write_manifest(task_id, args.phase, directory)
            if path:
                print(f"[main] 本轮清单已写入：{path}")
            else:
                print("[main] 清单写入失败，请检查目录权限")
            return path

        finalize_once(state, _do_write)

    listener, _session = capture.start_manual_capture_hotkey(
        directory=directory,
        on_finish=lambda _: _write_manifest(),
        restart_on_finish=False,
    )
    try:
        while not state["finished"]:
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
