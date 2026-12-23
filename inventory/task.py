"""任务与采集轮次的目录管理。

约定：
- 每个任务有唯一 task_id，默认用时间戳生成（可 --task-id 显式指定）。
- 任务下分 before / after 两个轮次目录，各自独立编号、互不覆盖。
- current_task.json 记录"当前任务"，供 AFTER 采集在不传 --task-id 时续接同一任务。
- 不删除、不移动任何已有文件；目录只在采集时创建。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

import app_paths

TASKS_DIR = app_paths.tasks_dir()
CURRENT_TASK_PATH = os.path.join(TASKS_DIR, "current_task.json")

PHASE_BEFORE = "before"
PHASE_AFTER = "after"
_VALID_PHASES = (PHASE_BEFORE, PHASE_AFTER)
# task_id 作为目录名，只允许安全的路径片段字符。
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def generate_task_id(now: datetime | None = None) -> str:
    """用当前时间生成 task_id，格式 YYYYMMDD_HHMMSS（秒级避免同秒冲突）。"""
    moment = now or datetime.now()
    return moment.strftime("%Y%m%d_%H%M%S")


def is_valid_phase(phase: str) -> bool:
    return phase in _VALID_PHASES


def is_valid_task_id(task_id: str) -> bool:
    return bool(task_id) and bool(_TASK_ID_RE.fullmatch(task_id))


def task_directory(task_id: str) -> str:
    if not is_valid_task_id(task_id):
        raise ValueError(f"非法 task_id：{task_id!r}")
    return os.path.join(TASKS_DIR, task_id)


def round_directory(task_id: str, phase: str) -> str:
    if not is_valid_phase(phase):
        raise ValueError(f"非法 phase：{phase!r}，应为 {_VALID_PHASES}")
    return os.path.join(task_directory(task_id), phase)


def read_current_task_id() -> str | None:
    """读取当前任务 ID；文件缺失或损坏时返回 None。"""
    if not os.path.isfile(CURRENT_TASK_PATH):
        return None
    try:
        with open(CURRENT_TASK_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        task_id = data.get("task_id") if isinstance(data, dict) else None
        return task_id if isinstance(task_id, str) and is_valid_task_id(task_id) else None
    except (OSError, ValueError):
        return None


def write_current_task_id(task_id: str) -> bool:
    """写入当前任务指针。"""
    if not is_valid_task_id(task_id):
        raise ValueError(f"非法 task_id：{task_id!r}")
    try:
        os.makedirs(os.path.dirname(CURRENT_TASK_PATH), exist_ok=True)
        with open(CURRENT_TASK_PATH, "w", encoding="utf-8") as handle:
            json.dump({"task_id": task_id}, handle, ensure_ascii=False, indent=2)
        return True
    except OSError as exc:
        print(f"[task] 写入当前任务失败：{exc}")
        return False


def resolve_task_id(
    phase: str,
    explicit: str | None = None,
    now: datetime | None = None,
) -> str:
    """决定本次采集使用的 task_id。

    - 显式 --task-id：直接使用并写为当前任务。
    - BEFORE 且未指定：生成新时间戳任务（开启新任务）。
    - AFTER 且未指定：续接当前任务；没有当前任务则报错，避免把 AFTER
      写进错误目录。
    """
    if not is_valid_phase(phase):
        raise ValueError(f"非法 phase：{phase!r}")

    if explicit:
        if not is_valid_task_id(explicit):
            raise ValueError(f"非法 --task-id：{explicit!r}")
        write_current_task_id(explicit)
        return explicit

    if phase == PHASE_AFTER:
        current = read_current_task_id()
        if current is None:
            raise ValueError("AFTER 采集未指定 --task-id，且没有当前任务可续接")
        return current

    new_id = generate_task_id(now)
    write_current_task_id(new_id)
    return new_id
