"""材料显示名字典：稳定 material_id → 用户可读的 display_name。

背景：
- material_id 是稳定键，来自 templates/ 模板文件名；当前项目里它已是中文，
  但未来可能换成英文/拼音 ID，或用户想给某个材料起更易读的别名。
- display_name 只影响"显示"，不参与识别、关联、快照、比较与修正匹配。
  所有落盘 JSON 仍以 material_id 为准，改显示名不会动原始证据。

字典文件（默认 data/material_names.json）格式：
    {
      "short_mu_lian": "短木莲",
      "wood": "木材"
    }
未列出的 material_id 一律原样显示；缺失/损坏/非法项不会中断报告生成。

用户维护方式：直接编辑 JSON；未配置的材料按原 material_id 显示。
"""

from __future__ import annotations

import os
from typing import Any

from modules import storage

DEFAULT_FILENAME = "material_names.json"


def default_path() -> str:
    """返回默认字典路径：data/material_names.json（相对项目根）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", DEFAULT_FILENAME)


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def load(path: str | None = None) -> dict[str, str]:
    """读取显示名字典；只保留非空字符串键和值，非法项静默忽略。

    文件缺失/损坏时返回空字典，调用方据此原样显示 material_id。
    """
    target = path or default_path()
    data = storage.load_json(target)
    if not isinstance(data, dict):
        return {}
    result: dict[str, str] = {}
    for key, value in data.items():
        name = _clean(key)
        display = _clean(value)
        if name and display:
            result[name] = display
    return result


def display_name(material_id: Any, names: dict[str, str] | None = None) -> str:
    """返回材料显示名；未配置或字典为空时返回 material_id 本身。"""
    key = _clean(material_id)
    if names and key in names:
        return names[key]
    return key
