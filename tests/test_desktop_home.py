"""任务面板（主页）纯逻辑测试：两态判定、行聚合、命令生成、确认、删除安全。"""

from __future__ import annotations

import os

import desktop
from inventory import run_state, task


def _mark_analyzed(task_id: str) -> None:
    """在任务目录写入 analysis/comparison.json，模拟分析已完成。"""
    analysis_dir = os.path.join(task.task_directory(task_id), "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    with open(os.path.join(analysis_dir, "comparison.json"), "w", encoding="utf-8") as handle:
        handle.write("{}")


def test_infer_task_status_requires_materials_all_confirmed() -> None:
    # 三项证据齐全 + 材料全部已确认 -> 完成。
    assert desktop.infer_task_status(
        None, True, True, True, materials_all_confirmed=True
    ) == desktop.STATUS_DONE
    # 三项证据齐全但仍有材料待确认 -> 进行中。
    assert desktop.infer_task_status(
        None, True, True, True, materials_all_confirmed=False
    ) == desktop.STATUS_RUNNING
    # 历史 confirmed_at / done 状态不再参与判定，历史任务按材料状态重判。
    old_state = {"status": "done", "confirmed_at": "2026-12-13T14:00:00"}
    assert desktop.infer_task_status(
        old_state, True, True, True, materials_all_confirmed=False
    ) == desktop.STATUS_RUNNING
    assert desktop.infer_task_status(
        old_state, True, True, True, materials_all_confirmed=True
    ) == desktop.STATUS_DONE
    # 必须两轮都就绪（有截图或声明空背包）+ 有报告 + 材料全确认才完成。
    # 单侧就绪不再自动放行：另一侧需显式声明空背包才算就绪。
    assert desktop.infer_task_status(
        None, False, True, True, materials_all_confirmed=True
    ) == desktop.STATUS_RUNNING
    assert desktop.infer_task_status(
        None, True, False, True, materials_all_confirmed=True
    ) == desktop.STATUS_RUNNING
    # 没报告、或两轮都没就绪，都不能判完成。
    assert desktop.infer_task_status(
        None, True, True, False, materials_all_confirmed=True
    ) == desktop.STATUS_RUNNING
    assert desktop.infer_task_status(
        None, False, False, True, materials_all_confirmed=True
    ) == desktop.STATUS_RUNNING
    assert desktop.infer_task_status(None, False, False, False) == desktop.STATUS_RUNNING


def test_board_all_confirmed_requires_every_row() -> None:
    ok = {"kind": "changed", "status": "ok", "confirmed": True}
    assert desktop.board_all_confirmed({"rows": [ok, {**ok, "status": "needs_review"}]}) is True
    assert desktop.board_all_confirmed(
        {"rows": [ok, {"kind": "unmatched", "status": "needs_review", "confirmed": False}]}
    ) is False
    assert desktop.board_all_confirmed({"rows": []}) is False
    assert desktop.board_all_confirmed(None) is False


def test_material_status_label_depends_only_on_explicit_confirm() -> None:
    """状态只看显式确认：改数量、识别状态、缺口都不能自动确认。"""
    base = {"kind": "changed", "status": "ok", "source": "machine"}
    assert desktop.material_status_label({**base, "confirmed": True}) == "已确认"
    assert desktop.material_status_label({**base, "confirmed": False}) == "待确认"
    # 即便识别正常、用户改过数量，未确认仍是待确认。
    assert desktop.material_status_label(
        {**base, "source": "user", "delta": -5, "confirmed": False}
    ) == "待确认"
    # 即便 needs_review / unmatched，显式确认后也是已确认。
    assert desktop.material_status_label(
        {"kind": "unmatched", "status": "needs_review", "confirmed": True}
    ) == "已确认"


def test_build_task_rows_completes_when_all_materials_confirmed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "t_auto").mkdir()
    _mark_analyzed("t_auto")
    board = {"rows": [{"kind": "changed", "status": "ok", "confirmed": True}]}
    kwargs = dict(
        summaries=[{"task_id": "t_auto"}],
        notes={},
        state_loader=lambda _tid: {"status": "analyzing"},  # 没有手动确认标记
        has_frames=lambda _tid, _phase: True,
    )
    rows = desktop.build_task_rows(
        str(tmp_path), board_loader=lambda _tid: board, **kwargs
    )
    assert rows[0]["status"] == desktop.STATUS_DONE

    # 任意一条未确认（哪怕识别正常）都回到进行中。
    board["rows"].append({"kind": "changed", "status": "ok", "confirmed": False})
    rows = desktop.build_task_rows(
        str(tmp_path), board_loader=lambda _tid: board, **kwargs
    )
    assert rows[0]["status"] == desktop.STATUS_RUNNING

    # 空看板不应该凭空判完成。
    rows = desktop.build_task_rows(
        str(tmp_path), board_loader=lambda _tid: {"rows": []}, **kwargs
    )
    assert rows[0]["status"] == desktop.STATUS_RUNNING


def test_status_labels_are_two_chinese_states() -> None:
    assert desktop.STATUS_LABELS == {"done": "完成", "running": "进行中"}


def test_format_net_delta() -> None:
    assert desktop.format_net_delta(1000000) == "+1,000,000"
    assert desktop.format_net_delta(-220299) == "-220,299"
    assert desktop.format_net_delta(0) == "0"
    assert desktop.format_net_delta(None) == "—"
    assert desktop.format_net_delta(True) == "—"


def test_home_change_text_hides_non_final_delta() -> None:
    done = {"status": desktop.STATUS_DONE, "net_delta": 1000}
    running = {"status": desktop.STATUS_RUNNING, "net_delta": 1000}
    assert desktop.home_change_text(done) == "\u200b+1,000"
    assert desktop.home_change_text(running) == "\u200b—"


def test_task_start_time() -> None:
    assert desktop.task_start_time("20261213_133312") == "12-13 13:33"
    assert desktop.task_start_time("t1", {"created_at": "2026-01-02T03:04:05"}) == "01-02 03:04"


def test_scan_task_ids_includes_unanalyzed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "20261213_111111").mkdir()
    (tmp_path / "20261213_222222").mkdir()
    (tmp_path / "bad.name").mkdir()  # 含点号，非法 id 被忽略
    assert desktop.scan_task_ids(str(tmp_path)) == ["20261213_222222", "20261213_111111"]


def test_build_task_rows_merges_status_labels_notes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "t_done").mkdir()
    (tmp_path / "t_todo").mkdir()
    _mark_analyzed("t_done")
    summaries = [
        {"task_id": "t_done", "net_delta": 5000},
    ]

    def frames(task_id: str, phase: str) -> bool:
        return task_id == "t_done"

    rows = desktop.build_task_rows(
        str(tmp_path),
        summaries=summaries,
        notes={"t_todo": "待核对"},
        state_loader=lambda _tid: None,
        has_frames=frames,
        board_loader=lambda tid: (
            {"rows": [{"kind": "changed", "status": "ok", "confirmed": True}]}
            if tid == "t_done" else None
        ),
    )
    by_id = {row["task_id"]: row for row in rows}
    assert by_id["t_done"]["status"] == desktop.STATUS_DONE
    assert by_id["t_done"]["name"] == "t_done"  # 任务名直接用原始 task_id
    assert by_id["t_done"]["net_delta"] == 5000
    assert by_id["t_done"]["can_view"] is True
    # 未确认任务：即使有报告也是进行中。
    assert by_id["t_todo"]["status"] == desktop.STATUS_RUNNING
    assert by_id["t_todo"]["description"] == "待核对"


def test_build_task_rows_name_is_raw_task_id(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "20261213_133312").mkdir()
    rows = desktop.build_task_rows(
        str(tmp_path),
        summaries=[{"task_id": "20261213_133312", "net_delta": 52869}],
        notes={},
        state_loader=lambda tid: None,
        has_frames=lambda tid, phase: False,
    )
    assert rows[0]["name"] == "20261213_133312"


def test_build_command_variants() -> None:
    assert "--restart" in desktop.build_command("new")
    assert "--phase" in desktop.build_command("capture_before", "t1")
    assert "before" in desktop.build_command("capture_before", "t1")
    assert "after" in desktop.build_command("capture_after", None)
    assert desktop.build_command("analyze", "t1")[1].endswith("analyze.py")


def test_build_command_rejects_unknown_kind() -> None:
    try:
        desktop.build_command("unknown")
    except ValueError:
        return
    raise AssertionError("未知动作应报错")


def test_mark_confirmed_and_clear(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    run_state.set_status("t1", run_state.STATUS_REPORT_READY, "报告已生成")
    assert not run_state.is_confirmed(run_state.load("t1"))

    run_state.mark_confirmed("t1")
    state = run_state.load("t1")
    assert state is not None
    assert run_state.is_confirmed(state)
    assert state["status"] == run_state.STATUS_DONE

    run_state.clear_confirmation("t1")
    state = run_state.load("t1")
    assert state is not None
    assert not run_state.is_confirmed(state)
    assert state["status"] == run_state.STATUS_ANALYZING


def test_clear_confirmation_without_state_is_noop(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    assert run_state.clear_confirmation("missing") is None


def test_remove_task_dir_rejects_illegal_id(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    outside = tmp_path / "outside"
    outside.mkdir()
    assert desktop.DesktopApp._remove_task_dir("../outside") is False
    assert outside.exists()  # 未被删除


def test_remove_task_dir_deletes_real_dir(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    d = tmp_path / "t1"
    d.mkdir()
    (d / "frame_001.png").write_bytes(b"x")
    assert desktop.DesktopApp._remove_task_dir("t1") is True
    assert not d.exists()
