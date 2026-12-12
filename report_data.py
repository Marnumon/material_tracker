"""生成 UI/报告可直接读取的统一 report_data.json。

原始数据仍然保存在 comparison.json / before_snapshot.json /
after_snapshot.json。用户修正保存在 corrections.json。
report_data.json 只描述：
- raw：原始识别结果，只读；
- final：应用用户修正后的最终展示结果；
- corrections：本次应用了哪些修正、哪些修正无效、哪些修正被跳过。

若存在有效修正，最终差值会基于修正后的快照重新计算；没有修正时，
final.comparison 直接使用原始 comparison，保证不改变现有行为。
"""

from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from typing import Any

from inventory import corrections
from models.schema import (
    SCHEMA_VERSION,
    InventorySnapshot,
    MaterialTotal,
)
from modules import storage
from modules.comparator import compare_snapshots

REPORT_DATA_FILENAME = "report_data.json"
KIND_REPORT_DATA = "report_data"


def report_data_path(analysis_dir: str) -> str:
    return os.path.join(analysis_dir, REPORT_DATA_FILENAME)


def _load_payload(path: str) -> dict[str, Any] | None:
    data = storage.load_json(path)
    if not isinstance(data, dict):
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return default


def _snapshot_from_payload(
    payload: dict[str, Any],
    task_id: str,
    phase: str,
) -> InventorySnapshot:
    """把快照 payload 转成 dataclass，供比较器复用。"""
    materials: dict[str, MaterialTotal] = {}
    raw_materials = payload.get("materials", {})
    if isinstance(raw_materials, dict):
        for key, value in raw_materials.items():
            if not isinstance(value, dict):
                continue
            material_id = str(value.get("material_id") or key)
            materials[material_id] = MaterialTotal(
                material_id=material_id,
                quantity=_int(value.get("quantity", 0)),
                stack_count=_int(value.get("stack_count", 1), 1),
            )

    observation_ids = payload.get("observation_ids", [])
    resolution_notes = payload.get("resolution_notes", [])
    return InventorySnapshot(
        task_id=str(payload.get("task_id") or task_id),
        phase=str(payload.get("phase") or phase),
        materials=materials,
        completeness=str(payload.get("completeness", "incomplete")),
        observation_ids=[str(item) for item in observation_ids] if isinstance(observation_ids, list) else [],
        ignored_stack_count=_int(payload.get("ignored_stack_count", 0)),
        failure_reason=str(payload.get("failure_reason", "")),
        resolution_notes=[str(item) for item in resolution_notes] if isinstance(resolution_notes, list) else [],
        ignored_count=_int(payload.get("ignored_count", 0)),
    )


def _apply_corrections(
    before: dict[str, Any],
    after: dict[str, Any],
    correction_items: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """把修正应用到快照副本，返回最终快照、已应用与跳过记录。"""
    final_before = deepcopy(before)
    final_after = deepcopy(after)
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    snapshots = {"before": final_before, "after": final_after}
    for item in correction_items:
        phase = str(item.get("phase", ""))
        snapshot = snapshots.get(phase)
        if snapshot is None:
            skipped.append({"id": item.get("id"), "reason": f"未知阶段：{phase}"})
            continue
        materials = snapshot.get("materials")
        if not isinstance(materials, dict):
            materials = {}
            snapshot["materials"] = materials

        material_id = str(item.get("material_id", ""))
        kind = str(item.get("type", ""))
        original = deepcopy(materials.get(material_id))

        if kind == corrections.TYPE_SET_MATERIAL:
            materials[material_id] = {
                "material_id": material_id,
                "quantity": _int(item.get("quantity", 0)),
                "stack_count": _int(item.get("stack_count", 1), 1),
                "source": "user",
                "original": original,
            }
            applied.append(
                {
                    "id": item.get("id"),
                    "type": kind,
                    "phase": phase,
                    "material_id": material_id,
                    "quantity": materials[material_id]["quantity"],
                    "reason": item.get("reason", ""),
                }
            )
            continue

        if kind == corrections.TYPE_REMOVE_MATERIAL:
            if material_id not in materials:
                skipped.append(
                    {
                        "id": item.get("id"),
                        "type": kind,
                        "phase": phase,
                        "material_id": material_id,
                        "reason": "材料中不存在，已跳过",
                    }
                )
                continue
            del materials[material_id]
            applied.append(
                {
                    "id": item.get("id"),
                    "type": kind,
                    "phase": phase,
                    "material_id": material_id,
                    "original": original,
                    "reason": item.get("reason", ""),
                }
            )
            continue

        skipped.append({"id": item.get("id"), "reason": f"未知修正类型：{kind}"})

    return final_before, final_after, applied, skipped


def build_report_data(
    task_id: str,
    analysis_dir: str,
    generated_at: str | None = None,
) -> dict[str, Any] | None:
    """读取分析结果与用户修正，构造 report_data。缺原始结果时返回 None。"""
    before = storage.load_json(os.path.join(analysis_dir, "before_snapshot.json"))
    after = storage.load_json(os.path.join(analysis_dir, "after_snapshot.json"))
    comparison = storage.load_json(os.path.join(analysis_dir, "comparison.json"))
    before_payload = before.get("payload") if isinstance(before, dict) else None
    after_payload = after.get("payload") if isinstance(after, dict) else None
    comparison_payload = comparison.get("payload") if isinstance(comparison, dict) else None
    if not all(isinstance(item, dict) for item in (before_payload, after_payload, comparison_payload)):
        return None

    correction_data = corrections.load_corrections(analysis_dir)
    correction_payload = correction_data.get("payload", {})
    correction_items = correction_payload.get("corrections", [])
    if not isinstance(correction_items, list):
        correction_items = []

    raw_before = deepcopy(before_payload)
    raw_after = deepcopy(after_payload)
    raw_comparison = deepcopy(comparison_payload)

    final_before, final_after, applied, skipped = _apply_corrections(
        raw_before, raw_after, correction_items
    )

    if applied:
        before_snapshot = _snapshot_from_payload(final_before, task_id, "before")
        after_snapshot = _snapshot_from_payload(final_after, task_id, "after")
        final_comparison = asdict(compare_snapshots(before_snapshot, after_snapshot, task_id))
        final_comparison["source"] = "recomputed_from_user_corrections"
        final_comparison["applied_correction_ids"] = [
            str(item.get("id", "")) for item in applied
        ]
    else:
        final_comparison = deepcopy(raw_comparison)

    payload = {
        "task_id": task_id,
        "generated_at": generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sources": {
            "before_snapshot": "before_snapshot.json",
            "after_snapshot": "after_snapshot.json",
            "comparison": "comparison.json",
            "corrections": corrections.CORRECTIONS_FILENAME,
        },
        "raw": {
            "before": raw_before,
            "after": raw_after,
            "comparison": raw_comparison,
        },
        "final": {
            "before": final_before,
            "after": final_after,
            "comparison": final_comparison,
        },
        "corrections": {
            "applied": applied,
            "skipped": skipped,
            "invalid": correction_payload.get("invalid_corrections", []),
            "source_path": correction_data.get("source_path", ""),
        },
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_REPORT_DATA,
        "payload": payload,
    }


def save_report_data(task_id: str, analysis_dir: str) -> str | None:
    """生成并落盘 report_data.json；失败返回 None。"""
    data = build_report_data(task_id, analysis_dir)
    if data is None:
        return None
    path = os.path.join(analysis_dir, REPORT_DATA_FILENAME)
    return path if storage.save_raw(data, path) else None
