"""历史任务汇总与趋势页测试：只写临时任务目录。"""

from __future__ import annotations

import json
import os

import analyze
import history
from models.schema import SCHEMA_VERSION
from modules import storage


def _snapshot(task_id: str, phase: str, materials: dict[str, int]) -> dict:
    return {
        "task_id": task_id,
        "phase": phase,
        "materials": {
            key: {"material_id": key, "quantity": value, "stack_count": 1}
            for key, value in materials.items()
        },
        "completeness": "complete",
        "observation_ids": [],
        "ignored_stack_count": 0,
        "failure_reason": "",
        "resolution_notes": [],
        "ignored_count": 0,
    }


def _comparison(task_id: str, before: dict[str, int], after: dict[str, int]) -> dict:
    diffs = []
    for material_id in sorted(set(before) | set(after)):
        b = before.get(material_id, 0)
        a = after.get(material_id, 0)
        diffs.append(
            {
                "material_id": material_id,
                "before": b,
                "after": a,
                "delta": a - b,
                "status": "ok",
                "reason": "",
            }
        )
    return {
        "task_id": task_id,
        "increased": [item for item in diffs if item["delta"] > 0],
        "decreased": [item for item in diffs if item["delta"] < 0],
        "net": [item for item in diffs if item["delta"]],
        "unmatched": [],
        "completeness": "complete",
        "failure_reason": "",
    }


def _write_raw_analysis(
    root: str,
    task_id: str,
    before_materials: dict[str, int],
    after_materials: dict[str, int],
    *,
    with_report: bool = True,
) -> str:
    analysis_dir = os.path.join(root, task_id, "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": _snapshot(task_id, "before", before_materials),
        },
        os.path.join(analysis_dir, "before_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "snapshot",
            "payload": _snapshot(task_id, "after", after_materials),
        },
        os.path.join(analysis_dir, "after_snapshot.json"),
    )
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "comparison_result",
            "payload": _comparison(task_id, before_materials, after_materials),
        },
        os.path.join(analysis_dir, "comparison.json"),
    )
    if with_report:
        with open(os.path.join(analysis_dir, "report.html"), "w", encoding="utf-8") as handle:
            handle.write(f"<html>{task_id}</html>")
    return analysis_dir


def test_collect_tasks_skips_invalid_or_incomplete_dirs(tmp_path) -> None:
    root = str(tmp_path / "tasks")
    _write_raw_analysis(root, "t1", {"wood": 10}, {"wood": 8})
    _write_raw_analysis(root, "bad.id", {"wood": 1}, {"wood": 2})
    os.makedirs(os.path.join(root, "t2"), exist_ok=True)
    partial = os.path.join(root, "t3", "analysis")
    os.makedirs(partial, exist_ok=True)
    storage.save_raw({"payload": _comparison("t3", {}, {})}, os.path.join(partial, "comparison.json"))

    tasks = history.collect_tasks(root)
    assert [item["task_id"] for item in tasks] == ["t1"]
    assert tasks[0]["before_total"] == 10
    assert tasks[0]["after_total"] == 8
    assert tasks[0]["net_delta"] == -2
    assert tasks[0]["source"] == "raw"
    assert tasks[0]["generated_at"]


def test_collect_tasks_prefers_report_data_and_counts_corrections(tmp_path) -> None:
    root = str(tmp_path / "tasks")
    analysis_dir = _write_raw_analysis(root, "t1", {"wood": 10}, {"wood": 8})
    storage.save_raw(
        {
            "schema_version": SCHEMA_VERSION,
            "kind": "report_data",
            "payload": {
                "task_id": "t1",
                "generated_at": "2026-12-12 22:00:00",
                "final": {
                    "before": _snapshot("t1", "before", {"wood": 10}),
                    "after": _snapshot("t1", "after", {"wood": 12}),
                    "comparison": _comparison("t1", {"wood": 10}, {"wood": 12}),
                },
                "corrections": {
                    "applied": [{"id": "c1", "type": "set_material"}],
                    "skipped": [],
                    "invalid": [],
                },
            },
        },
        os.path.join(analysis_dir, "report_data.json"),
    )

    task = history.collect_tasks(root)[0]
    assert task["source"] == "report_data"
    assert task["generated_at"] == "2026-12-12 22:00:00"
    assert task["after_total"] == 12
    assert task["net_delta"] == 2
    assert task["correction_count"] == 1


def test_collect_materials_keeps_missing_side_as_none() -> None:
    tasks = [
        {
            "task_id": "t1",
            "materials": {"before": {"wood": 3}, "after": {}},
        },
        {
            "task_id": "t2",
            "materials": {"before": {}, "after": {"wood": 5}},
        },
    ]
    rows = history.collect_materials(tasks)
    assert len(rows) == 1
    assert rows[0]["material_id"] == "wood"
    assert rows[0]["tasks"]["t1"] == {"before": 3, "after": None, "delta": None}
    assert rows[0]["tasks"]["t2"] == {"before": None, "after": 5, "delta": None}


def test_build_html_is_self_contained_and_escapes_alias(tmp_path) -> None:
    root = str(tmp_path / "tasks")
    _write_raw_analysis(root, "t1", {"wood": 10}, {"wood": 12})
    _write_raw_analysis(root, "t2", {"wood": 12, "stone": 4}, {"stone": 4})
    tasks = history.collect_tasks(root)
    materials = history.collect_materials(tasks)
    document = history.build_html(
        tasks,
        materials,
        "2026-12-12 22:10:00",
        names={"wood": "木材<改>"},
        output_dir=str(tmp_path / "history"),
    )
    assert "木材&lt;改&gt;（wood）" in document
    assert "木材<改>" not in document
    assert 'src="http' not in document
    assert '<svg class="trend"' in document
    assert "#c0392b" in document  # 增加为红色
    assert "#16855b" in document  # 减少为绿色
    assert "../tasks/t1/analysis/report.html" in document


def test_generate_history_writes_data_and_html(tmp_path) -> None:
    root = str(tmp_path / "tasks")
    _write_raw_analysis(root, "t1", {"wood": 2}, {"wood": 5})
    _write_raw_analysis(root, "t2", {"wood": 5}, {"wood": 4})
    output_dir = str(tmp_path / "history")
    names_path = str(tmp_path / "names.json")
    with open(names_path, "w", encoding="utf-8") as handle:
        json.dump({"wood": "木材"}, handle, ensure_ascii=False)

    path = history.generate_history(root, output_dir, names_path)
    assert path == os.path.join(output_dir, "report.html")
    assert os.path.isfile(path)

    data_path = os.path.join(output_dir, "history_data.json")
    with open(data_path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    assert data["kind"] == "history"
    assert len(data["payload"]["tasks"]) == 2
    assert data["payload"]["tasks"][0]["task_id"] == "t1"
    assert data["payload"]["materials"][0]["material_id"] == "wood"

    with open(path, "r", encoding="utf-8") as handle:
        document = handle.read()
    assert "木材（wood）" in document
    assert "历史任务与趋势" in document


def test_analyze_history_paths_only_refresh_default_tasks(tmp_path, monkeypatch) -> None:
    tasks_root = str(tmp_path / "tasks")
    monkeypatch.setattr(history, "DEFAULT_TASKS_DIR", tasks_root)

    assert analyze._history_paths(str(tmp_path / "custom" / "analysis")) is None
    assert analyze._history_paths(os.path.join(tasks_root, "t1", "analysis")) == (
        tasks_root,
        str(tmp_path / "history"),
    )


def test_generate_history_with_no_tasks_still_writes_page(tmp_path) -> None:
    output_dir = str(tmp_path / "history")
    path = history.generate_history(str(tmp_path / "missing"), output_dir)
    assert path and os.path.isfile(path)
    with open(path, "r", encoding="utf-8") as handle:
        document = handle.read()
    assert "暂无任务数据" in document
    assert "暂无可汇总的任务" in document
