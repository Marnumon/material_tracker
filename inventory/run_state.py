"""一键流程的运行状态与断点续跑状态文件。

状态文件放在 data/tasks/<task_id>/run_state.json，只记录流程进度，
不替代 manifest，也不保存识别结果。原始截图、manifest、analysis JSON
仍然是唯一的证据产物。

写入采用临时文件 + os.replace，避免程序被关闭时留下半截 JSON。
"""

from __future__ import annotations

import ctypes
import json
import os
from datetime import datetime
from typing import Any

from inventory import task

STATE_FILENAME = "run_state.json"
STATE_VERSION = 1

STATUS_WAITING_BEFORE = "waiting_before"
STATUS_BEFORE_READY = "before_ready"
STATUS_WAITING_AFTER = "waiting_after"
STATUS_AFTER_READY = "after_ready"
STATUS_ANALYZING = "analyzing"
STATUS_REPORT_READY = "report_ready"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

TERMINAL_STATUSES = {STATUS_DONE, STATUS_FAILED, STATUS_CANCELLED}
RESUMABLE_STATUSES = {
    STATUS_WAITING_BEFORE,
    STATUS_BEFORE_READY,
    STATUS_WAITING_AFTER,
    STATUS_AFTER_READY,
    STATUS_ANALYZING,
    STATUS_REPORT_READY,
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def now_iso() -> str:
    """供外部流程写入心跳时间使用。"""
    return _now()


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
        "running_pid": None,
        "heartbeat_at": None,
        "resume_count": 0,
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


def mark_running(task_id: str) -> dict[str, Any]:
    """标记当前进程正在执行流程。"""
    state = load(task_id) or initial_state(task_id)
    return set_status(
        task_id,
        state.get("status", STATUS_WAITING_BEFORE),
        state.get("message", ""),
        running_pid=os.getpid(),
        heartbeat_at=_now(),
    )


def heartbeat(task_id: str) -> bool:
    """更新心跳时间。"""
    state = load(task_id)
    if state is None:
        return False
    state["heartbeat_at"] = _now()
    return save(task_id, state)


def clear_running(task_id: str) -> None:
    """解除运行标记，不影响当前阶段状态。"""
    state = load(task_id)
    if state is None:
        return
    set_status(
        task_id,
        state.get("status", STATUS_WAITING_BEFORE),
        state.get("message", ""),
        running_pid=None,
        heartbeat_at=None,
    )


def _pid_alive(pid: int) -> bool:
    """判断 PID 是否仍存在；Windows 用 OpenProcess，避免误发信号。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def heartbeat_is_fresh(state: dict[str, Any] | None, max_age_seconds: int = 12) -> bool:
    """心跳是否仍在有效期内。"""
    if not state:
        return False
    value = state.get("heartbeat_at")
    if not isinstance(value, str):
        return False
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return False
    age = (datetime.now() - stamp).total_seconds()
    return 0 <= age <= max_age_seconds


def has_active_lock(state: dict[str, Any] | None, max_age_seconds: int = 12) -> bool:
    """是否存在仍存活且心跳未过期的运行锁。"""
    if not state:
        return False
    if not heartbeat_is_fresh(state, max_age_seconds):
        return False
    pid = state.get("running_pid")
    return isinstance(pid, int) and _pid_alive(pid)
