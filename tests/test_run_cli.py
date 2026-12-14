"""一键入口的断点续跑测试：全部注入假采集/假分析，不启动热键。"""

from __future__ import annotations

import os

import pytest

import run
from inventory import manifest, run_state, task
from modules import storage


@pytest.fixture
def isolated_tasks(tmp_path, monkeypatch):
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setattr(task, "TASKS_DIR", str(tasks_dir))
    monkeypatch.setattr(task, "CURRENT_TASK_PATH", str(tasks_dir / "current_task.json"))
    return tasks_dir


def _write_manifest_stub(task_id: str, phase: str) -> str:
    directory = task.round_directory(task_id, phase)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, manifest.MANIFEST_NAME)
    storage.save_raw(
        {
            "schema_version": "test",
            "kind": "capture_round",
            "payload": {"task_id": task_id, "phase": phase, "status": "ok"},
        },
        path,
    )
    return path


def _write_analysis_stub(task_id: str, analysis_dir: str) -> str:
    os.makedirs(analysis_dir, exist_ok=True)
    path = os.path.join(analysis_dir, "comparison.json")
    storage.save_raw(
        {
            "schema_version": "test",
            "kind": "comparison_result",
            "payload": {"task_id": task_id, "completeness": "complete", "net": []},
        },
        path,
    )
    return path


def test_full_run_collects_analyze_and_reports(isolated_tasks, monkeypatch) -> None:
    capture_calls: list[str] = []
    analyze_calls: list[list[str]] = []

    def fake_capture(argv: list[str]) -> int:
        phase = argv[argv.index("--phase") + 1]
        capture_calls.append(phase)
        task_id = argv[argv.index("--task-id") + 1]
        _write_manifest_stub(task_id, phase)
        return 0

    def fake_analyze(argv: list[str]) -> int:
        analyze_calls.append(argv)
        task_id = argv[argv.index("--task-id") + 1]
        _write_analysis_stub(task_id, os.path.join(task.task_directory(task_id), "analysis"))
        return 0

    monkeypatch.setattr(run, "capture_main", fake_capture)
    monkeypatch.setattr(run, "analyze_main", fake_analyze)

    analysis_dir = os.path.join(task.task_directory("t1"), "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    corrections = os.path.join(analysis_dir, "corrections.json")
    with open(corrections, "w", encoding="utf-8") as handle:
        handle.write('{"corrections": []}')

    assert run.run_once(["--task-id", "t1"]) == 0
    assert capture_calls == ["before", "after"]
    assert analyze_calls == [["--task-id", "t1"]]

    state = run_state.load("t1")
    assert state is not None
    assert state["status"] == run_state.STATUS_DONE
    assert state["running_pid"] is None
    assert os.path.isfile(os.path.join(analysis_dir, "comparison.json"))
    with open(corrections, "r", encoding="utf-8") as handle:
        assert handle.read() == '{"corrections": []}'


def test_resume_from_waiting_after_skips_before(isolated_tasks, monkeypatch) -> None:
    _write_manifest_stub("t1", "before")
    run_state.save(
        "t1",
        run_state.initial_state("t1", run_state.STATUS_WAITING_AFTER, "等待 AFTER"),
    )

    capture_calls: list[str] = []

    def fake_capture(argv: list[str]) -> int:
        phase = argv[argv.index("--phase") + 1]
        capture_calls.append(phase)
        task_id = argv[argv.index("--task-id") + 1]
        _write_manifest_stub(task_id, phase)
        return 0

    def fake_analyze(argv: list[str]) -> int:
        _write_analysis_stub("t1", os.path.join(task.task_directory("t1"), "analysis"))
        return 0

    monkeypatch.setattr(run, "capture_main", fake_capture)
    monkeypatch.setattr(run, "analyze_main", fake_analyze)

    assert run.run_once(["--task-id", "t1"]) == 0
    assert capture_calls == ["after"]

    state = run_state.load("t1")
    assert state is not None
    assert state["status"] == run_state.STATUS_DONE
    assert state["resume_count"] == 1


def test_active_lock_prevents_duplicate_run(isolated_tasks, monkeypatch) -> None:
    run_state.set_status(
        "t1",
        run_state.STATUS_WAITING_BEFORE,
        "采集中",
        running_pid=os.getpid(),
        heartbeat_at=run_state._now(),
    )
    capture_calls: list[str] = []

    def fake_capture(argv: list[str]) -> int:
        capture_calls.append(argv[argv.index("--phase") + 1])
        return 0

    monkeypatch.setattr(run, "capture_main", fake_capture)
    assert run.run_once(["--task-id", "t1"]) == 3
    assert capture_calls == []


def test_confirmed_frames_repair_missing_manifest_without_recapture(
    isolated_tasks, monkeypatch
) -> None:
    run_state.save(
        "t1",
        run_state.initial_state("t1", run_state.STATUS_AFTER_READY, "等待分析"),
    )
    repair_calls: list[str] = []
    capture_calls: list[str] = []

    def fake_scan_frames(directory: str) -> list[str]:
        return ["frame_001.png"]

    def fake_write_manifest(task_id: str, phase: str, directory: str) -> str:
        repair_calls.append(phase)
        return _write_manifest_stub(task_id, phase)

    def fake_capture(argv: list[str]) -> int:
        capture_calls.append(argv[argv.index("--phase") + 1])
        return 0

    def fake_analyze(argv: list[str]) -> int:
        _write_analysis_stub("t1", os.path.join(task.task_directory("t1"), "analysis"))
        return 0

    monkeypatch.setattr(run.manifest, "scan_frames", fake_scan_frames)
    monkeypatch.setattr(run.manifest, "write_manifest", fake_write_manifest)
    monkeypatch.setattr(run, "capture_main", fake_capture)
    monkeypatch.setattr(run, "analyze_main", fake_analyze)

    assert run.run_once(["--task-id", "t1"]) == 0
    assert repair_calls == ["before", "after"]
    assert capture_calls == []


def test_status_does_not_start_capture(isolated_tasks, monkeypatch) -> None:
    _write_manifest_stub("t1", "before")
    run_state.set_status("t1", run_state.STATUS_WAITING_AFTER, "等待 AFTER")

    def fail_capture(argv: list[str]) -> int:
        raise AssertionError("状态查询不应启动采集")

    monkeypatch.setattr(run, "capture_main", fail_capture)
    assert run.run_once(["--status", "--task-id", "t1"]) == 0
