"""可编辑报告页测试：求差、保存重建、重置、页面与本地服务。"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import report_editor
from inventory import corrections
from models.schema import SCHEMA_VERSION
from modules import storage


def _write_analysis(analysis_dir: str) -> None:
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": {
                "task_id": "t1",
                "phase": "before",
                "materials": {
                    "wood": {"material_id": "wood", "quantity": 100, "stack_count": 1},
                    "stone": {"material_id": "stone", "quantity": 5, "stack_count": 1},
                },
                "completeness": "complete",
                "observation_ids": [],
                "ignored_stack_count": 0,
                "failure_reason": "",
                "resolution_notes": [],
                "ignored_count": 0,
            },
        },
        os.path.join(analysis_dir, "before_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": {
                "task_id": "t1",
                "phase": "after",
                "materials": {
                    "wood": {"material_id": "wood", "quantity": 130, "stack_count": 1},
                },
                "completeness": "complete",
                "observation_ids": [],
                "ignored_stack_count": 0,
                "failure_reason": "",
                "resolution_notes": [],
                "ignored_count": 0,
            },
        },
        os.path.join(analysis_dir, "after_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "comparison_result",
            "payload": {
                "task_id": "t1",
                "increased": [
                    {
                        "material_id": "wood",
                        "before": 100,
                        "after": 130,
                        "delta": 30,
                        "status": "ok",
                        "reason": "",
                    }
                ],
                "decreased": [],
                "net": [],
                "unmatched": [
                    {
                        "material_id": "stone",
                        "present_in": "before",
                        "quantity": 5,
                        "reason": "识别退化",
                        "severity": "medium",
                    }
                ],
                "completeness": "needs_review",
                "failure_reason": "",
            },
        },
        os.path.join(analysis_dir, "comparison.json"),
    )


def test_corrections_from_desired_computes_remove_and_set() -> None:
    raw = {
        "wood": {"quantity": 100, "stack_count": 1},
        "stone": {"quantity": 5, "stack_count": 1},
    }
    desired = {
        "wood": {"quantity": 110, "stack_count": 1},
        "iron": {"quantity": 7, "stack_count": 2},
    }
    items = report_editor.corrections_from_desired(raw, desired, "before")
    by_key = {(item["type"], item["material_id"]): item for item in items}
    assert by_key[("remove_material", "stone")]["phase"] == "before"
    assert by_key[("set_material", "wood")]["quantity"] == 110
    assert by_key[("set_material", "iron")]["stack_count"] == 2
    assert len(items) == 3


def test_save_edited_report_rebuilds_without_touching_raw(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir)
    _write_analysis(analysis_dir)
    raw_path = os.path.join(analysis_dir, "before_snapshot.json")
    before_text = open(raw_path, encoding="utf-8").read()

    result = report_editor.save_edited_report(
        "t1",
        analysis_dir,
        {"wood": {"quantity": 110, "stack_count": 1}, "iron": {"quantity": 7, "stack_count": 1}},
        {"wood": {"quantity": 130, "stack_count": 1}},
        note="人工核对",
    )
    assert result["ok"] is True
    # 删除 stone、补录 iron、修正 wood 数量，共 3 条。
    assert len(result["applied"]) == 3
    assert os.path.isfile(result["report_path"])
    assert open(raw_path, encoding="utf-8").read() == before_text

    data = storage.load_json(os.path.join(analysis_dir, "report_data.json"))
    payload = data["payload"]
    assert payload["raw"]["before"]["materials"]["wood"]["quantity"] == 100
    assert payload["final"]["before"]["materials"]["wood"]["quantity"] == 110
    assert "iron" in payload["final"]["before"]["materials"]
    assert "stone" not in payload["final"]["before"]["materials"]
    report_html = open(os.path.join(analysis_dir, "report.html"), encoding="utf-8").read()
    assert "用户修正" in report_html
    assert "人工核对" in report_html


def test_save_edited_report_rejects_invalid_desired_snapshot(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir)
    _write_analysis(analysis_dir)

    bad = report_editor.save_edited_report(
        "t1", analysis_dir, {"wood": {"quantity": -1}}, {"wood": {"quantity": 1}}
    )
    assert bad["ok"] is False
    assert any("非负整数" in error for error in bad["errors"])
    assert not os.path.isfile(os.path.join(analysis_dir, "corrections.json"))


def test_reset_report_corrections_restores_raw(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir)
    _write_analysis(analysis_dir)
    report_editor.save_edited_report(
        "t1",
        analysis_dir,
        {"wood": {"quantity": 110, "stack_count": 1}},
        {"wood": {"quantity": 130, "stack_count": 1}},
    )
    result = report_editor.reset_report_corrections("t1", analysis_dir)
    assert result["ok"] is True
    data = corrections.load_corrections(analysis_dir)
    assert data["payload"]["corrections"] == []
    report = storage.load_json(os.path.join(analysis_dir, "report_data.json"))["payload"]
    assert report["final"]["comparison"] == report["raw"]["comparison"]


def test_build_editor_html_is_self_contained_and_escaped() -> None:
    payload = {
        "raw": {"before": {"materials": {}}, "after": {"materials": {}}},
        "final": {
            "before": {
                "materials": {
                    "<img src=x>": {
                        "material_id": "<img src=x>",
                        "quantity": 1,
                        "stack_count": 1,
                        "source": "user",
                    }
                }
            },
            "after": {"materials": {}},
        },
        "corrections": {
            "applied": [],
            "skipped": [{"reason": "跳过<script>原因"}],
            "invalid": [],
        },
    }
    document = report_editor.build_editor_html("t1", payload)
    assert "编辑库存报告" in document
    assert "id=\"save\"" in document
    assert "&lt;script&gt;" in document
    assert "<script>原因" not in document
    assert "\\u003cimg src=x\\u003e" in document
    assert "<link " not in document
    assert "src=\"http" not in document


def test_build_editor_html_shows_alias_readonly_and_escaped(monkeypatch) -> None:
    """别名以只读卡片显示且转义；编辑输入仍用稳定 ID。"""
    monkeypatch.setattr(
        report_editor.display_names,
        "load",
        lambda: {"wood": "木材<改>", "stone": "石头"},
    )
    payload = {
        "raw": {"before": {"materials": {}}, "after": {"materials": {}}},
        "final": {
            "before": {"materials": {"wood": {"material_id": "wood", "quantity": 1, "stack_count": 1, "source": "machine"}}},
            "after": {"materials": {}},
        },
        "corrections": {"applied": [], "skipped": [], "invalid": []},
    }
    document = report_editor.build_editor_html("t1", payload)
    assert "材料显示名" in document
    assert "木材&lt;改&gt;" in document
    assert "木材<改>" not in document
    # 编辑数据里仍是稳定 ID，不含别名；别名里的 < 被 JSON 转义，未污染编辑数据。
    assert '"wood": {' in document
    assert "木材\\u003c改\\u003e" not in document  # 别名未写入编辑数据


def test_local_server_serves_and_saves(tmp_path) -> None:
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir)
    _write_analysis(analysis_dir)
    handler = report_editor.make_handler("t1", analysis_dir)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as response:
            assert response.status == 200
            assert "编辑库存报告" in response.read().decode("utf-8")
        body = json.dumps(
            {
                "before": {"wood": {"quantity": 120, "stack_count": 1}},
                "after": {"wood": {"quantity": 130, "stack_count": 1}},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            base + "/api/save", data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
        assert result["ok"] is True
        data = storage.load_json(os.path.join(analysis_dir, "report_data.json"))["payload"]
        assert data["final"]["before"]["materials"]["wood"]["quantity"] == 120
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
