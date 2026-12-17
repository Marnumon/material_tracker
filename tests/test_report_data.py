"""report_data 与用户修正数据层测试：只写临时 analysis 目录。"""

from __future__ import annotations

import json
import os

import analyze
from inventory import corrections
from inventory.pipeline import RoundAnalysis
from models.schema import InventorySnapshot, MaterialTotal, SCHEMA_VERSION
from modules import storage
from report_data import build_report_data, save_report_data


def _snapshot_payload(phase: str, wood: int, ghost: bool = False) -> dict:
    materials = {
        "wood": {"material_id": "wood", "quantity": wood, "stack_count": 1}
    }
    if ghost:
        materials["ghost"] = {"material_id": "ghost", "quantity": 5, "stack_count": 1}
    return {
        "task_id": "t1",
        "phase": phase,
        "materials": materials,
        "completeness": "complete",
        "observation_ids": [],
        "ignored_stack_count": 0,
        "failure_reason": "",
        "resolution_notes": [],
        "ignored_count": 0,
    }


def _comparison_payload(before: int, after: int) -> dict:
    delta = after - before
    diff = {
        "material_id": "wood",
        "before": before,
        "after": after,
        "delta": delta,
        "status": "ok",
        "reason": "",
    }
    return {
        "task_id": "t1",
        "increased": [diff] if delta > 0 else [],
        "decreased": [diff] if delta < 0 else [],
        "net": [diff] if delta else [],
        "unmatched": [],
        "completeness": "complete",
        "failure_reason": "",
    }


def _write_analysis(analysis_dir: str) -> None:
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": _snapshot_payload("before", 100),
        },
        os.path.join(analysis_dir, "before_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": _snapshot_payload("after", 130, ghost=True),
        },
        os.path.join(analysis_dir, "after_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "comparison_result",
            "payload": _comparison_payload(100, 130),
        },
        os.path.join(analysis_dir, "comparison.json"),
    )


def test_corrections_load_keeps_invalid_items(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    path = corrections.save_corrections(
        "t1",
        analysis_dir,
        [
            {
                "type": "set_material",
                "phase": "before",
                "material_id": "wood",
                "quantity": 90,
                "stack_count": 1,
                "reason": "人工核对",
            },
            {"type": "unknown", "phase": "before", "material_id": "wood"},
        ],
    )
    assert path and os.path.isfile(path)

    data = corrections.load_corrections(analysis_dir)
    payload = data["payload"]
    assert len(payload["corrections"]) == 1
    assert payload["corrections"][0]["quantity"] == 90
    assert "未知 type" in payload["invalid_corrections"][0]["reason"]


def test_report_data_without_corrections_keeps_raw_comparison(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    _write_analysis(analysis_dir)

    data = build_report_data("t1", analysis_dir, generated_at="2026-12-12 22:00:00")
    assert data is not None
    payload = data["payload"]
    assert payload["final"]["comparison"] == payload["raw"]["comparison"]
    assert payload["corrections"]["applied"] == []
    assert os.path.isfile(save_report_data("t1", analysis_dir) or "")


def test_report_data_applies_user_corrections_without_touching_raw(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    _write_analysis(analysis_dir)

    before_path = os.path.join(analysis_dir, "before_snapshot.json")
    with open(before_path, "r", encoding="utf-8") as handle:
        raw_before_text = handle.read()

    corrections.save_corrections(
        "t1",
        analysis_dir,
        [
            {
                "type": "set_material",
                "phase": "before",
                "material_id": "wood",
                "quantity": 110,
                "stack_count": 1,
                "reason": "用户修正",
            },
            {
                "type": "remove_material",
                "phase": "after",
                "material_id": "not_exist",
                "reason": "不存在项",
            },
        ],
    )

    data = build_report_data("t1", analysis_dir, generated_at="2026-12-12 22:00:00")
    assert data is not None
    payload = data["payload"]

    assert payload["raw"]["before"]["materials"]["wood"]["quantity"] == 100
    assert payload["final"]["before"]["materials"]["wood"]["quantity"] == 110
    assert payload["final"]["before"]["materials"]["wood"]["source"] == "user"
    assert payload["final"]["comparison"]["source"] == "recomputed_from_user_corrections"
    assert payload["final"]["comparison"]["increased"][0]["delta"] == 20
    assert len(payload["corrections"]["applied"]) == 1
    assert payload["corrections"]["skipped"][0]["reason"].startswith("材料中不存在")

    with open(before_path, "r", encoding="utf-8") as handle:
        assert handle.read() == raw_before_text


def test_zero_fill_missing_side_turns_unmatched_into_change(tmp_path) -> None:
    """确认补 0：把 AFTER 独有的 ghost 在 BEFORE 补 0 后重算为真实增加。"""
    from report_data import save_board_edits

    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    _write_analysis(analysis_dir)  # wood 双边、ghost 仅 AFTER（unmatched）

    before_snapshot = storage.load_json(os.path.join(analysis_dir, "before_snapshot.json"))
    after_snapshot = storage.load_json(os.path.join(analysis_dir, "after_snapshot.json"))
    desired_before = {
        key: {"quantity": value["quantity"], "stack_count": value["stack_count"]}
        for key, value in before_snapshot["payload"]["materials"].items()
    }
    desired_after = {
        key: {"quantity": value["quantity"], "stack_count": value["stack_count"]}
        for key, value in after_snapshot["payload"]["materials"].items()
    }
    # 用户确认 ghost 在采集前本就是 0。
    desired_before["ghost"] = {"quantity": 0, "stack_count": 0}

    result = save_board_edits("t1", analysis_dir, desired_before, desired_after, "确认补 0")
    assert result["ok"] is True

    data = build_report_data("t1", analysis_dir)
    final = data["payload"]["final"]["comparison"]
    assert final["unmatched"] == []
    assert any(d["material_id"] == "ghost" and d["delta"] == 5 for d in final["increased"])
    # 原始快照未被改写。
    assert "ghost" not in before_snapshot["payload"]["materials"]


def test_analyze_generates_report_data(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(analyze.manifest, "scan_frames", lambda directory: ["a.png", "b.png"])

    def fake_round(paths, task_id, phase):
        quantity = 100 if phase == "before" else 130
        snapshot = InventorySnapshot(
            task_id=task_id,
            phase=phase,
            materials={
                "wood": MaterialTotal(material_id="wood", quantity=quantity, stack_count=1)
            },
            completeness="complete",
        )
        return RoundAnalysis(
            snapshot=snapshot,
            frame_count=2,
            frame_counts=[1, 1],
            raw_observation_count=2,
            stack_count=1,
            overlap_count=0,
            offsets=[0, 0],
        )

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    output = tmp_path / "analysis"
    assert analyze.main(["--task-id", "t1", "--output-dir", str(output)]) == 0

    path = output / "report_data.json"
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["kind"] == "report_data"
    assert data["payload"]["task_id"] == "t1"
    assert data["payload"]["final"]["comparison"]["increased"][0]["delta"] == 30
