"""阶段 0：数据模型结构与 JSON 封装测试（不涉及真实截图与 OCR）。"""

import json

from models import (
    SCHEMA_VERSION,
    CardObservation,
    IdentityResult,
    InventorySnapshot,
    QuantityResult,
    Task,
    envelope,
)


def test_task_envelope_has_schema_version() -> None:
    task = Task(task_id="task-001", created_at="2026-12-12T11:30:00")
    payload = envelope("task", task)

    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["kind"] == "task"
    assert payload["payload"]["task_id"] == "task-001"
    assert payload["payload"]["before"] is None
    assert payload["payload"]["after"] is None


def test_observation_keeps_identity_and_quantity_separate() -> None:
    observation = CardObservation(
        observation_id="obs-001",
        screenshot_path="data/tasks/task-001/before/frame_001.png",
        phase="before",
        bbox=(10, 20, 110, 150),
        identity=IdentityResult(material_id="mat_001", raw_text="幽影石", confidence=0.9),
        quantity=QuantityResult(quantity=42, raw_text="x42", confidence=0.8),
    )
    payload = envelope("observation", observation)["payload"]

    assert payload["identity"]["material_id"] == "mat_001"
    assert payload["quantity"]["quantity"] == 42
    assert payload["link_status"] == "pending"
    assert payload["link_confidence"] == 0.0


def test_failure_state_is_preserved() -> None:
    observation = CardObservation(
        observation_id="obs-002",
        screenshot_path="frame_002.png",
        phase="after",
        bbox=(0, 0, 1, 1),
        quantity=QuantityResult(status="failed", failure_reason="数量条二值化无字符"),
    )
    payload = envelope("observation", observation)["payload"]

    assert payload["quantity"]["status"] == "failed"
    assert payload["quantity"]["quantity"] is None
    assert payload["quantity"]["failure_reason"] == "数量条二值化无字符"


def test_snapshot_json_round_trip() -> None:
    snapshot = InventorySnapshot(task_id="task-001", phase="before", completeness="needs_review")
    text = json.dumps(envelope("snapshot", snapshot), ensure_ascii=False)
    restored = json.loads(text)

    assert restored["schema_version"] == SCHEMA_VERSION
    assert restored["payload"]["completeness"] == "needs_review"
    assert restored["payload"]["materials"] == {}
