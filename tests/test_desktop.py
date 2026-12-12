"""桌面入口测试：只测纯逻辑，不创建 GUI 窗口。"""

from __future__ import annotations

import os
import queue

import desktop
from inventory import manifest, run_state, task


def test_paths_for_task(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path / "tasks"))
    paths = desktop.paths_for_task("t1")
    assert paths["analysis_dir"] == str(tmp_path / "tasks" / "t1" / "analysis")
    assert paths["report"] == str(tmp_path / "tasks" / "t1" / "analysis" / "report.html")
    assert paths["history"].endswith(os.path.join("data", "history", "report.html"))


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


def test_execute_captures_output_and_done() -> None:
    output: "queue.Queue[object]" = queue.Queue()

    def work(value: int) -> int:
        print(f"处理 {value}")
        return value + 1

    assert desktop.execute("测试", work, (1,), output) == 2
    items = []
    while not output.empty():
        items.append(output.get())
    assert items[0] == "\n>>> 测试\n"
    assert any("处理 1" in str(item) for item in items)
    assert any("完成" in str(item) for item in items)
    assert items[-1] is desktop.DONE


def test_execute_captures_exception() -> None:
    output: "queue.Queue[object]" = queue.Queue()

    def broken() -> None:
        raise ValueError("故意失败")

    assert desktop.execute("失败测试", broken, (), output) is None
    items = []
    while not output.empty():
        items.append(str(output.get()))
    assert any("ValueError: 故意失败" in item for item in items)
    assert items[-1].startswith("<object object at")


def test_open_in_browser_uses_file_uri(tmp_path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(desktop.webbrowser, "open", calls.append)
    html = tmp_path / "report.html"
    html.write_text("<html></html>", encoding="utf-8")

    assert desktop.open_in_browser(str(html)) is True
    assert calls and calls[0].startswith("file:///")
    assert desktop.open_in_browser(str(tmp_path / "missing.html")) is False


def test_main_check_does_not_create_window(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(desktop, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(desktop.os, "chdir", lambda path: None)
    monkeypatch.setattr(task, "read_current_task_id", lambda: None)

    assert desktop.main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "tkinter 可用" in out
    assert "当前没有任务" in out
