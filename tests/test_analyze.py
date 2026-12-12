"""差值分析入口测试：全部使用合成快照/注入的帧，不依赖真实截图答案。"""

from __future__ import annotations

import os

import analyze
from inventory.association import CellObservation, FrameCells
from inventory.pipeline import RoundAnalysis, analyze_round
from models.schema import (
    SCHEMA_VERSION,
    STATUS_OK,
    IdentityResult,
    InventorySnapshot,
    MaterialTotal,
    QuantityResult,
)
from modules import storage


def _round(
    task_id: str,
    phase: str,
    data: dict[str, tuple[int, int]],
    completeness: str = "complete",
    frame_count: int = 2,
) -> RoundAnalysis:
    snapshot = InventorySnapshot(
        task_id=task_id,
        phase=phase,
        materials={
            name: MaterialTotal(material_id=name, quantity=qty, stack_count=count)
            for name, (qty, count) in data.items()
        },
        completeness=completeness,
    )
    return RoundAnalysis(
        snapshot=snapshot,
        frame_count=frame_count,
        frame_counts=[1] * frame_count,
        raw_observation_count=frame_count * 10,
        stack_count=len(data),
        overlap_count=max(0, frame_count - 1),
        offsets=[0] + [2] * (frame_count - 1),
    )


def test_parse_args_defaults() -> None:
    args = analyze.parse_args([])
    assert args.task_id is None and args.before_dir is None and args.output_dir is None

    args = analyze.parse_args(["--task-id", "task-1", "--output-dir", "out"])
    assert args.task_id == "task-1" and args.output_dir == "out"


def test_resolve_paths_uses_current_task(monkeypatch) -> None:
    monkeypatch.setattr(analyze.task, "read_current_task_id", lambda: "current9")
    task_id, before, after, output = analyze.resolve_paths(analyze.parse_args([]))
    assert task_id == "current9"
    assert before.endswith(os.path.join("current9", "before"))
    assert after.endswith(os.path.join("current9", "after"))
    assert output.endswith(os.path.join("current9", "analysis"))


def test_main_without_task_returns_argument_error(monkeypatch) -> None:
    monkeypatch.setattr(analyze.task, "read_current_task_id", lambda: None)
    assert analyze.main([]) == 2


def test_main_writes_snapshots_and_comparison(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(analyze.manifest, "scan_frames", lambda directory: ["a.png", "b.png"])

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {"蜂窝": (100, 1), "睡铃": (50, 1)})
        return _round(task_id, phase, {"蜂窝": (130, 1), "睡铃": (20, 1), "新增": (9, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    output = tmp_path / "analysis"
    code = analyze.main(
        [
            "--task-id", "t1",
            "--before-dir", str(tmp_path / "b"),
            "--after-dir", str(tmp_path / "a"),
            "--output-dir", str(output),
        ]
    )
    assert code == 0

    before = storage.load_snapshot(str(output / "before_snapshot.json"))
    after = storage.load_snapshot(str(output / "after_snapshot.json"))
    result = storage.load_result(str(output / "comparison.json"))
    assert storage.check_schema(before) and storage.check_schema(after)
    assert result["schema_version"] == SCHEMA_VERSION
    assert result["kind"] == "comparison_result"
    assert [(d["material_id"], d["delta"]) for d in result["payload"]["increased"]] == [
        ("蜂窝", 30), ("新增", 9)
    ]
    assert [(d["material_id"], d["delta"]) for d in result["payload"]["decreased"]] == [
        ("睡铃", -30)
    ]


def test_main_generates_report_after_saving(tmp_path, monkeypatch) -> None:
    """分析跑完自动生成可读报告，报告由落盘 JSON 产出的内容组成。"""
    monkeypatch.setattr(analyze.manifest, "scan_frames", lambda directory: ["a.png", "b.png"])

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {"蜂窝": (100, 1), "睡铃": (50, 1)})
        return _round(task_id, phase, {"蜂窝": (130, 1), "睡铃": (50, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    output = tmp_path / "analysis"
    code = analyze.main(
        [
            "--task-id", "t1",
            "--before-dir", str(tmp_path / "b"),
            "--after-dir", str(tmp_path / "a"),
            "--output-dir", str(output),
        ]
    )
    assert code == 0

    report = output / "report.html"
    assert report.exists()
    text = report.read_text(encoding="utf-8")
    assert "材料库存差值报告" in text
    assert "t1" in text
    assert "蜂窝" in text


def test_report_failure_does_not_change_analysis_result(tmp_path, monkeypatch, capsys) -> None:
    """报告是附加产物：生成失败时给出提示，但不改变 analyze 的返回码。"""
    monkeypatch.setattr(analyze.manifest, "scan_frames", lambda directory: ["a.png"])

    def fake_round(paths, task_id, phase):
        return _round(task_id, phase, {"蜂窝": (100, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    monkeypatch.setattr(analyze, "generate_report", lambda task_id, output_dir: None)
    output = tmp_path / "analysis"
    code = analyze.main(["--task-id", "t1", "--output-dir", str(output)])
    assert code == 0
    assert "报告" in capsys.readouterr().out


def test_main_keeps_incomplete_result_without_fabricating_zero(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(analyze.manifest, "scan_frames", lambda directory: ["a.png"])

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {"蜂窝": (100, 1)}, completeness="incomplete")
        return _round(task_id, phase, {"蜂窝": (130, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    output = tmp_path / "analysis"
    code = analyze.main(["--task-id", "t1", "--output-dir", str(output)])
    assert code == 1

    result = storage.load_result(str(output / "comparison.json"))
    assert result["payload"]["completeness"] == "incomplete"
    assert result["payload"]["net"] == []
    assert "缺口不能当作 0" in result["payload"]["failure_reason"]


def test_empty_round_is_never_complete() -> None:
    empty = _round("t1", "before", {}, frame_count=0)
    analyze._guard_empty_round(empty, "before")
    assert empty.snapshot.completeness == "incomplete"
    assert "无 frame_*.png" in empty.snapshot.failure_reason


def test_bad_manifest_blocks_comparison(monkeypatch) -> None:
    result = _round("t1", "before", {"蜂窝": (100, 1)})
    monkeypatch.setattr(
        analyze.manifest,
        "read_manifest",
        lambda directory: {"payload": {"status": "needs_review"}},
    )
    analyze._guard_manifest("round-dir", result, "before")
    assert result.snapshot.completeness == "incomplete"
    assert "无法读取的截图" in result.snapshot.failure_reason


def test_shared_pipeline_dedups_overlap(monkeypatch) -> None:
    """跨帧重叠只计一次，且偏移由观察对齐得出。"""

    def fake_frame(path, identity, quantity):
        row = 0 if path.endswith("a.png") else 2
        cells = [
            CellObservation(
                observation_id=f"{path}-r{row}c{col}",
                screenshot_path=path,
                row=row,
                col=col,
                identity=IdentityResult(material_id="蜂窝", confidence=0.9, status=STATUS_OK),
                quantity=QuantityResult(quantity=100, confidence=0.9, status=STATUS_OK),
            )
            for col in (0, 1)
        ]
        return FrameCells(frame_id=path, cells=cells)

    monkeypatch.setattr("inventory.pipeline.frame_from_image", fake_frame)
    result = analyze_round(
        ["a.png", "b.png"], "t1", "before", identity=object(), quantity=object()
    )
    assert result.offsets == [0, -2]  # candidate.row + offset == reference.row
    assert result.overlap_count == 2
    assert result.stack_count == 2
    assert result.snapshot.materials["蜂窝"].quantity == 200
