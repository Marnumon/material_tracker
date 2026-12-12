"""阶段4快照构建测试：合成堆叠格，验证汇总与完整性。"""

from models.schema import (
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_NOT_MATERIAL,
    STATUS_OK,
    IdentityResult,
    QuantityResult,
)
from inventory import LinkedStack
from inventory.snapshot import build_snapshot


def _stack(
    sid: str,
    material: str,
    qty: int,
    id_status: str = STATUS_OK,
    qty_status: str = STATUS_OK,
    link_status: str = STATUS_OK,
    resolution_note: str = "",
) -> LinkedStack:
    return LinkedStack(
        stack_id=sid,
        row=0,
        col=0,
        identity=IdentityResult(material_id=material, status=id_status, confidence=0.9),
        quantity=QuantityResult(quantity=qty, status=qty_status, confidence=0.9),
        observation_ids=[sid],
        link_status=link_status,
        resolution_note=resolution_note,
    )


def test_snapshot_sums_stacks_per_material() -> None:
    """同一种材料的多个堆叠格合计数量，并统计堆叠格数。"""
    stacks = [
        _stack("s1", "蜂窝", 100),
        _stack("s2", "蜂窝", 50),
        _stack("s3", "睡铃", 42),
    ]
    snapshot = build_snapshot("t1", "before", stacks)

    assert snapshot.completeness == "complete"
    assert snapshot.materials["蜂窝"].quantity == 150
    assert snapshot.materials["蜂窝"].stack_count == 2
    assert snapshot.materials["睡铃"].quantity == 42
    assert snapshot.materials["睡铃"].stack_count == 1


def test_failed_stack_excluded_from_totals() -> None:
    """失败的数量不猜测成 0 也不计入总量，快照标记不完整。"""
    stacks = [
        _stack("s1", "蜂窝", 100),
        _stack("s2", "睡铃", 42, qty_status=STATUS_FAILED),
    ]
    snapshot = build_snapshot("t1", "before", stacks)

    assert snapshot.completeness == "incomplete"
    assert "睡铃" not in snapshot.materials
    assert snapshot.materials["蜂窝"].quantity == 100
    assert "识别失败" in snapshot.failure_reason


def test_non_material_stacks_are_ignored_without_blocking() -> None:
    """非采集物本就不在统计范围，不能把快照标成 incomplete。"""
    stacks = [
        _stack("s1", "蜂窝", 100),
        _stack("s2", None, 0, id_status=STATUS_NOT_MATERIAL, qty_status=STATUS_NOT_MATERIAL),
    ]
    snapshot = build_snapshot("t1", "before", stacks)

    assert snapshot.completeness == "complete"
    assert snapshot.ignored_stack_count == 1
    assert snapshot.materials["蜂窝"].quantity == 100
    assert snapshot.failure_reason == ""


def test_needs_review_stack_marks_snapshot() -> None:
    """待复核格不计入汇总，快照标记 needs_review。"""
    stacks = [
        _stack("s1", "蜂窝", 100),
        _stack("s2", "睡铃", 42, id_status=STATUS_NEEDS_REVIEW),
    ]
    snapshot = build_snapshot("t1", "before", stacks)

    assert snapshot.completeness == "needs_review"
    assert "睡铃" not in snapshot.materials


def test_unresolved_frame_marks_incomplete() -> None:
    """未能关联的帧计入完整性，避免静默丢数据。"""
    snapshot = build_snapshot("t1", "before", [_stack("s1", "蜂窝", 100)], unresolved_frame_count=1)
    assert snapshot.completeness == "incomplete"
    assert "无法与其他帧关联" in snapshot.failure_reason


def test_resolution_note_is_recorded_without_blocking() -> None:
    """自动消解说明写入快照，但不把完整快照重新标记为待复核。"""
    note = "frame_002 残缺观察（疑似遮挡）的数量已由完整帧证据取代"
    snapshot = build_snapshot(
        "t1", "before", [_stack("s1", "蜂窝", 100, resolution_note=note)]
    )

    assert snapshot.completeness == "complete"
    assert snapshot.failure_reason == ""
    assert snapshot.resolution_notes == [f"s1 {note}"]
