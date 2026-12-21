"""分析结果统一读取：桌面看板与历史汇总共用同一读取口径。

读取 data/tasks/<task_id>/analysis/ 下的分析结果：
- 优先 report_data.json 的 payload.final（已应用用户修正的最终结果）；
- 没有可用 report_data.json 时回退原始 before/after/comparison JSON；
- 只读，不改动任何落盘证据；展示层排除名单内的材料不进入数量汇总。
"""

from __future__ import annotations

import os
from typing import Any

from inventory import excluded_materials
from modules import storage


def parse_optional_int(value: Any) -> int | None:
    """宽松整数解析：bool 与无法解析的值返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return None


def to_int(value: Any, default: int = 0) -> int:
    """宽松整数解析：无法解析时返回 default。"""
    parsed = parse_optional_int(value)
    return default if parsed is None else parsed


def load_payload(path: str) -> dict[str, Any] | None:
    """读取信封 JSON 的 payload 字典；缺失或结构不符返回 None。"""
    data = storage.load_json(path)
    if not isinstance(data, dict):
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


def read_analysis(
    analysis_dir: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, dict[str, Any] | None] | None:
    """读取一份分析结果，返回 before/after/comparison、来源与 report_data。"""
    report_payload = load_payload(os.path.join(analysis_dir, "report_data.json"))
    if isinstance(report_payload, dict) and isinstance(report_payload.get("final"), dict):
        final = report_payload["final"]
        before, after, comparison = (
            final.get("before"),
            final.get("after"),
            final.get("comparison"),
        )
        if all(isinstance(item, dict) for item in (before, after, comparison)):
            return before, after, comparison, "report_data", report_payload

    before = load_payload(os.path.join(analysis_dir, "before_snapshot.json"))
    after = load_payload(os.path.join(analysis_dir, "after_snapshot.json"))
    comparison = load_payload(os.path.join(analysis_dir, "comparison.json"))
    if all(isinstance(item, dict) for item in (before, after, comparison)):
        return before, after, comparison, "raw", None
    return None


def material_details(payload: dict[str, Any]) -> dict[str, dict[str, int]]:
    """把快照 payload 转成 {material_id: {quantity, stack_count}}。

    展示层排除名单内的材料（用户认定非采集物）不计入，原始 JSON 不改。
    """
    result: dict[str, dict[str, int]] = {}
    raw = payload.get("materials", {})
    if not isinstance(raw, dict):
        return result
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        material_id = str(value.get("material_id") or key)
        if excluded_materials.is_excluded(material_id):
            continue
        result[material_id] = {
            "quantity": to_int(value.get("quantity", 0)),
            "stack_count": to_int(value.get("stack_count", 1), 1),
        }
    return result


def material_quantities(payload: dict[str, Any]) -> dict[str, int]:
    """把快照 payload 转成 {material_id: quantity}，同样跳过排除名单。"""
    return {
        material_id: detail["quantity"]
        for material_id, detail in material_details(payload).items()
    }
