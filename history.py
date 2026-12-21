"""历史任务数据聚合（供桌面任务面板读取）。

读取 data/tasks/<task_id>/analysis/ 下的分析结果：
- 优先使用 report_data.json 的 final（包含用户修正后的最终数据）；
- 没有 report_data.json 时回退原始 before/after/comparison JSON；
- 缺少分析结果的目录直接跳过，不改动任何原始证据。

只做数据聚合，不生成任何 html 页面；页面生成功能已移除。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from inventory import analysis_reader, excluded_materials, task

DEFAULT_TASKS_DIR = task.TASKS_DIR


def _sum_quantities(materials: dict[str, int]) -> int:
    return sum(materials.values())


def _file_timestamp(path: str) -> str:
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return ""


def _summarize_task(task_id: str, analysis_dir: str) -> dict[str, Any] | None:
    loaded = analysis_reader.read_analysis(analysis_dir)
    if loaded is None:
        return None
    before, after, comparison, source, report_payload = loaded

    before_materials = analysis_reader.material_quantities(before)
    after_materials = analysis_reader.material_quantities(after)
    before_total = _sum_quantities(before_materials)
    after_total = _sum_quantities(after_materials)

    corrections = report_payload.get("corrections", {}) if report_payload else {}
    applied = corrections.get("applied", []) if isinstance(corrections, dict) else []
    correction_count = len(applied) if isinstance(applied, list) else 0

    comparison_path = os.path.join(analysis_dir, "comparison.json")
    generated_at = ""
    if report_payload and isinstance(report_payload.get("generated_at"), str):
        generated_at = report_payload["generated_at"]
    if not generated_at:
        generated_at = _file_timestamp(comparison_path)
    if not generated_at:
        generated_at = _file_timestamp(analysis_dir)

    increased = excluded_materials.filter_rows(comparison.get("increased", []) or [])
    decreased = excluded_materials.filter_rows(comparison.get("decreased", []) or [])
    unmatched = excluded_materials.filter_rows(comparison.get("unmatched", []) or [])
    return {
        "task_id": task_id,
        "generated_at": generated_at,
        "source": source,
        "analysis_dir": analysis_dir,
        "completeness": str(comparison.get("completeness", "unknown")),
        "before_total": before_total,
        "after_total": after_total,
        "net_delta": after_total - before_total,
        "material_count": len(set(before_materials) | set(after_materials)),
        "changed_count": len(increased) + len(decreased),
        "unmatched_count": len(unmatched),
        "correction_count": correction_count,
        "materials": {"before": before_materials, "after": after_materials},
    }


def collect_tasks(tasks_dir: str | None = None) -> list[dict[str, Any]]:
    """扫描任务目录，按 task_id 升序返回可汇总的任务。"""
    root = tasks_dir or DEFAULT_TASKS_DIR
    if not os.path.isdir(root):
        return []
    tasks: list[dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        if not task.is_valid_task_id(name):
            continue
        analysis_dir = os.path.join(root, name, "analysis")
        if not os.path.isdir(analysis_dir):
            continue
        summary = _summarize_task(name, analysis_dir)
        if summary is not None:
            tasks.append(summary)
    return tasks
