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

    assert result.completeness == "complete"
    assert [(d.material_id, d.delta) for d in result.increased] == [
        ("蜂窝", 30), ("新增", 9)
    ]
    assert [(d.material_id, d.delta) for d in result.decreased] == [
        ("睡铃", -30), ("消失", -7)
    ]
    assert max(result.net, key=lambda d: abs(d.delta)).material_id in {"蜂窝", "睡铃"}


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
    assert "未当作 0" in result.failure_reason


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


def test_real_zero_kept_when_missing_side_complete() -> None:
    """缺失侧快照可信时，材料归零是真实变化，仍按 0 计差。"""
    before = _snapshot("t1", "before", {"短木莲": (856, 1)})
    after = _snapshot("t1", "after", {})

    result = comparator.compare_snapshots(before, after)

    assert result.unmatched == []
    assert [(d.material_id, d.before, d.after, d.delta) for d in result.decreased] == [
        ("短木莲", 856, 0, -856)
    ]
    assert result.completeness == "complete"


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


def test_legacy_compare_dict() -> None:
    result = comparator.compare({"a": 5, "b": 10}, {"a": 3, "c": 2})
    assert result["details"] == [
        {"name": "b", "before": 10, "after": 0, "delta": -10},
        {"name": "a", "before": 5, "after": 3, "delta": -2},
        {"name": "c", "before": 0, "after": 2, "delta": 2},
    ]
    assert result["total_delta"] == -10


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
        def recognize(self, crop):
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
        def recognize(self, crop):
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
