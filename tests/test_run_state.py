"""任务状态文件测试：只写临时目录，不触碰真实任务。"""

from __future__ import annotations

import json
import os

import pytest

from inventory import run_state, task


@pytest.fixture
def isolated_tasks(tmp_path, monkeypatch):
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setattr(task, "TASKS_DIR", str(tasks_dir))
    monkeypatch.setattr(task, "CURRENT_TASK_PATH", str(tasks_dir / "current_task.json"))
    return tasks_dir


def test_initial_set_and_load_state(isolated_tasks) -> None:
    state = run_state.initial_state("t1", run_state.STATUS_ANALYZING, "分析中")
    assert run_state.save("t1", state)

    loaded = run_state.load("t1")
    assert loaded is not None
    assert loaded["task_id"] == "t1"
    assert loaded["status"] == run_state.STATUS_ANALYZING
    assert loaded["message"] == "分析中"

    run_state.set_status("t1", run_state.STATUS_DONE, "完成", marker="ok")
    updated = run_state.load("t1")
    assert updated is not None
    assert updated["status"] == run_state.STATUS_DONE
    assert updated["marker"] == "ok"
    assert "resume_count" not in updated
    assert "heartbeat_at" not in updated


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
