"""材料差值分析入口：从项目根目录运行。

    python analyze.py                            # 分析当前任务（current_task.json）
    python analyze.py --task-id 20261212_163000  # 指定任务
    python analyze.py --task-id X --before-dir D --after-dir E  # 自定义轮次目录

做两件事：
1. 对 BEFORE / AFTER 两轮截图各跑一次完整识别链路，构建库存快照；
2. 比较两轮快照，把增加/减少/净变化与快照一起落盘到
   data/tasks/<task_id>/analysis/，并自动生成可读的 report.html；
   报告生成失败只提示、不影响分析结果与返回码。

原则：
- 只读原始截图，不删除、不移动、不覆盖任何帧。
- 轮次缺帧或快照不完整时不算差值，不把缺口当作 0；失败原因写入结果。
- 快照/结果都带 schema_version；失败状态一律保留。
"""

from __future__ import annotations

import argparse
import os
import sys

import history
from inventory import manifest, task
from inventory.pipeline import RoundAnalysis, analyze_round
from models.schema import ComparisonResult
from modules import storage
from modules.comparator import compare_snapshots
from report import generate_report
from report_data import save_report_data


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="洛克王国材料差值分析")
    parser.add_argument(
        "--task-id",
        default=None,
        help="任务 ID（默认读取 current_task.json）",
    )
    parser.add_argument("--before-dir", default=None, help="覆盖 BEFORE 轮次目录")
    parser.add_argument("--after-dir", default=None, help="覆盖 AFTER 轮次目录")
    parser.add_argument("--output-dir", default=None, help="覆盖分析结果输出目录")
    return parser.parse_args(argv)


def resolve_paths(args: argparse.Namespace) -> tuple[str, str, str, str]:
    """解析 task_id 与三个目录，失败时抛 ValueError。"""
    task_id = args.task_id or task.read_current_task_id()
    if not task_id:
        raise ValueError("未指定 --task-id，且没有当前任务可分析")
    if not task.is_valid_task_id(task_id):
        raise ValueError(f"非法 --task-id：{task_id!r}")

    before_dir = args.before_dir or task.round_directory(task_id, task.PHASE_BEFORE)
    after_dir = args.after_dir or task.round_directory(task_id, task.PHASE_AFTER)
    output_dir = args.output_dir or os.path.join(task.task_directory(task_id), "analysis")
    return task_id, before_dir, after_dir, output_dir


def _history_paths(output_dir: str) -> tuple[str, str] | None:
    """仅当输出目录位于默认 data/tasks 时返回历史页的输入/输出目录。

    自定义 --output-dir 多用于测试或实验，不自动写项目级历史页。
    """
    tasks_root = os.path.dirname(os.path.dirname(os.path.abspath(output_dir)))
    expected = os.path.abspath(history.DEFAULT_TASKS_DIR)
    if os.path.normcase(tasks_root) != os.path.normcase(expected):
        return None
    return tasks_root, os.path.join(os.path.dirname(tasks_root), "history")


def _guard_empty_round(result: RoundAnalysis, phase: str) -> None:
    """空轮次不能生成 complete 快照，否则缺失材料会被当作 0 算成减少。"""
    if result.frame_count:
        return
    result.snapshot.completeness = "incomplete"
    note = f"{phase} 轮次目录无 frame_*.png，无法构建快照"
    result.snapshot.failure_reason = "; ".join(
        part for part in (result.snapshot.failure_reason, note) if part
    )


def _guard_manifest(directory: str, result: RoundAnalysis, phase: str) -> None:
    """清单标记坏帧时禁止比较，避免把读不出的截图当成空背包。"""
    payload = manifest.read_manifest(directory)
    data = payload.get("payload") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("status") in (None, "ok"):
        return
    note = f"{phase} 轮次清单状态为 {data['status']}（存在无法读取的截图）"
    result.snapshot.completeness = "incomplete"
    result.snapshot.failure_reason = "; ".join(
        part for part in (result.snapshot.failure_reason, note) if part
    )


def _print_round(label: str, result: RoundAnalysis) -> None:
    """打印一轮的链路与快照统计。"""
    snap = result.snapshot
    print(
        f"[{label}] {result.frame_count} 帧 / {result.raw_observation_count} 次观察 "
        f"-> {result.stack_count} 堆叠格（跨帧重叠 {result.overlap_count} 格只计一次）"
    )
    print(
        f"[{label}] 行偏移 {result.offsets}；快照 {snap.completeness}；"
        f"{len(snap.materials)} 种材料；"
        f"非采集物 {snap.ignored_stack_count} 格（不参与统计）"
    )
    if snap.failure_reason:
        preview = snap.failure_reason[:200]
        suffix = "…" if len(snap.failure_reason) > 200 else ""
        print(f"[{label}] 未解析项：{preview}{suffix}")
    if snap.resolution_notes:
        preview = "；".join(snap.resolution_notes[:2])
        suffix = "…" if len(snap.resolution_notes) > 2 else ""
        print(f"[{label}] 已消解残缺观察 {len(snap.resolution_notes)} 项：{preview}{suffix}")


def _print_comparison(result: ComparisonResult) -> None:
    """打印差值摘要。"""
    print(
        f"[差值] {result.completeness}：增加 {len(result.increased)} 项，"
        f"减少 {len(result.decreased)} 项，净变化 {len(result.net)} 项"
    )
    for label, items in (("增加", result.increased), ("减少", result.decreased)):
        for diff in items[:20]:
            sign = "+" if diff.delta > 0 else ""
            flag = "  ⚠数量突变待复核" if diff.reason else ""
            print(
                f"  [{label}] {diff.material_id}: "
                f"{diff.before} -> {diff.after} ({sign}{diff.delta}){flag}"
            )
        if len(items) > 20:
            print(f"  [{label}] 其余 {len(items) - 20} 项见结果文件")
    severity_label = {"high": "高", "medium": "中", "low": "低"}
    for item in result.unmatched[:20]:
        side = "BEFORE" if item.present_in == "before" else "AFTER"
        label = severity_label.get(item.severity, item.severity)
        print(
            f"  [无法比较/{label}] {item.material_id}: 仅 {side} 有 {item.quantity}"
        )
    if len(result.unmatched) > 20:
        print(f"  [无法比较] 其余 {len(result.unmatched) - 20} 项见结果文件")
    if result.failure_reason:
        print(f"[差值] {result.failure_reason}")


def main(argv: list[str] | None = None) -> int:
    """执行分析。返回 0 成功、1 数据不完整、2 参数错误。"""
    args = parse_args(argv)
    try:
        task_id, before_dir, after_dir, output_dir = resolve_paths(args)
    except ValueError as exc:
        print(f"[analyze] 参数错误：{exc}")
        return 2

    before_frames = manifest.scan_frames(before_dir)
    after_frames = manifest.scan_frames(after_dir)
    missing = [
        name for name, frames in (("BEFORE", before_frames), ("AFTER", after_frames))
        if not frames
    ]
    if missing:
        print(f"[analyze] 轮次无截图：{', '.join(missing)}（不会把缺失当作 0）")

    print(f"[analyze] 任务：{task_id}")
    print(f"[analyze] BEFORE：{before_dir}")
    print(f"[analyze] AFTER ：{after_dir}")

    before = analyze_round(before_frames, task_id, task.PHASE_BEFORE)
    after = analyze_round(after_frames, task_id, task.PHASE_AFTER)
    _guard_empty_round(before, task.PHASE_BEFORE)
    _guard_empty_round(after, task.PHASE_AFTER)
    _guard_manifest(before_dir, before, task.PHASE_BEFORE)
    _guard_manifest(after_dir, after, task.PHASE_AFTER)
    _print_round("BEFORE", before)
    _print_round("AFTER ", after)

    comparison = compare_snapshots(before.snapshot, after.snapshot, task_id=task_id)
    _print_comparison(comparison)

    os.makedirs(output_dir, exist_ok=True)
    paths = {
        "before": os.path.join(output_dir, "before_snapshot.json"),
        "after": os.path.join(output_dir, "after_snapshot.json"),
        "comparison": os.path.join(output_dir, "comparison.json"),
    }
    saved = (
        storage.save_snapshot(before.snapshot, paths["before"])
        and storage.save_snapshot(after.snapshot, paths["after"])
        and storage.save_result(comparison, paths["comparison"])
    )
    if not saved:
        print("[analyze] 结果落盘失败，请检查输出目录权限")
        return 1
    for kind in ("before", "after", "comparison"):
        print(f"[analyze] 已保存 {kind}：{paths[kind]}")

    # 统一报告数据供 UI/后续报告页读取；失败只提示，不影响分析本身。
    report_data_path = save_report_data(task_id, output_dir)
    if report_data_path:
        print(f"[analyze] 已保存 report_data：{report_data_path}")
    else:
        print("[analyze] report_data 生成失败（不影响分析结果）")

    # 报告是附加产物：生成失败只提示，不改变分析本身的返回码。
    report_path = generate_report(task_id, output_dir)
    if report_path:
        print(f"[analyze] 已生成可读报告：{report_path}")
    else:
        print("[analyze] 报告生成失败（不影响分析结果），可单独运行 report.py 重试")

    # 历史页是附加产物：只在默认任务目录内刷新，失败不改变 analyze 返回码。
    history_paths = _history_paths(output_dir)
    if history_paths:
        history_path = history.generate_history(*history_paths)
        if history_path:
            print(f"[analyze] 已刷新历史页：{history_path}")
        else:
            print("[analyze] 历史页刷新失败（不影响分析结果）")

    if comparison.completeness == "incomplete":
        print("[analyze] 数据不完整，未计算差值；补齐两轮截图后重跑本命令")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
