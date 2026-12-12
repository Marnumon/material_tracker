"""采集 CLI 参数与轮次准备测试：只测解析与目录，不启动热键。"""

from datetime import datetime

import pytest

import main
from inventory import task


def test_parse_args_requires_phase() -> None:
    with pytest.raises(SystemExit):
        main.parse_args([])


def test_parse_args_before_with_optional_task_id() -> None:
    args = main.parse_args(["--phase", "before"])
    assert args.phase == "before" and args.task_id is None

    args = main.parse_args(["--phase", "after", "--task-id", "task-x"])
    assert args.phase == "after" and args.task_id == "task-x"


def test_parse_args_rejects_unknown_phase() -> None:
    with pytest.raises(SystemExit):
        main.parse_args(["--phase", "middle"])


def test_prepare_round_creates_phase_directory(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setattr(task, "CURRENT_TASK_PATH", str(tmp_path / "tasks" / "current.json"))

    task_id, directory = main.prepare_round(
        "before", now=datetime(2026, 12, 12, 16, 30, 0)
    )
    assert task_id == "20261212_163000"
    assert directory.endswith("before")
    import os

    assert os.path.isdir(directory)
