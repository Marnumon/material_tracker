"""数据模型结构与 JSON 封装测试。"""

import json

from models import (
    SCHEMA_VERSION,
    InventorySnapshot,
    QuantityResult,
    envelope,
)


def test_failure_state_is_preserved() -> None:
    result = QuantityResult(status="failed", failure_reason="数量条二值化无字符")
    payload = envelope("quantity", result)["payload"]

    assert payload["status"] == "failed"
    assert payload["quantity"] is None
    assert payload["failure_reason"] == "数量条二值化无字符"


def test_snapshot_json_round_trip() -> None:
    snapshot = InventorySnapshot(task_id="task-001", phase="before", completeness="needs_review")
    text = json.dumps(envelope("snapshot", snapshot), ensure_ascii=False)
    restored = json.loads(text)

    assert restored["schema_version"] == SCHEMA_VERSION
    assert restored["payload"]["completeness"] == "needs_review"
    assert restored["payload"]["materials"] == {}
