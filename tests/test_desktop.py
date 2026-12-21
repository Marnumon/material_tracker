"""桌面入口测试：只测纯逻辑，不创建 GUI 窗口。"""

from __future__ import annotations

import os

import desktop
from inventory import manifest, run_state, task


def test_paths_for_task(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path / "tasks"))
    paths = desktop.paths_for_task("t1")
    assert paths["analysis_dir"] == str(tmp_path / "tasks" / "t1" / "analysis")
    assert "report" not in paths and "history" not in paths


def test_status_text_reports_state_and_manifest(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path / "tasks"))
    before_dir = task.round_directory("t1", task.PHASE_BEFORE)
    os.makedirs(before_dir, exist_ok=True)
    with open(os.path.join(before_dir, manifest.MANIFEST_NAME), "w", encoding="utf-8") as handle:
        handle.write("{}")

    monkeypatch.setattr(
        run_state,
        "load",
        lambda task_id: {
            "status": "before_ready",
            "message": "BEFORE 已就绪",
            "updated_at": "2026-12-12 23:00:00",
        },
    )
    text = desktop.status_text("t1")
    assert "任务：t1" in text
    assert "状态：before_ready" in text
    assert "BEFORE manifest：有" in text
    assert "AFTER manifest：无" in text


def test_status_text_without_current_task(monkeypatch) -> None:
    monkeypatch.setattr(task, "read_current_task_id", lambda: None)
    assert "当前没有任务" in desktop.status_text()


def test_main_check_does_not_create_window(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(desktop, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(desktop.os, "chdir", lambda path: None)
    monkeypatch.setattr(task, "read_current_task_id", lambda: None)

    assert desktop.main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "tkinter 可用" in out
    assert "当前没有任务" in out
