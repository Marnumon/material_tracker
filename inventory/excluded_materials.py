"""展示层排除名单：不再计入采集物统计的 material_id。

用户确认「蜂窝」「火焰石」「美愿结晶」严格来说不是需要统计的采集物：
- 其识别模板与结算图标资源已删除，新任务不会再识别出这些 id；
- 历史分析 JSON 中仍可能残留这些 id。按「原始识别证据只读」原则，历史
  文件一律不改动，由本名单在看板/历史汇总等展示层统一过滤。

这里只影响展示与统计口径，不参与识别、快照、比较，也不改任何落盘证据。
"""

from __future__ import annotations

from typing import Any, Iterable

EXCLUDED_MATERIAL_IDS = frozenset({"蜂窝", "火焰石", "美愿结晶"})


def is_excluded(material_id: Any) -> bool:
    """判断某 material_id 是否应从采集物统计中排除。"""
    return str(material_id) in EXCLUDED_MATERIAL_IDS


def filter_id(value: Any) -> str:
    """规范化 material_id：排除项返回空串，其余返回原字符串。"""
    key = str(value)
    return "" if key in EXCLUDED_MATERIAL_IDS else key


def filter_dict(materials: dict[str, Any]) -> dict[str, Any]:
    """过滤 {material_id: ...} 形式的映射，排除名单内的键。"""
    return {key: value for key, value in materials.items() if not is_excluded(key)}


def filter_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤带 material_id 字段的行列表（comparison 的 net/unmatched 等）。"""
    return [row for row in rows if not is_excluded(row.get("material_id", ""))]
