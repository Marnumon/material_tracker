"""一键运行入口：采集 BEFORE/AFTER → 分析 → 报告，支持断点续跑。

用法：
    python run.py                 # 默认继续当前任务；没有当前任务则新建
    python run.py --status        # 只查看当前任务状态，不启动采集
    python run.py --restart       # 强制开启一个全新任务
    python run.py --task-id X     # 使用指定任务 ID

断点续跑原则：
- 状态写在 data/tasks/<task_id>/run_state.json；
- 已经有 manifest 的轮次不重复采集；
- 没 manifest 但有帧时，只有状态明确表示该轮已完成才补写 manifest，
  否则重新进入该轮采集会话，让用户决定继续截图还是结束；
- 用户修正文件 corrections.json 不属于本流程，不会被这里改动。
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from typing import Any

import analyze as analyze_cli
import main as capture_cli
import report as report_cli
from inventory import manifest, run_state, task

ACTIVE_MAX_AGE_SECONDS = 12
HEARTBEAT_INTERVAL_SECONDS = 2

# 模块级别名，便于测试注入假采集/假分析，不触碰真实热键与截图。
capture_main = capture_cli.main
analyze_main = analyze_cli.main
generate_report = report_cli.generate_report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="一键采集、分析并生成报告")
    parser.add_argument("--task-id", default=None, help="指定任务 ID")
    parser.add_argument("--status", action="store_true", help="只查看当前任务状态")
    parser.add_argument("--restart", action="store_true", help="强制开启全新任务")
    return parser.parse_args(argv)


def resolve_task_id(args: argparse.Namespace) -> str:
    """决定本次 run 使用的 task_id，并写为当前任务。"""
    if args.restart and args.task_id:
        raise ValueError("--restart 不能和 --task-id 同时使用")

    if args.task_id:
        if not task.is_valid_task_id(args.task_id):
            raise ValueError(f"非法 --task-id：{args.task_id!r}")
        task.write_current_task_id(args.task_id)
        return args.task_id

    if not args.restart:
        current = task.read_current_task_id()
        if current:
            return current

    new_id = task.generate_task_id()
    task.write_current_task_id(new_id)
    return new_id


def _analysis_dir(task_id: str) -> str:
    return os.path.join(task.task_directory(task_id), "analysis")


def _report_path(task_id: str) -> str:
    return os.path.join(_analysis_dir(task_id), "report.html")


def _manifest_path(task_id: str, phase: str) -> str:
    return os.path.join(task.round_directory(task_id, phase), manifest.MANIFEST_NAME)


def _manifest_ready(task_id: str, phase: str) -> bool:
    return os.path.isfile(_manifest_path(task_id, phase))


def _repair_manifest_if_confirmed(
    task_id: str,
    phase: str,
    status: str,
    confirmed_statuses: set[str],
) -> bool:
    """状态已确认该轮完成时，若 manifest 丢失但有帧，则补写 manifest。"""
    if _manifest_ready(task_id, phase):
        return True
    if status not in confirmed_statuses:
        return False
    directory = task.round_directory(task_id, phase)
    if not manifest.scan_frames(directory):
        return False
    path = manifest.write_manifest(task_id, phase, directory)
    if path:
        print(f"[run] 已根据已有截图补写 {phase.upper()} manifest：{path}")
    return bool(path)


def _capture_round(
    task_id: str,
    phase: str,
    waiting_status: str,
    ready_status: str,
) -> int:
    """进入一轮采集；不删除已有截图，只追加新帧。"""
    run_state.set_status(
        task_id,
        waiting_status,
        f"正在等待 {phase.upper()} 截图；完成后按 Ctrl+Alt+Enter",
        running_pid=os.getpid(),
        heartbeat_at=run_state.now_iso(),
    )
    print(f"[run] 进入 {phase.upper()} 采集，任务：{task_id}")
    code = capture_main(["--phase", phase, "--task-id", task_id])
    if code != 0:
        run_state.set_status(task_id, run_state.STATUS_FAILED, f"{phase.upper()} 采集失败")
        return code

    if not _manifest_ready(task_id, phase):
        directory = task.round_directory(task_id, phase)
        if manifest.scan_frames(directory):
            manifest.write_manifest(task_id, phase, directory)

    if not _manifest_ready(task_id, phase):
        run_state.set_status(
            task_id,
            run_state.STATUS_FAILED,
            f"{phase.upper()} 采集结束但未找到有效 manifest",
        )
        return 1

    run_state.set_status(task_id, ready_status, f"{phase.upper()} 采集已完成")
    return 0


def _run_analysis(task_id: str) -> int:
    """执行分析与报告阶段，并更新状态。"""
    run_state.set_status(
        task_id,
        run_state.STATUS_ANALYZING,
        "正在分析 BEFORE / AFTER 差值",
        running_pid=os.getpid(),
        heartbeat_at=run_state.now_iso(),
    )

    code = analyze_main(["--task-id", task_id])
    report_path = _report_path(task_id)
    if not os.path.isfile(report_path):
        generated = generate_report(task_id, _analysis_dir(task_id))
        report_path = generated or report_path

    if not os.path.isfile(report_path):
        run_state.set_status(
            task_id,
            run_state.STATUS_FAILED,
            "分析产物已落盘，但报告生成失败；可运行 python report.py 重试",
        )
        return 1 if code == 0 else code

    if code == 0:
        run_state.set_status(task_id, run_state.STATUS_DONE, "采集、分析与报告已完成")
    else:
        run_state.set_status(
            task_id,
            run_state.STATUS_REPORT_READY,
            "报告已生成，但分析数据不完整或存在待复核项",
        )
    print(f"[run] 报告：{report_path}")
    return code


def _heartbeat_worker(task_id: str, stop_event: threading.Event) -> None:
    while not stop_event.wait(HEARTBEAT_INTERVAL_SECONDS):
        run_state.heartbeat(task_id)


def _guard_active_or_resume(task_id: str) -> bool:
    """检查活动锁；若有上次异常退出痕迹，清理锁并准备断点续跑。"""
    state = run_state.load(task_id)
    if run_state.has_active_lock(state, ACTIVE_MAX_AGE_SECONDS):
        print(
            "[run] 已有活动任务正在运行（PID "
            f"{state.get('running_pid') if state else '?'}），本次不重复启动"
        )
        return False

    if state is None:
        run_state.set_status(task_id, run_state.STATUS_WAITING_BEFORE, "新任务已创建")
        return True

    resume_count = int(state.get("resume_count") or 0) + 1
    status = state.get("status", run_state.STATUS_WAITING_BEFORE)
    run_state.set_status(
        task_id,
        status,
        "检测到上次任务未正常结束，已从断点继续",
        running_pid=None,
        heartbeat_at=None,
        resume_count=resume_count,
    )
    print(f"[run] 检测到未完成任务，状态：{status}；从断点继续")
    return True


def _print_status(args: argparse.Namespace) -> int:
    if args.task_id:
        if not task.is_valid_task_id(args.task_id):
            print(f"[run] 非法 --task-id：{args.task_id!r}")
            return 2
        task_id = args.task_id
    else:
        task_id = task.read_current_task_id() or ""
    if not task_id:
        print("[run] 当前没有任务")
        return 0

    state = run_state.load(task_id)
    print(f"[run] 任务：{task_id}")
    if state is None:
        print("[run] 状态：无状态文件（会根据 manifest/截图推断）")
    else:
        print(f"[run] 状态：{state.get('status', 'unknown')}")
        print(f"[run] 说明：{state.get('message', '')}")
        print(f"[run] 更新：{state.get('updated_at', '')}")
        if state.get("running_pid"):
            print(f"[run] 运行 PID：{state.get('running_pid')}")
    print(f"[run] BEFORE manifest：{'有' if _manifest_ready(task_id, 'before') else '无'}")
    print(f"[run] AFTER  manifest：{'有' if _manifest_ready(task_id, 'after') else '无'}")
    print(f"[run] 报告：{'有' if os.path.isfile(_report_path(task_id)) else '无'}")
    return 0


def run_once(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.status:
        return _print_status(args)

    try:
        task_id = resolve_task_id(args)
    except ValueError as exc:
        print(f"[run] 参数错误：{exc}")
        return 2

    state = run_state.load(task_id)
    if (
        state
        and state.get("status") == run_state.STATUS_DONE
        and os.path.isfile(_report_path(task_id))
        and not args.restart
    ):
        print("[run] 当前任务已完成；如需新任务请运行 python run.py --restart")
        print(f"[run] 报告：{_report_path(task_id)}")
        return 0

    if not _guard_active_or_resume(task_id):
        return 3

    run_state.mark_running(task_id)
    stop_event = threading.Event()
    worker = threading.Thread(
        target=_heartbeat_worker,
        args=(task_id, stop_event),
        daemon=True,
    )
    worker.start()

    try:
        state = run_state.load(task_id) or {}
        status = state.get("status", run_state.STATUS_WAITING_BEFORE)

        before_confirmed = {
            run_state.STATUS_BEFORE_READY,
            run_state.STATUS_AFTER_READY,
            run_state.STATUS_ANALYZING,
            run_state.STATUS_REPORT_READY,
            run_state.STATUS_DONE,
            run_state.STATUS_FAILED,
        }
        after_confirmed = {
            run_state.STATUS_AFTER_READY,
            run_state.STATUS_ANALYZING,
            run_state.STATUS_REPORT_READY,
            run_state.STATUS_DONE,
            run_state.STATUS_FAILED,
        }

        if _repair_manifest_if_confirmed(task_id, "before", status, before_confirmed):
            run_state.set_status(task_id, run_state.STATUS_BEFORE_READY, "BEFORE 已就绪")
        else:
            code = _capture_round(
                task_id,
                "before",
                run_state.STATUS_WAITING_BEFORE,
                run_state.STATUS_BEFORE_READY,
            )
            if code != 0:
                return code

        if _repair_manifest_if_confirmed(task_id, "after", status, after_confirmed):
            run_state.set_status(task_id, run_state.STATUS_AFTER_READY, "AFTER 已就绪")
        else:
            code = _capture_round(
                task_id,
                "after",
                run_state.STATUS_WAITING_AFTER,
                run_state.STATUS_AFTER_READY,
            )
            if code != 0:
                return code

        return _run_analysis(task_id)
    except KeyboardInterrupt:
        state = run_state.load(task_id) or {}
        run_state.set_status(
            task_id,
            state.get("status", run_state.STATUS_WAITING_BEFORE),
            "用户中断；重跑 python run.py 可从断点继续",
        )
        print("\n[run] 已中断，状态已保存")
        return 130
    finally:
        stop_event.set()
        worker.join(timeout=1)
        run_state.clear_running(task_id)


def main(argv: list[str] | None = None) -> int:
    return run_once(argv)


if __name__ == "__main__":
    sys.exit(main())
