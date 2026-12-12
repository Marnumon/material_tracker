"""用户手动修正数据结构与读写。

修正只覆盖展示/最终报告数据，不修改原始识别 JSON，也不改任何截图。
当前支持两类最小操作：
- set_material：设置某轮快照中某材料的数量/堆叠格数；材料不存在时表示补录漏识别。
- remove_material：删除某轮快照中某材料；用于确认误识别或非采集物。

所有无效修正都保留原因，不静默丢弃。
"""

from __future__ import annotations

import os
from typing import Any

from models.schema import SCHEMA_VERSION
from modules import storage

CORRECTIONS_FILENAME = "corrections.json"
KIND_CORRECTIONS = "corrections"
TYPE_SET_MATERIAL = "set_material"
TYPE_REMOVE_MATERIAL = "remove_material"
VALID_TYPES = {TYPE_SET_MATERIAL, TYPE_REMOVE_MATERIAL}
VALID_PHASES = {"before", "after"}


def corrections_path(analysis_dir: str) -> str:
    return os.path.join(analysis_dir, CORRECTIONS_FILENAME)


def _default_payload(task_id: str = "") -> dict[str, Any]:
    return {
        "task_id": task_id,
        "corrections": [],
        "invalid_corrections": [],
    }


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return None


def normalize_correction(item: Any, index: int = 0) -> tuple[dict[str, Any] | None, str]:
    """校验并归一化单条修正；返回 (修正, 错误原因)。"""
    if not isinstance(item, dict):
        return None, f"第 {index + 1} 条修正不是对象"

    correction_id = str(item.get("id") or f"correction_{index + 1}")
    kind = str(item.get("type", "")).strip()
    phase = str(item.get("phase", "")).strip().lower()
    material_id = str(item.get("material_id", "")).strip()
    reason = str(item.get("reason", "")).strip()
    note = str(item.get("note", "")).strip()

    if kind not in VALID_TYPES:
        return None, f"{correction_id}: 未知 type={kind!r}"
    if phase not in VALID_PHASES:
        return None, f"{correction_id}: phase 必须是 before/after"
    if not material_id:
        return None, f"{correction_id}: material_id 不能为空"

    base: dict[str, Any] = {
        "id": correction_id,
        "type": kind,
        "phase": phase,
        "material_id": material_id,
        "reason": reason,
        "note": note,
    }

    if kind == TYPE_SET_MATERIAL:
        quantity = _as_int(item.get("quantity"))
        if quantity is None or quantity < 0:
            return None, f"{correction_id}: quantity 必须是非负整数"
        stack_count = _as_int(item.get("stack_count", 1))
        if stack_count is None or stack_count < 0:
            return None, f"{correction_id}: stack_count 必须是非负整数"
        base["quantity"] = quantity
        base["stack_count"] = stack_count
        return base, ""

    return base, ""


def load_corrections(analysis_dir: str) -> dict[str, Any]:
    """读取 corrections.json；文件缺失/损坏时返回空结构并保留错误说明。"""
    path = corrections_path(analysis_dir)
    data = storage.load_json(path)
    if not data:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_CORRECTIONS,
            "payload": _default_payload(),
            "source_path": path,
        }
    if "payload" not in data or not isinstance(data["payload"], dict):
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_CORRECTIONS,
            "payload": _default_payload(),
            "source_path": path,
            "invalid_corrections": [{"reason": "corrections.json 缺少 payload 对象"}],
        }

    payload = data["payload"]
    task_id = str(payload.get("task_id", ""))
    raw_items = payload.get("corrections", [])
    if not isinstance(raw_items, list):
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_CORRECTIONS,
            "payload": _default_payload(task_id),
            "source_path": path,
            "invalid_corrections": [{"reason": "corrections 必须是数组"}],
        }

    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []

    # save_corrections 已把无效项单独存进 invalid_corrections；读取时必须保留，
    # 否则用户能看到曾修正过什么，却看不到哪条被拒绝及原因。
    raw_invalid = payload.get("invalid_corrections", [])
    if isinstance(raw_invalid, list):
        for index, item in enumerate(raw_invalid):
            if isinstance(item, dict):
                invalid.append(item)
            else:
                invalid.append(
                    {"index": index, "item": item, "reason": "无效修正记录不是对象"}
                )

    for index, item in enumerate(raw_items):
        normalized, error = normalize_correction(item, index)
        if normalized is None:
            invalid.append({"index": index, "item": item, "reason": error})
        else:
            valid.append(normalized)

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_CORRECTIONS,
        "payload": {
            "task_id": task_id,
            "corrections": valid,
            "invalid_corrections": invalid,
        },
        "source_path": path,
    }


def save_corrections(task_id: str, analysis_dir: str, corrections: list[dict[str, Any]]) -> str | None:
    """保存用户修正，返回文件路径；失败返回 None。"""
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for index, item in enumerate(corrections):
        normalized, error = normalize_correction(item, index)
        if normalized is None:
            invalid.append({"index": index, "item": item, "reason": error})
        else:
            valid.append(normalized)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_CORRECTIONS,
        "payload": {
            "task_id": task_id,
            "corrections": valid,
            "invalid_corrections": invalid,
        },
    }
    path = corrections_path(analysis_dir)
    return path if storage.save_raw(payload, path) else None
