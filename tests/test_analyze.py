"""差值分析入口测试：全部使用合成快照/注入的帧，不依赖真实截图答案。"""

from __future__ import annotations

import json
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
    # 只有双边都识别到的材料才算变化；仅在 AFTER 出现的「新增」列为无法比较。
    assert [(d["material_id"], d["delta"]) for d in result["payload"]["increased"]] == [
        ("蜂窝", 30)
    ]
    assert [(d["material_id"], d["delta"]) for d in result["payload"]["decreased"]] == [
        ("睡铃", -30)
    ]
    assert [(u["material_id"], u["present_in"]) for u in result["payload"]["unmatched"]] == [
        ("新增", "after")
    ]


def test_main_generates_report_data_after_saving(tmp_path, monkeypatch) -> None:
    """分析跑完生成统一 report_data.json 供看板读取，不再生成 html 报告。"""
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

    data = output / "report_data.json"
    assert data.exists()
    payload = json.loads(data.read_text(encoding="utf-8"))["payload"]
    assert payload["task_id"] == "t1"
    assert "蜂窝" in payload["final"]["before"]["materials"]
    assert not (output / "report.html").exists()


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
    assert empty.snapshot.empty_round is False
    assert "无 frame_*.png" in empty.snapshot.failure_reason


def test_declared_empty_round_is_complete_and_marked() -> None:
    """另一侧有截图时，空轮次声明为空背包：complete + empty_round。"""
    empty = _round("t1", "before", {}, frame_count=0)
    analyze._guard_empty_round(empty, "before", allow_empty=True)
    assert empty.snapshot.empty_round is True
    assert empty.snapshot.completeness == "complete"
    assert "空背包" in empty.snapshot.failure_reason


def test_main_single_round_without_declaration_is_incomplete(tmp_path, monkeypatch) -> None:
    """只提交一侧截图但未声明另一侧空背包：不得自动推断，整体 incomplete。"""
    monkeypatch.setattr(
        analyze.manifest, "scan_frames",
        lambda directory: [] if "b" in os.path.basename(directory) else ["a.png"],
    )

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {}, frame_count=0)
        return _round(task_id, phase, {"蜂窝": (130, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    # 没有空背包声明：analyze 必须保持 incomplete，不把空轮次当 0。
    monkeypatch.setattr(analyze.empty_backpack, "is_declared", lambda *_a: False)
    output = tmp_path / "analysis"
    code = analyze.main([
        "--task-id", "t1",
        "--before-dir", str(tmp_path / "b"),
        "--after-dir", str(tmp_path / "a"),
        "--output-dir", str(output),
    ])
    assert code == 1
    result = storage.load_result(str(output / "comparison.json"))["payload"]
    assert result["completeness"] == "incomplete"
    assert result["net"] == []
    before = storage.load_snapshot(str(output / "before_snapshot.json"))["payload"]
    assert before["empty_round"] is False


def test_main_single_after_round_counts_before_as_zero(tmp_path, monkeypatch) -> None:
    """只提交采集后截图 + 采集前已声明空背包：所有材料按 0 算采集量。"""
    monkeypatch.setattr(
        analyze.manifest, "scan_frames",
        lambda directory: [] if "b" in os.path.basename(directory) else ["a.png"],
    )

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {}, frame_count=0)
        return _round(task_id, phase, {"蜂窝": (130, 1), "睡铃": (20, 1)})

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    # 用户显式声明采集前背包为空。
    monkeypatch.setattr(
        analyze.empty_backpack, "is_declared",
        lambda _tid, ph: ph == "before",
    )
    output = tmp_path / "analysis"
    code = analyze.main([
        "--task-id", "t1",
        "--before-dir", str(tmp_path / "b"),
        "--after-dir", str(tmp_path / "a"),
        "--output-dir", str(output),
    ])
    assert code == 0
    result = storage.load_result(str(output / "comparison.json"))["payload"]
    assert [(d["material_id"], d["delta"]) for d in result["increased"]] == [
        ("蜂窝", 130), ("睡铃", 20)
    ]
    assert result["decreased"] == []
    assert result["unmatched"] == []
    assert result["completeness"] == "complete"
    assert "空背包" in result["failure_reason"]
    before = storage.load_snapshot(str(output / "before_snapshot.json"))["payload"]
    assert before["empty_round"] is True


def test_main_single_before_round_counts_after_as_zero(tmp_path, monkeypatch) -> None:
    """只提交采集前截图：采集后声明空背包，所有材料按 0 算消耗量。"""
    monkeypatch.setattr(
        analyze.manifest, "scan_frames",
        lambda directory: ["b.png"] if os.path.basename(directory) == "b" else [],
    )

    def fake_round(paths, task_id, phase):
        if phase == "before":
            return _round(task_id, phase, {"蜂窝": (100, 1), "睡铃": (50, 1)})
        return _round(task_id, phase, {}, frame_count=0)

    monkeypatch.setattr(analyze, "analyze_round", fake_round)
    # 用户显式声明采集后背包为空。
    monkeypatch.setattr(
        analyze.empty_backpack, "is_declared",
        lambda _tid, ph: ph == "after",
    )
    output = tmp_path / "analysis"
    code = analyze.main([
        "--task-id", "t1",
        "--before-dir", str(tmp_path / "b"),
        "--after-dir", str(tmp_path / "a"),
        "--output-dir", str(output),
    ])
    assert code == 0
    result = storage.load_result(str(output / "comparison.json"))["payload"]
    assert [(d["material_id"], d["delta"]) for d in result["decreased"]] == [
        ("蜂窝", -100), ("睡铃", -50)
    ]
    assert result["increased"] == []
    assert result["unmatched"] == []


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
