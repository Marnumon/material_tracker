"""任务显示名映射：把不易分辨的 task_id 变成可读的任务名。

背景：
- task_id 由采集时间生成，形如 20261212_165304，只是一串时间戳，
  在下拉列表里难以分辨"这是哪一次任务"。
- 本模块只影响"显示"，不改 task_id、不动目录名、不动任何分析数据。
  所有内部仍以稳定 task_id 为准。

命名规则（auto_label）：
- 从时间戳解析出日期与时间，形如 "12-12 16:53"（只保留时间，不再附净变化）；
- 无法解析的自定义 task_id 原样显示，不猜测。

字典文件（默认 data/task_labels.json）格式：
    {"20261212_165304": "雪地场景测试"}
未列出的任务自动按上面规则生成显示名；用户可按需给某次任务起业务名。
文件缺失/损坏/非法项不影响显示，一律回退到自动名。
"""

from __future__ import annotations

import os
import re
from typing import Any

from modules import storage

DEFAULT_FILENAME = "task_labels.json"
_TASK_TIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})$")


def default_path() -> str:
    """返回默认字典路径：data/task_labels.json（相对项目根）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", DEFAULT_FILENAME)


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def load(path: str | None = None) -> dict[str, str]:
    """读取任务显示名字典；只保留非空字符串键和值，非法项忽略。"""
    data = storage.load_json(path or default_path())
    if not isinstance(data, dict):
        return {}
    result: dict[str, str] = {}
    for key, value in data.items():
        task_id, label = _clean(key), _clean(value)
        if task_id and label:
            result[task_id] = label
    return result


def save(labels: dict[str, str], path: str | None = None) -> bool:
    """原子写入显示名字典（用户手动改名时调用）。"""
    import json

    target = path or default_path()
    payload = {_clean(k): _clean(v) for k, v in labels.items() if _clean(k) and _clean(v)}
    tmp = target + ".tmp"
    try:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        return True
    except (OSError, TypeError, ValueError) as exc:
        print(f"[task_labels] 写入失败：{target}（{exc}）")
        return False


def set_label(task_id: str, label: str, path: str | None = None) -> dict[str, str]:
    """设置单个任务显示名（空字符串表示清除，回到自动名），返回最新字典。"""
    labels = load(path)
    task_id, label = _clean(task_id), _clean(label)
    if not task_id:
        return labels
    if label:
        labels[task_id] = label
    else:
        labels.pop(task_id, None)
    save(labels, path)
    return labels


def auto_label(task_id: Any, summary: dict[str, Any] | None = None) -> str:
    """从 task_id 时间戳生成可读名，只保留日期与时间。

    summary 参数仅为兼容旧调用方保留，不再参与命名；净变化由任务面板独立列展示。
    时间戳不合规则原样返回 task_id，不臆造含义。
    """
    key = _clean(task_id)
    match = _TASK_TIME_RE.fullmatch(key)
    if not match:
        return key
    _year, month, day, hour, minute, _second = match.groups()
    return f"{int(month):02d}-{int(day):02d} {hour}:{minute}"


def display_label(
    task_id: Any,
    summary: dict[str, Any] | None = None,
    labels: dict[str, str] | None = None,
) -> str:
    """显示名：用户字典优先，否则按时间戳自动生成。"""
    key = _clean(task_id)
    if labels and key in labels:
        return labels[key]
    return auto_label(key, summary)


def display_with_id(
    task_id: Any,
    summary: dict[str, Any] | None = None,
    labels: dict[str, str] | None = None,
) -> str:
    """下拉展示文本：`显示名（task_id）`，保证可追溯到稳定键。"""
    key = _clean(task_id)
    label = display_label(key, summary, labels)
    if label and label != key:
        return f"{label}（{key}）"
    return key
