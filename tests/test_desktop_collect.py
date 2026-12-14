"""采集截图数据层纯逻辑测试：建任务、导入/删除帧、缩略图、模式判定。"""

from __future__ import annotations

from datetime import datetime

import pytest
from PIL import Image

import desktop
from inventory import manifest, run_state, task


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setattr(
        task, "CURRENT_TASK_PATH", str(tmp_path / "tasks" / "current_task.json")
    )
    return tmp_path


def _make_image(path) -> None:
    Image.new("RGB", (12, 8), (200, 100, 50)).save(str(path), "PNG")


def test_create_new_task_initializes_state_and_current(isolated) -> None:
    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    assert task_id == "20261213_153000"
    assert task.read_current_task_id() == task_id
    import os

    assert os.path.isdir(task.task_directory(task_id))
    assert os.path.isdir(task.round_directory(task_id, task.PHASE_BEFORE))
    assert os.path.isdir(task.round_directory(task_id, task.PHASE_AFTER))
    state = run_state.load(task_id)
    assert state is not None
    assert state["status"] == run_state.STATUS_WAITING_BEFORE
    # 新任务还没有报告 -> 采集模式
    assert desktop.detail_mode(task_id) == "collect"


def test_create_new_task_avoids_same_second_collision(isolated) -> None:
    first = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    second = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    assert first == "20261213_153000"
    assert second == "20261213_153000_2"


def test_import_image_files_appends_and_writes_manifest(isolated) -> None:
    import os

    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    src1 = isolated / "a.jpg"
    src2 = isolated / "b.png"
    _make_image(src1)
    _make_image(src2)

    result = desktop.import_image_files(
        task_id, task.PHASE_BEFORE, [str(src1), str(src2)]
    )
    assert result["ok"] is True
    assert len(result["imported"]) == 2
    frames = desktop.phase_frames(task_id, task.PHASE_BEFORE)
    assert len(frames) == 2
    assert os.path.basename(frames[0]) == "frame_001.png"
    assert os.path.basename(frames[1]) == "frame_002.png"
    manifest_path = os.path.join(
        task.round_directory(task_id, task.PHASE_BEFORE), manifest.MANIFEST_NAME
    )
    assert os.path.isfile(manifest_path)

    # 再导入一张，编号从 003 继续、不覆盖。
    src3 = isolated / "c.png"
    _make_image(src3)
    result2 = desktop.import_image_files(
        task_id, task.PHASE_BEFORE, [str(src3)]
    )
    assert result2["ok"] is True
    assert os.path.basename(result2["imported"][0]) == "frame_003.png"
    assert len(desktop.phase_frames(task_id, task.PHASE_BEFORE)) == 3


def test_import_skips_invalid_source(isolated) -> None:
    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    result = desktop.import_image_files(
        task_id, task.PHASE_AFTER, [str(isolated / "missing.png")]
    )
    assert result["ok"] is False
    assert result["imported"] == []
    assert result["errors"]


def test_import_rejects_bad_phase(isolated) -> None:
    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    result = desktop.import_image_files(task_id, "bad", [])
    assert result["ok"] is False
    assert "非法采集阶段" in "".join(result["errors"])


def test_remove_phase_frame_and_manifest(isolated) -> None:
    import os

    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    src = isolated / "a.png"
    _make_image(src)
    desktop.import_image_files(task_id, task.PHASE_BEFORE, [str(src)])
    frames = desktop.phase_frames(task_id, task.PHASE_BEFORE)
    assert len(frames) == 1

    assert desktop.remove_phase_frame(task_id, task.PHASE_BEFORE, frames[0]) is True
    assert desktop.phase_frames(task_id, task.PHASE_BEFORE) == []


def test_remove_rejects_outside_or_non_frame_path(isolated) -> None:
    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    outside = isolated / "frame_001.png"
    _make_image(outside)
    assert desktop.remove_phase_frame(task_id, task.PHASE_BEFORE, str(outside)) is False

    directory = task.round_directory(task_id, task.PHASE_BEFORE)
    evil = __import__("os").path.join(directory, "bad.png")
    _make_image(evil)
    assert desktop.remove_phase_frame(task_id, task.PHASE_BEFORE, evil) is False


def test_next_frame_number() -> None:
    assert desktop._next_frame_number([]) == 0
    assert desktop._next_frame_number(["x/frame_001.png", "x/frame_009.png"]) == 9
    assert desktop._next_frame_number(["frame_abc.png"]) == 0


def test_capture_done_token_roundtrip() -> None:
    token = desktop.capture_done_token(task.PHASE_AFTER)
    assert desktop.is_capture_done(token) == task.PHASE_AFTER
    assert desktop.is_capture_done("普通日志") is None
    assert desktop.is_capture_done(desktop.DONE) is None


def test_detail_mode_switches_when_report_exists(isolated, monkeypatch) -> None:
    task_id = desktop.create_new_task(datetime(2026, 12, 13, 15, 30, 0))
    assert desktop.detail_mode(task_id) == "collect"
    analysis_dir = desktop.paths_for_task(task_id)["analysis_dir"]
    import os

    os.makedirs(analysis_dir, exist_ok=True)
    with open(os.path.join(analysis_dir, "comparison.json"), "w", encoding="utf-8") as handle:
        handle.write("{}")
    assert desktop.detail_mode(task_id) == "board"
    assert desktop.has_report(task_id) is True
