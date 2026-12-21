"""任务状态文件。

状态文件放在 data/tasks/<task_id>/run_state.json，只记录流程进度，
不替代 manifest，也不保存识别结果。原始截图、manifest、analysis JSON
仍然是唯一的证据产物。

写入采用临时文件 + os.replace，避免程序被关闭时留下半截 JSON。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from inventory import task

STATE_FILENAME = "run_state.json"
STATE_VERSION = 1

STATUS_WAITING_BEFORE = "waiting_before"
STATUS_ANALYZING = "analyzing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def state_path(task_id: str) -> str:
    """返回任务状态文件路径。"""
    return os.path.join(task.task_directory(task_id), STATE_FILENAME)


def load(task_id: str) -> dict[str, Any] | None:
    """读取状态；文件缺失、损坏或版本不符时返回 None。"""
    path = state_path(task_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("version") != STATE_VERSION or data.get("task_id") != task_id:
        return None
    return data


def save(task_id: str, state: dict[str, Any]) -> bool:
    """原子写入状态文件。"""
    path = state_path(task_id)
    directory = os.path.dirname(path)
    payload = dict(state)
    payload["version"] = STATE_VERSION
    payload["task_id"] = task_id
    payload["updated_at"] = _now()
    tmp_path = path + ".tmp"
    try:
        os.makedirs(directory, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
        return True
    except (OSError, TypeError, ValueError) as exc:
        print(f"[run_state] 写入失败：{path}（{exc}）")
        return False


def initial_state(
    task_id: str,
    status: str = STATUS_WAITING_BEFORE,
    message: str = "",
) -> dict[str, Any]:
    """构造初始状态。"""
    stamp = _now()
    return {
        "version": STATE_VERSION,
        "task_id": task_id,
        "status": status,
        "message": message,
        "created_at": stamp,
        "updated_at": stamp,
    }


def set_status(
    task_id: str,
    status: str,
    message: str = "",
    **fields: Any,
) -> dict[str, Any]:
    """更新状态并落盘，返回最新状态。"""
    state = load(task_id) or initial_state(task_id, status, message)
    state.update(fields)
    state["status"] = status
    state["message"] = message
    save(task_id, state)
    return state


def clear_confirmation(task_id: str, message: str = "重新分析，等待用户核对确认") -> dict[str, Any] | None:
    """清除确认标记（重新分析时调用），使任务回到「进行中」。

    没有状态文件时返回 None，不凭空创建。
    """
    state = load(task_id)
    if state is None:
        return None
    return set_status(
        task_id,
        STATUS_ANALYZING,
        message,
    )
