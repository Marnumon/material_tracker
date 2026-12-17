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


def test_declared_empty_before_counts_after_as_zero() -> None:
    """采集前整轮无截图（empty_round）：AFTER 材料按 0 起算，全为采集量。"""
    before = _snapshot("t1", "before", {})
    before.empty_round = True
    after = _snapshot("t1", "after", {"蜂窝": (130, 1), "睡铃": (20, 1)})

    result = comparator.compare_snapshots(before, after)

    assert [(d.material_id, d.delta) for d in result.increased] == [
        ("蜂窝", 130), ("睡铃", 20)
    ]
    assert result.decreased == []
    assert result.unmatched == []
    assert result.completeness == "complete"
    assert "空背包" in result.failure_reason


def test_declared_empty_after_counts_before_as_zero() -> None:
    """采集后整轮无截图（empty_round）：BEFORE 材料按 0 结算，全为消耗量。"""
    before = _snapshot("t1", "before", {"蜂窝": (100, 1), "睡铃": (50, 1)})
    after = _snapshot("t1", "after", {})
    after.empty_round = True

    result = comparator.compare_snapshots(before, after)

    assert [(d.material_id, d.delta) for d in result.decreased] == [
        ("蜂窝", -100), ("睡铃", -50)
    ]
    assert result.increased == []
    assert result.unmatched == []
    assert result.completeness == "complete"


def test_empty_round_and_material_gap_still_differ() -> None:
    """empty_round 只作用于整轮缺失；两侧都有图时的材料漏检仍走 unmatched。"""
    before = _snapshot("t1", "before", {"蜂窝": (100, 1)})
    before.empty_round = True
    after = _snapshot("t1", "after", {"睡铃": (30, 1)})
    # 两侧都有截图：空背包标记不应生效，仍按材料级缺失处理。
    before.empty_round = False

    result = comparator.compare_snapshots(before, after)
    assert result.net == []
    assert {(u.material_id, u.present_in) for u in result.unmatched} == {
        ("蜂窝", "before"), ("睡铃", "after")
    }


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
        def recognize(self, crop, card_width=None):
            return IdentityResult(material_id="海神花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop):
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
        def recognize(self, crop, card_width=None):
            return IdentityResult(material_id="彩玉花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop):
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


def test_analyze_round_keeps_disjoint_rejected_for_incompatible_layout(monkeypatch) -> None:
    """网格结构不同构（列集合不同）时，无交集帧不能顺序拼成独立行块。"""
    from inventory import FrameCells, FrameLayout

    def layout(columns):
        return FrameLayout(
            columns=columns,
            card_width=156.0,
            card_height=176.0,
            col_period=181.0,
            row_period=181.0,
            image_width=2400,
            image_height=1080,
        )

    frames = {
        "a.png": FrameCells(
            "a",
            [_round_cell(0, 0, "蜂窝", 100)],
            layout=layout((0, 1)),
        ),
        "b.png": FrameCells(
            "b",
            [_round_cell(0, 0, "海藻", 300)],
            layout=layout((0, 1, 2)),
        ),
    }
    monkeypatch.setattr(
        pipeline, "frame_from_image", lambda path, identity, quantity: frames[path]
    )

    result = pipeline.analyze_round(["a.png", "b.png"], "t1", "before", object(), object())

    assert result.offsets == [0, None]
    assert result.stack_count == 1
    assert set(result.snapshot.materials) == {"蜂窝"}


def test_analyze_round_appends_disjoint_frame_when_layout_isomorphic(monkeypatch) -> None:
    """结构同构且无共同材料的两帧按顺序追加为独立行块，不丢观察。"""
    from inventory import FrameCells, FrameLayout

    def layout(columns, width=156.0):
        return FrameLayout(
            columns=columns,
            card_width=width,
            card_height=176.0,
            col_period=181.0,
            row_period=181.0,
            image_width=2400,
            image_height=1080,
        )

    frames = {
        "a.png": FrameCells(
            "a",
            [_round_cell(0, 0, "蜂窝", 100), _round_cell(1, 0, "睡铃", 200)],
            layout=layout((0, 1)),
        ),
        "b.png": FrameCells(
            "b",
            [_round_cell(0, 0, "海藻", 300), _round_cell(1, 0, "幽影石", 400)],
            layout=layout((0, 1)),
        ),
    }
    monkeypatch.setattr(
        pipeline, "frame_from_image", lambda path, identity, quantity: frames[path]
    )

    result = pipeline.analyze_round(["a.png", "b.png"], "t1", "before", object(), object())

    assert result.offsets == [0, 2]
    assert result.stack_count == 4
    assert set(result.snapshot.materials) == {"蜂窝", "睡铃", "海藻", "幽影石"}
    notes = result.snapshot.resolution_notes
    assert any("帧 b" in note and "独立行块" in note for note in notes)


def test_frame_from_image_marks_partial_observation_only_in_known_columns(monkeypatch) -> None:
    """仅数量条可见且位于有效材料列的残卡保留为部分观察；列外/读数不完整则跳过。"""
    from models.schema import STATUS_NEEDS_REVIEW as QTY_REVIEW

    identity_calls: list[tuple[tuple[int, ...], float | None]] = []

    class _Identity:
        def recognize(self, crop, card_width=None):
            identity_calls.append((tuple(crop.shape), card_width))
            return IdentityResult(material_id="海神花", status=STATUS_OK, confidence=0.9)

    quantities = {"mode": "ok"}

    class _Quantity:
        def recognize(self, crop):
            if quantities["mode"] == "ok":
                return QuantityResult(
                    quantity=514, status=STATUS_OK, confidence=0.8, raw_text="x514"
                )
            if quantities["mode"] == "review":
                return QuantityResult(
                    quantity=514,
                    status=QTY_REVIEW,
                    confidence=0.5,
                    raw_text="x514",
                )
            return QuantityResult(
                quantity=514, status=STATUS_OK, confidence=0.8, raw_text="514"
            )

    ok_card = CardCandidate((0, 0, 80, 120), 3, 2, 1.0, CARD_OK, True)
    partial_card = CardCandidate((0, 10, 80, 120), 4, 2, 1.0, "truncated", True)

    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_backpack_region", lambda image: None)
    monkeypatch.setattr(pipeline, "cursor_occludes_quantity_band", lambda crop: False)

    monkeypatch.setattr(
        pipeline, "detect_cards", lambda image, grid, region: [ok_card, partial_card]
    )
    frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())

    assert [cell.row for cell in frame.cells] == [0, 1]
    assert [cell.col for cell in frame.cells] == [0, 0]
    assert frame.cells[0].partial is False
    assert frame.cells[0].identity.material_id == "海神花"
    partial = frame.cells[1]
    assert partial.partial is True
    assert partial.identity.status == STATUS_NEEDS_REVIEW
    assert partial.identity.material_id is None
    assert "仅数量条可见" in partial.truncation_reason
    assert partial.quantity.quantity == 514
    # 卡片宽度按同帧 ok 卡片中位宽度传给身份识别。
    assert all(width == 80.0 for _, width in identity_calls)

    # 部分观察不在同帧 ok 卡片覆盖的列里时（左侧导航栏假卡）应跳过。
    quantities["mode"] = "ok"
    outside = CardCandidate((0, 10, 80, 120), 4, 0, 1.0, "truncated", True)
    monkeypatch.setattr(
        pipeline, "detect_cards", lambda image, grid, region: [ok_card, outside]
    )
    frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())
    assert [cell.identity.material_id for cell in frame.cells] == ["海神花"]

    # 数量结果待复核或没有 x 前缀时不能当作部分观察证据。
    for mode in ("review", "no_prefix"):
        quantities["mode"] = mode
        monkeypatch.setattr(
            pipeline, "detect_cards", lambda image, grid, region: [ok_card, partial_card]
        )
        frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())
        assert [cell.partial for cell in frame.cells] == [False]


def test_frame_from_image_passes_median_card_width_and_normalizes_grid(monkeypatch) -> None:
    """身份识别收到同帧卡片中位宽度；行列与列集合按有效观察归零对齐。"""
    seen_widths: list[float | None] = []

    class _Identity:
        def recognize(self, crop, card_width=None):
            seen_widths.append(card_width)
            return IdentityResult(material_id="海神花", status=STATUS_OK, confidence=0.9)

    class _Quantity:
        def recognize(self, crop):
            return QuantityResult(quantity=514, status=STATUS_OK, confidence=0.8)

    cards = [
        CardCandidate((0, 0, 80, 120), 3, 2, 1.0, CARD_OK, True),
        CardCandidate((0, 0, 100, 120), 3, 3, 1.0, CARD_OK, True),
        CardCandidate((0, 0, 120, 120), 4, 2, 1.0, CARD_OK, True),
    ]
    monkeypatch.setattr(
        pipeline, "read_image", lambda path: np.zeros((200, 200, 3), dtype=np.uint8)
    )
    monkeypatch.setattr(pipeline, "detect_grid_lines", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_backpack_region", lambda image: None)
    monkeypatch.setattr(pipeline, "detect_cards", lambda image, grid, region: cards)
    monkeypatch.setattr(pipeline, "cursor_occludes_quantity_band", lambda crop: False)

    frame = pipeline.frame_from_image("fake.png", _Identity(), _Quantity())

    assert seen_widths == [100.0, 100.0, 100.0]
    assert [(cell.row, cell.col) for cell in frame.cells] == [(0, 0), (0, 1), (1, 0)]
    assert frame.cells[0].observation_id == "fake-r0c0"
    assert frame.layout is not None
    assert frame.layout.columns == (0, 1)
    assert frame.layout.card_width == 100.0
    assert frame.layout.image_width == 200
