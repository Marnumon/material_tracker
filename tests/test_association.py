"""阶段4跨截图关联测试：全部用合成观察对象，不依赖真实截图。"""

from models.schema import IdentityResult, QuantityResult, STATUS_OK
from inventory import CellObservation, FrameCells, associate, estimate_row_offset


def _obs(
    row: int,
    col: int,
    material: str,
    qty: int,
    oid: str = "",
    truncated: bool = False,
    truncation_reason: str = "",
) -> CellObservation:
    return CellObservation(
        row=row,
        col=col,
        identity=IdentityResult(material_id=material, status=STATUS_OK, confidence=0.95),
        quantity=QuantityResult(quantity=qty, status=STATUS_OK, confidence=0.9),
        observation_id=oid,
        truncated=truncated,
        truncation_reason=truncation_reason,
    )


def test_estimate_offset_from_data() -> None:
    """两帧重叠 3 行：偏移必须由数据得出，不由常量写死。"""
    a = FrameCells("a", [_obs(5, c, "蜂窝", 100 + c) for c in range(3)])
    b = FrameCells("b", [_obs(2, c, "蜂窝", 100 + c) for c in range(3)])
    assert estimate_row_offset(a, b) == 3
    assert estimate_row_offset(b, a) == -3


def test_estimate_offset_returns_none_without_overlap() -> None:
    """没有共同材料/数量证据时，不应强行关联。"""
    a = FrameCells("a", [_obs(5, c, "蜂窝", 100 + c) for c in range(3)])
    b = FrameCells("b", [_obs(2, c, "海藻", 900 + c) for c in range(3)])
    assert estimate_row_offset(a, b) is None


def test_associate_deduplicates_overlap() -> None:
    """同一堆叠格在两帧出现时只保留一份，数量不翻倍。"""
    a = FrameCells("a", [_obs(5, 0, "蜂窝", 100, "a1"), _obs(6, 0, "睡铃", 42, "a2")])
    b = FrameCells("b", [_obs(2, 0, "蜂窝", 100, "b1"), _obs(3, 0, "睡铃", 42, "b2")])

    stacks, offsets = associate([a, b])

    assert offsets == [0, 3]
    assert len(stacks) == 2
    cell = [s for s in stacks if s.identity.material_id == "蜂窝"][0]
    assert cell.quantity.quantity == 100  # 不是 200
    assert cell.source_frames == ["a", "b"]
    assert set(cell.observation_ids) == {"a1", "b1"}


def test_associate_marks_conflict_without_guessing() -> None:
    """同一格两帧身份/数量冲突时标为 needs_review，不猜测。"""
    # 先放 3 个一致的格建立偏移证据，再放 1 个冲突格。
    a = FrameCells(
        "a",
        [
            _obs(5, 1, "蜂窝", 101),
            _obs(5, 2, "蜂窝", 102),
            _obs(5, 3, "蜂窝", 103),
            _obs(6, 0, "蜂窝", 100),
        ],
    )
    b = FrameCells(
        "b",
        [
            _obs(2, 1, "蜂窝", 101),
            _obs(2, 2, "蜂窝", 102),
            _obs(2, 3, "蜂窝", 103),
            _obs(3, 0, "睡铃", 999),
        ],
    )

    stacks, offsets = associate([a, b])

    assert offsets == [0, 3]
    conflict = [s for s in stacks if s.row == 6][0]
    assert conflict.link_status == "needs_review"
    assert "跨帧身份不一致" in conflict.identity.failure_reason
    assert "跨帧数量不一致" in conflict.quantity.failure_reason
    assert conflict.identity.material_id is None
    assert conflict.quantity.quantity is None


def test_unresolved_frame_is_skipped() -> None:
    """偏移证据不足的帧不进入关联，返回 None 供调用方标记完整性。"""
    a = FrameCells("a", [_obs(5, 0, "蜂窝", 100)])
    b = FrameCells("b", [_obs(2, 0, "海藻", 900)])

    stacks, offsets = associate([a, b])

    assert offsets == [0, None]
    assert len(stacks) == 1  # 只保留参考帧的观察


def test_truncated_observation_does_not_vote_for_offset() -> None:
    """残缺观察不能提供行偏移证据，避免遮挡读数影响配准。"""
    a = FrameCells("a", [_obs(5, c, "蜂窝", 100 + c, truncated=True) for c in range(3)])
    b = FrameCells("b", [_obs(2, c, "蜂窝", 100 + c, truncated=True) for c in range(3)])

    assert estimate_row_offset(a, b) is None


def test_truncated_observation_is_resolved_by_complete_frame() -> None:
    """残缺帧末尾数字被挡住时，完整帧读数胜出，冲突被自动消解。"""
    a = FrameCells(
        "full",
        [
            _obs(5, 1, "蜂窝", 101),
            _obs(5, 2, "蜂窝", 102),
            _obs(5, 3, "蜂窝", 103),
            _obs(6, 7, "海神花", 5148, "full-r6c7"),
        ],
    )
    b = FrameCells(
        "occluded",
        [
            _obs(2, 1, "蜂窝", 101),
            _obs(2, 2, "蜂窝", 102),
            _obs(2, 3, "蜂窝", 103),
            _obs(
                3,
                7,
                "海神花",
                514,
                "occluded-r3c7",
                truncated=True,
                truncation_reason="卡片尺寸明显小于同帧基准，疑似残缺/遮挡",
            ),
        ],
    )

    stacks, offsets = associate([a, b])

    assert offsets == [0, 3]
    stack = [s for s in stacks if s.row == 6][0]
    assert stack.identity.material_id == "海神花"
    assert stack.quantity.quantity == 5148  # 不是残缺读数 514
    assert stack.link_status == "ok"
    assert stack.failure_reason == ""
    assert "残缺观察" in stack.resolution_note
    assert "occluded" in stack.resolution_note


def test_no_complete_evidence_keeps_truncated_conflict() -> None:
    """两帧都残缺且读数不同，不能凭数值长短猜测。"""
    a = FrameCells(
        "a",
        [
            _obs(5, 1, "蜂窝", 101),
            _obs(5, 2, "蜂窝", 102),
            _obs(5, 3, "蜂窝", 103),
            _obs(6, 7, "海神花", 5148, truncated=True),
        ],
    )
    b = FrameCells(
        "b",
        [
            _obs(2, 1, "蜂窝", 101),
            _obs(2, 2, "蜂窝", 102),
            _obs(2, 3, "蜂窝", 103),
            _obs(3, 7, "海神花", 514, truncated=True),
        ],
    )

    stacks, offsets = associate([a, b])

    assert offsets == [0, 3]
    stack = [s for s in stacks if s.row == 6][0]
    assert stack.link_status == "needs_review"
    assert stack.quantity.quantity is None
    assert "跨帧数量不一致" in stack.quantity.failure_reason
    assert stack.resolution_note == ""
