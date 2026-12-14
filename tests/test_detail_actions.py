"""详情页分析按钮与自动保存相关纯逻辑测试（不创建 GUI 窗口）。"""

from __future__ import annotations

import os

import desktop
from inventory import corrections, task


def test_analysis_button_spec_before_report(monkeypatch) -> None:
    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    monkeypatch.setattr(desktop, "has_report", lambda _tid: False)
    spec = desktop.analysis_button_spec("t1")
    assert spec["text"] == "开始分析"
    assert spec["enabled"] is True


def test_analysis_button_spec_after_report(monkeypatch) -> None:
    """已出报告时按钮变「重新分析」，仍可点击，无需回到看板/菜单。"""
    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    monkeypatch.setattr(desktop, "has_report", lambda _tid: True)
    spec = desktop.analysis_button_spec("t1")
    assert spec["text"] == "重新分析"
    assert spec["enabled"] is True


def test_analysis_button_spec_missing_frames_and_busy(monkeypatch) -> None:
    monkeypatch.setattr(
        desktop,
        "phase_frames",
        lambda _tid, ph: [] if ph == task.PHASE_AFTER else ["frame.png"],
    )
    monkeypatch.setattr(desktop, "has_report", lambda _tid: False)
    assert desktop.analysis_button_spec("t1")["enabled"] is False

    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    busy = desktop.analysis_button_spec("t1", busy=True)
    assert busy["enabled"] is False


def test_candidate_material_ids_exclude_existing_and_follow_inventory_order() -> None:
    candidates = desktop.candidate_material_ids(
        {"喵喵草", "已有材料", "向阳花"}, {"已有材料"}
    )
    assert candidates == ["向阳花", "喵喵草"]


def test_clear_old_corrections_keeps_raw_evidence(tmp_path, monkeypatch) -> None:
    """重新分析清掉旧修正，但原始识别证据文件不被改动。"""
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    monkeypatch.setattr(
        desktop, "paths_for_task", lambda _tid: {"analysis_dir": analysis_dir}
    )
    assert corrections.save_corrections(
        "t1",
        analysis_dir,
        [{"type": "set_material", "phase": "after", "material_id": "向阳花", "quantity": 7}],
    )
    assert len(corrections.load_corrections(analysis_dir)["payload"]["corrections"]) == 1

    raw_path = os.path.join(analysis_dir, "before_snapshot.json")
    raw_bytes = b'{"schema_version":1,"kind":"raw","payload":{}}'
    with open(raw_path, "wb") as handle:
        handle.write(raw_bytes)

    assert desktop.clear_old_corrections("t1") is True
    assert corrections.load_corrections(analysis_dir)["payload"]["corrections"] == []
    with open(raw_path, "rb") as handle:
        assert handle.read() == raw_bytes
