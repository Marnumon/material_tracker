"""一键流程状态文件测试：只写临时目录，不触碰真实任务。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import pytest

from inventory import run_state, task


@pytest.fixture
def isolated_tasks(tmp_path, monkeypatch):
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setattr(task, "TASKS_DIR", str(tasks_dir))
    monkeypatch.setattr(task, "CURRENT_TASK_PATH", str(tasks_dir / "current_task.json"))
    return tasks_dir


def test_initial_set_and_load_state(isolated_tasks) -> None:
    state = run_state.initial_state("t1", run_state.STATUS_WAITING_AFTER, "等待 AFTER")
    assert run_state.save("t1", state)

    loaded = run_state.load("t1")
    assert loaded is not None
    assert loaded["task_id"] == "t1"
    assert loaded["status"] == run_state.STATUS_WAITING_AFTER
    assert loaded["message"] == "等待 AFTER"

    run_state.set_status("t1", run_state.STATUS_AFTER_READY, "AFTER 完成", marker="ok")
    updated = run_state.load("t1")
    assert updated is not None
    assert updated["status"] == run_state.STATUS_AFTER_READY
    assert updated["marker"] == "ok"
    assert updated["resume_count"] == state["resume_count"]


def test_state_save_is_atomic(isolated_tasks) -> None:
    run_state.set_status("t1", run_state.STATUS_WAITING_BEFORE, "新建")
    path = run_state.state_path("t1")
    assert os.path.isfile(path)
    assert not os.path.isfile(path + ".tmp")

    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    assert data["version"] == run_state.STATE_VERSION


def test_corrupt_state_is_ignored(isolated_tasks) -> None:
    path = run_state.state_path("t1")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{broken")
    assert run_state.load("t1") is None


def test_active_lock_requires_live_pid_and_fresh_heartbeat(isolated_tasks) -> None:
    run_state.set_status(
        "t1",
        run_state.STATUS_WAITING_BEFORE,
        "采集中",
        running_pid=os.getpid(),
        heartbeat_at=run_state._now(),
    )
    assert run_state.has_active_lock(run_state.load("t1")) is True

    stale = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    run_state.set_status(
        "t1",
        run_state.STATUS_WAITING_BEFORE,
        "旧进程",
        running_pid=os.getpid(),
        heartbeat_at=stale,
    )
    assert run_state.has_active_lock(run_state.load("t1")) is False

    run_state.set_status(
        "t1",
        run_state.STATUS_WAITING_BEFORE,
        "无效 PID",
        running_pid=2147483647,
        heartbeat_at=run_state._now(),
    )
    assert run_state.has_active_lock(run_state.load("t1")) is False
