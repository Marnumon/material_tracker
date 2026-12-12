"""阶段4存储/比较测试：合成数据，验证 schema 封装与差值边界。"""

from models.schema import InventorySnapshot, MaterialTotal, SCHEMA_VERSION
from modules import comparator, storage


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
