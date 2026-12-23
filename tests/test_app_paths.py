"""运行时路径层与统一入口测试：源码态 / 冻结态路径与子命令分发。"""

from __future__ import annotations

import os
import shutil
import sys

import pytest

import app_main
import app_paths
import desktop
from inventory import display_names, task, task_meta


def test_source_paths_point_to_repo_root() -> None:
    root = os.path.dirname(os.path.abspath(app_paths.__file__))
    assert not app_paths.is_frozen()
    assert app_paths.app_root() == root
    assert app_paths.data_dir() == os.path.join(root, "data")
    assert app_paths.tasks_dir() == os.path.join(root, "data", "tasks")
    assert app_paths.resources_dir() == os.path.join(root, "resources")
    assert app_paths.templates_dir() == os.path.join(root, "resources", "templates")


def test_source_defaults_use_runtime_paths() -> None:
    assert task.TASKS_DIR == app_paths.tasks_dir()
    assert os.path.dirname(task.CURRENT_TASK_PATH) == task.TASKS_DIR
    assert display_names.default_path() == os.path.join(app_paths.data_dir(), "material_names.json")
    assert task_meta.default_path() == os.path.join(app_paths.data_dir(), "task_notes.json")
    assert os.path.isdir(app_paths.templates_dir())
    assert len([n for n in os.listdir(app_paths.templates_dir()) if n.endswith(".png")]) == 41


def test_frozen_paths_prefer_external_resources(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "MaterialTracker"
    internal = app_dir / "_internal"
    internal.mkdir(parents=True)
    exe = app_dir / "MaterialTracker.exe"
    exe.write_text("", encoding="utf-8")
    external_resources = app_dir / "resources"
    external_resources.mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)

    assert app_paths.is_frozen()
    assert app_paths.app_root() == str(app_dir)
    assert app_paths.data_dir() == os.path.join(str(app_dir), "data")
    assert app_paths.tasks_dir() == os.path.join(str(app_dir), "data", "tasks")
    assert app_paths.resources_dir() == str(external_resources)
    assert app_paths.templates_dir() == os.path.join(str(external_resources), "templates")


def test_frozen_resources_fallback_to_bundle(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "MaterialTracker"
    internal = app_dir / "_internal"
    (internal / "resources").mkdir(parents=True)
    exe = app_dir / "MaterialTracker.exe"
    exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)

    assert app_paths.resources_dir() == os.path.join(str(internal), "resources")


def test_build_command_uses_self_subcommands_when_frozen(monkeypatch) -> None:
    monkeypatch.setattr(app_paths, "is_frozen", lambda: True)
    fake_exe = r"C:\Apps\MaterialTracker\MaterialTracker.exe"
    monkeypatch.setattr(sys, "executable", fake_exe)

    assert desktop.build_command("capture_before", "t1") == [
        fake_exe, "--cli-capture", "--phase", "before", "--task-id", "t1",
    ]
    assert desktop.build_command("capture_after", None) == [
        fake_exe, "--cli-capture", "--phase", "after",
    ]
    assert desktop.build_command("analyze", "t1") == [
        fake_exe, "--cli-analyze", "--task-id", "t1",
    ]
    with pytest.raises(ValueError):
        desktop.build_command("analyze")
    with pytest.raises(ValueError):
        desktop.build_command("unknown")


def test_build_command_keeps_script_mode_when_source(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(app_paths, "is_frozen", lambda: False)
    monkeypatch.setattr(desktop, "PROJECT_ROOT", str(tmp_path))
    cmd = desktop.build_command("analyze", "t1")
    assert cmd[0] == sys.executable
    assert cmd[1] == os.path.join(str(tmp_path), "analyze.py")


def test_dispatch_routes_cli_subcommands(monkeypatch) -> None:
    import analyze as analyze_cli
    import main as capture_cli

    seen: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(capture_cli, "main", lambda argv: seen.append(("capture", list(argv))) or 11)
    monkeypatch.setattr(analyze_cli, "main", lambda argv: seen.append(("analyze", list(argv))) or 12)
    monkeypatch.setattr(desktop, "main", lambda argv: seen.append(("desktop", list(argv))) or 13)

    assert app_main.dispatch(["--cli-capture", "--phase", "before"]) == 11
    assert app_main.dispatch(["--cli-analyze", "--task-id", "t1"]) == 12
    assert app_main.dispatch(["--check"]) == 13
    assert seen == [
        ("capture", ["--phase", "before"]),
        ("analyze", ["--task-id", "t1"]),
        ("desktop", ["--check"]),
    ]


def test_ensure_stdio_replaces_missing_stream(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    app_main.ensure_stdio()
    try:
        assert sys.stdout is not None
        sys.stdout.write("ok")
    finally:
        try:
            sys.stdout.close()
        except Exception:
            pass
