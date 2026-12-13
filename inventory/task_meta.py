"""任务元数据：任务备注（description）的持久化字典。

任务面板里每行的「描述」列由本模块管理，与识别证据完全无关：
- 只存用户填写的自由文本，默认空字符串；
- 不改 task_id、不动目录、不碰截图与 analysis JSON；
- 文件缺失、损坏、非法项一律忽略，不影响面板显示。

字典文件（默认 data/task_notes.json）格式：
    {"20261212_165304": "雪地场景回归测试"}
写入采用临时文件 + os.replace，避免半截 JSON。
"""

from __future__ import annotations

import os
from typing import Any

from modules import storage

DEFAULT_FILENAME = "task_notes.json"


def default_path() -> str:
    """返回默认字典路径：data/task_notes.json（相对项目根）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", DEFAULT_FILENAME)


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def load(path: str | None = None) -> dict[str, str]:
    """读取备注字典；只保留非空字符串键和值，非法项忽略。"""
    data = storage.load_json(path or default_path())
    if not isinstance(data, dict):
        return {}
    result: dict[str, str] = {}
    for key, value in data.items():
        task_id, note = _clean(key), _clean(value)
        if task_id and note:
            result[task_id] = note
    return result


def save(notes: dict[str, str], path: str | None = None) -> bool:
    """原子写入备注字典。"""
    target = path or default_path()
    payload = {_clean(k): _clean(v) for k, v in notes.items() if _clean(k) and _clean(v)}
    tmp = target + ".tmp"
    try:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            import json

            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        return True
    except (OSError, TypeError, ValueError) as exc:
        print(f"[task_meta] 写入失败：{target}（{exc}）")
        return False


def set_note(task_id: str, note: str, path: str | None = None) -> dict[str, str]:
    """设置单个任务备注（空字符串表示清除），返回最新字典。"""
    notes = load(path)
    task_id, note = _clean(task_id), _clean(note)
    if not task_id:
        return notes
    if note:
        notes[task_id] = note
    else:
        notes.pop(task_id, None)
    save(notes, path)
    return notes


def get_note(task_id: str, notes: dict[str, str] | None = None) -> str:
    """读取单个任务备注，没有则返回空字符串。"""
    source = notes if notes is not None else load()
    return _clean(source.get(_clean(task_id), "")) if isinstance(source, dict) else ""
