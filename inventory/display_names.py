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

用户维护方式：直接编辑 JSON；也可用 ensure_template() 从 templates/ 的
文件名生成一个"键=值"的初始模板，再按需改值。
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


def display_with_id(material_id: Any, names: dict[str, str] | None = None) -> str:
    """生成展示文本：配置了别名时显示 `别名（ID）`，否则只显示 ID。

    别名与 ID 不同时才附带原 ID，保证任何改动都可追溯到稳定键。
    """
    key = _clean(material_id)
    name = display_name(key, names)
    if name and name != key:
        return f"{name}（{key}）"
    return name


def template_from_ids(material_ids: list[Any]) -> dict[str, str]:
    """由材料 ID 列表生成"键=值"的初始字典模板，供用户编辑。"""
    result: dict[str, str] = {}
    for material_id in material_ids:
        key = _clean(material_id)
        if key and key not in result:
            result[key] = key
    return dict(sorted(result.items()))


def template_from_directory(templates_dir: str) -> dict[str, str]:
    """从模板目录的文件名（去扩展名）生成初始字典模板。"""
    ids: list[str] = []
    if os.path.isdir(templates_dir):
        for name in os.listdir(templates_dir):
            if name.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")):
                ids.append(os.path.splitext(name)[0])
    return template_from_ids(ids)


def save_template(material_ids: list[Any], path: str | None = None) -> str | None:
    """写入初始字典模板（键=值）；返回路径，失败返回 None。

    只用于首次生成/补全模板，不会覆盖已有字典（避免抹掉用户改过的显示名）。
    """
    target = path or default_path()
    if os.path.exists(target):
        existing = load(target)
        if existing:
            return None
    payload = template_from_ids(material_ids)
    ok = storage.save_raw(payload, target)
    return target if ok else None
