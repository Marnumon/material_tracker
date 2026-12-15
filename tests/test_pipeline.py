"""阶段4存储/比较测试：合成数据，验证 schema 封装与差值边界。"""

import numpy as np

from inventory import pipeline
from models.schema import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    IdentityResult,
    InventorySnapshot,
    MaterialTotal,
    QuantityResult,
    SCHEMA_VERSION,
)
from modules import comparator, storage
from recognition.card_detector import CardCandidate
from recognition.card_detector import STATUS_OK as CARD_OK


def _snapshot(task: str, phase: str, data: dict[str, tuple[int, int]], completeness="complete"):
    return InventorySnapshot(
        task_id=task,
        phase=phase,
        materials={
            name: MaterialTotal(material_id=name, quantity=qty, stack_count=count)
            for name, (qty, count) in data.items()
        },
        completeness=completeness,
    )


def test_compare_snapshots_separates_direction() -> None:
    before = _snapshot("t1", "before", {"蜂窝": (100, 1), "睡铃": (50, 1), "消失": (7, 1)})
    after = _snapshot("t1", "after", {"蜂窝": (130, 1), "睡铃": (20, 1), "新增": (9, 1)})

    result = comparator.compare_snapshots(before, after)

    # 只有双边都识别到的材料才算变化；单边的「消失」「新增」一律不计算。
    assert [(d.material_id, d.delta) for d in result.increased] == [("蜂窝", 30)]
    assert [(d.material_id, d.delta) for d in result.decreased] == [("睡铃", -30)]
    assert {(u.material_id, u.present_in, u.quantity) for u in result.unmatched} == {
        ("消失", "before", 7), ("新增", "after", 9)
    }
    assert max(result.net, key=lambda d: abs(d.delta)).material_id == "睡铃"
    # 有单边材料即需人工复核，不因两轮都 complete 就标 complete。
    assert result.completeness == "needs_review"


def test_unmatched_when_missing_side_untrustworthy() -> None:
    """缺失侧含待复核项时，单边材料不能当 0，须列为无法比较。"""
    before = _snapshot("t1", "before", {"蜂窝": (100, 1), "雪菇": (27403, 1)})
    after = _snapshot("t1", "after", {"蜂窝": (130, 1)}, completeness="needs_review")

    result = comparator.compare_snapshots(before, after)

    assert result.completeness == "needs_review"
    assert [(u.material_id, u.present_in, u.quantity) for u in result.unmatched] == [
        ("雪菇", "before", 27403)
    ]
    assert result.unmatched[0].severity == "high"
    assert all(d.material_id != "雪菇" for d in result.decreased)
    assert [d.delta for d in result.increased] == [30]
    assert "缺失不等于 0" in result.failure_reason


def test_unmatched_when_before_side_untrustworthy() -> None:
    """BEFORE 不可信时，只在 AFTER 出现的材料也不能当成凭空新增。"""
    before = _snapshot("t1", "before", {"蜂窝": (100, 1)}, completeness="needs_review")
    after = _snapshot("t1", "after", {"蜂窝": (100, 1), "幽幽草": (41422, 1)})

    result = comparator.compare_snapshots(before, after)

    assert [(u.material_id, u.present_in) for u in result.unmatched] == [
        ("幽幽草", "after")
    ]
    assert result.increased == []
    assert result.completeness == "needs_review"
    assert result.unmatched[0].severity == "medium"


def test_unmatched_severity_thresholds() -> None:
    """分级是通用规则：数量极小小；否则 AFTER 消失为高、仅 AFTER 为中。"""
    from modules.comparator import _severity

    assert _severity("before", 69574) == "high"
    assert _severity("before", 42) == "low"
    assert _severity("after", 41422) == "medium"
    assert _severity("after", 99) == "low"
    assert _severity("before", 100) == "high"


def test_single_side_never_becomes_zero_even_when_missing_side_complete() -> None:
    """缺失侧即使标 complete，单边材料也不当 0、不算变化（截图无法证明真归零）。"""
    before = _snapshot("t1", "before", {"短木莲": (856, 1)})
    after = _snapshot("t1", "after", {})

    result = comparator.compare_snapshots(before, after)

    assert result.decreased == []
    assert result.net == []
    assert [(u.material_id, u.present_in, u.quantity) for u in result.unmatched] == [
        ("短木莲", "before", 856)
    ]
    assert result.completeness == "needs_review"
    assert "缺失不等于 0" in result.failure_reason


def test_quantity_jump_flagged_even_when_snapshots_complete() -> None:
    """大数放大被标突变待复核；两轮都 complete 也触发整体 needs_review。"""
    before = _snapshot("t1", "before", {"睡铃": (22818, 1), "蜂窝": (1000, 1)})
    after = _snapshot("t1", "after", {"睡铃": (77838, 1), "蜂窝": (1040, 1)})

    result = comparator.compare_snapshots(before, after)

    assert result.completeness == "needs_review"
    jump = next(d for d in result.net if d.material_id == "睡铃")
    assert jump.status == STATUS_NEEDS_REVIEW
    assert "数量突变" in jump.reason and "3.4 倍" in jump.reason
    # 正常小额变化不被误标
    normal = next(d for d in result.net if d.material_id == "蜂窝")
    assert normal.status == STATUS_NEEDS_REVIEW  # 整体 needs_review 时随大流
    assert normal.reason == ""
    assert "数量突变疑似误读" in result.failure_reason


def test_quantity_jump_covers_sudden_drop() -> None:
    """骤减同样算突变（末位漏读导致的大幅缩水）。"""
    before = _snapshot("t1", "before", {"向阳花": (13848, 1)})
    after = _snapshot("t1", "after", {"向阳花": (3448, 1)})

    result = comparator.compare_snapshots(before, after)

    drop = result.decreased[0]
    assert "骤减" in drop.reason
    assert drop.status == STATUS_NEEDS_REVIEW


def test_small_or_moderate_changes_not_flagged_as_jump() -> None:
    """小额翻倍与真实温和增长都不算突变。"""
    from modules.comparator import _jump_reason

    assert _jump_reason(3, 9) == ""       # 小额翻倍：基数不足
    assert _jump_reason(500, 1200) == ""  # 基数不足下限
    assert _jump_reason(10000, 13400) == ""  # 1.34 倍：真实增长裕度内
    assert _jump_reason(1000, 2000) != ""    # 恰好 2.0 倍：命中


def test_incomplete_snapshot_not_compared() -> None:
    before = _snapshot("t1", "before", {"蜂窝": (100, 1)}, completeness="incomplete")
    after = _snapshot("t1", "after", {"蜂窝": (130, 1)})

    result = comparator.compare_snapshots(before, after)

    assert result.completeness == "incomplete"
    assert result.net == []
    assert "缺口不能当作 0" in result.failure_reason


def test_storage_round_trip_with_schema(tmp_path) -> None:
    path = str(tmp_path / "snapshot.json")
    snapshot = _snapshot("t1", "before", {"幽影石": (42, 2)})

    assert storage.save_snapshot(snapshot, path)
    data = storage.load_snapshot(path)

    assert data["schema_version"] == SCHEMA_VERSION
    assert data["kind"] == "snapshot"
    assert data["payload"]["materials"]["幽影石"]["quantity"] == 42
    assert storage.check_schema(data)


def test_storage_missing_file_returns_empty(tmp_path) -> None:
    assert storage.load_snapshot(str(tmp_path / "missing.json")) == {}


def test_frame_from_image_keeps_truncated_flag(monkeypatch) -> None:
    """检测层的残缺标记必须传到关联层，否则无法自动消解。"""

    class _Identity:
        def recognize(self, crop, partial_crop=None):
            return IdentityResult(material_id="海神花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop, small_glyphs=None):
            return QuantityResult(quantity=514, status=STATUS_OK, confidence=0.8)

    card = CardCandidate(
        (0, 0, 80, 120), 0, 0, 1.0, CARD_OK, True,
        "卡片尺寸明显小于同帧基准，疑似残缺/遮挡", truncated=True,
    )
    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_backpack_region", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_cards", lambda image, grid, region: [card])

    frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())

    assert len(frame.cells) == 1
    assert frame.cells[0].truncated is True
    assert "残缺" in frame.cells[0].truncation_reason


def test_frame_from_image_marks_cursor_occluded_card(monkeypatch) -> None:
    """鼠标遮挡也要进入不可靠观察标记，才能被完整帧证据取代。"""

    class _Identity:
        def recognize(self, crop, partial_crop=None):
            return IdentityResult(material_id="彩玉花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop, small_glyphs=None):
            return QuantityResult(quantity=41, status=STATUS_OK, confidence=0.6)

    card = CardCandidate((0, 0, 80, 120), 0, 0, 1.0, CARD_OK, True)
    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_backpack_region", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_cards", lambda image, grid, region: [card])
    monkeypatch.setattr(pipeline, "cursor_occludes_quantity_band", lambda crop: True)

    frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())

    assert frame.cells[0].truncated is True
    assert "鼠标" in frame.cells[0].truncation_reason


def test_frame_from_image_marks_partial_crop_when_grid_fills_frame(monkeypatch) -> None:
    """背包区域几乎铺满整图时标记为局部裁剪；全屏截图不标记。"""
    from types import SimpleNamespace

    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_cards", lambda image, grid, region: [])

    for bbox, expected in (
        ((0, 0, 200, 200), True),
        ((10, 10, 190, 190), True),
        ((20, 30, 150, 160), False),
    ):
        monkeypatch.setattr(
            pipeline,
            "detect_backpack_region",
            lambda image, bbox=bbox: SimpleNamespace(bbox=bbox),
        )
        frame = pipeline.frame_from_image("fake.png", object(), object())
        assert frame.partial_crop is expected, bbox


def _round_cell(row: int, col: int, material: str, quantity: int):
    from inventory import CellObservation

    return CellObservation(
        row=row,
        col=col,
        identity=IdentityResult(material_id=material, status=STATUS_OK, confidence=0.95),
        quantity=QuantityResult(quantity=quantity, status=STATUS_OK, confidence=0.9),
    )


def test_analyze_round_allows_disjoint_frames_when_all_partial(monkeypatch) -> None:
    """所有帧都是局部裁剪时，不重叠的两帧应作为独立块保留并产出完整快照。"""
    from inventory import FrameCells

    frames = {
        "a.png": FrameCells(
            "a",
            [_round_cell(0, 0, "蜂窝", 100), _round_cell(1, 0, "睡铃", 200)],
            partial_crop=True,
        ),
        "b.png": FrameCells(
            "b",
            [_round_cell(0, 0, "海藻", 300), _round_cell(1, 0, "幽影石", 400)],
            partial_crop=True,
        ),
    }
    monkeypatch.setattr(
        pipeline, "frame_from_image", lambda path, identity, quantity: frames[path]
    )

    result = pipeline.analyze_round(["a.png", "b.png"], "t1", "before", object(), object())

    assert result.offsets == [0, 2]
    assert result.stack_count == 4
    assert {name for name in result.snapshot.materials} == {
        "蜂窝", "睡铃", "海藻", "幽影石",
    }
    assert result.snapshot.completeness == "complete"


def test_analyze_round_keeps_strict_association_for_fullscreen_frames(monkeypatch) -> None:
    """只要有一帧不是局部裁剪（全屏截图），就保持原有严格关联规则。"""
    from inventory import FrameCells

    frames = {
        "a.png": FrameCells(
            "a", [_round_cell(0, 0, "蜂窝", 100)], partial_crop=False
        ),
        "b.png": FrameCells(
            "b", [_round_cell(0, 0, "海藻", 300)], partial_crop=True
        ),
    }
    monkeypatch.setattr(
        pipeline, "frame_from_image", lambda path, identity, quantity: frames[path]
    )

    result = pipeline.analyze_round(["a.png", "b.png"], "t1", "before", object(), object())

    assert result.offsets == [0, None]
    assert result.stack_count == 1
    assert set(result.snapshot.materials) == {"蜂窝"}


def test_frame_from_image_passes_partial_crop_to_recognizers(monkeypatch) -> None:
    """局部裁剪标记必须传给身份与数量：前者按局部尺度搜索，后者启用小字号阈值。"""
    from types import SimpleNamespace

    received: list[tuple[str, bool]] = []

    class _Identity:
        def recognize(self, crop, partial_crop=None):
            received.append(("identity", partial_crop))
            return IdentityResult(material_id="海神花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop, small_glyphs=None):
            received.append(("quantity", small_glyphs))
            return QuantityResult(quantity=514, status=STATUS_OK, confidence=0.8)

    card = CardCandidate((0, 0, 80, 120), 0, 0, 1.0, CARD_OK, True)
    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_cards", lambda image, grid, region: [card])
    monkeypatch.setattr(pipeline, "cursor_occludes_quantity_band", lambda crop: False)

    for bbox, expected in (((0, 0, 200, 200), True), ((20, 30, 150, 160), False)):
        received.clear()
        monkeypatch.setattr(
            pipeline,
            "detect_backpack_region",
            lambda image, bbox=bbox: SimpleNamespace(bbox=bbox),
        )
        frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())
        assert frame.partial_crop is expected
        assert received == [("identity", expected), ("quantity", expected)]
