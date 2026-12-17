"""空背包显式声明与按钮状态测试：只写临时目录，不触碰真实任务数据。"""

from __future__ import annotations

import os

import desktop
from inventory import empty_backpack, task


def test_declare_is_persistent_and_scoped_to_phase(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    assert empty_backpack.is_declared("t1", task.PHASE_BEFORE) is False

    assert empty_backpack.declare("t1", task.PHASE_BEFORE) is True
    # 声明落盘：重新读仍是已声明（模拟 analyze 子进程跨进程读取）。
    assert empty_backpack.is_declared("t1", task.PHASE_BEFORE) is True
    # 只作用于声明的那一轮。
    assert empty_backpack.is_declared("t1", task.PHASE_AFTER) is False

    assert empty_backpack.clear("t1", task.PHASE_BEFORE) is True
    assert empty_backpack.is_declared("t1", task.PHASE_BEFORE) is False
    # 重复清除幂等。
    assert empty_backpack.clear("t1", task.PHASE_BEFORE) is True


def test_corrupt_or_missing_flag_treated_as_undeclared(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    directory = task.round_directory("t1", task.PHASE_BEFORE)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, empty_backpack.FLAG_NAME)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("not json")
    assert empty_backpack.is_declared("t1", task.PHASE_BEFORE) is False


def test_empty_backpack_button_state() -> None:
    # 未声明 -> 可点击的「背包为空」。
    assert desktop.empty_backpack_button_state(False, False) == ("背包为空", False)
    # 已声明 -> 禁用的「背包已空」。
    assert desktop.empty_backpack_button_state(False, True) == ("背包已空", True)


def test_build_task_rows_ready_when_declared_empty(tmp_path, monkeypatch) -> None:
    """声明空背包的一侧视为就绪，两轮就绪 + 报告 + 全确认 -> 完成。"""
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "t_decl").mkdir()
    analysis_dir = os.path.join(tmp_path, "t_decl", "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    with open(os.path.join(analysis_dir, "comparison.json"), "w", encoding="utf-8") as handle:
        handle.write("{}")

    board = {"rows": [{"kind": "changed", "status": "ok", "confirmed": True}]}
    # 只有采集后有截图；采集前未提交截图但声明空背包 -> 两轮就绪。
    rows = desktop.build_task_rows(
        str(tmp_path),
        summaries=[{"task_id": "t_decl"}],
        notes={},
        state_loader=lambda _tid: None,
        has_frames=lambda _tid, ph: ph == task.PHASE_AFTER,
        board_loader=lambda _tid: board,
        empty_checker=lambda _tid, ph: ph == task.PHASE_BEFORE,
    )
    assert rows[0]["status"] == desktop.STATUS_DONE

    # 采集前既无截图也未声明 -> 未完成。
    rows = desktop.build_task_rows(
        str(tmp_path),
        summaries=[{"task_id": "t_decl"}],
        notes={},
        state_loader=lambda _tid: None,
        has_frames=lambda _tid, ph: ph == task.PHASE_AFTER,
        board_loader=lambda _tid: board,
        empty_checker=lambda *_a: False,
    )
    assert rows[0]["status"] == desktop.STATUS_RUNNING
