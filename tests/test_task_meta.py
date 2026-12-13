"""任务备注字典测试：只测纯逻辑，不创建 GUI。"""

from __future__ import annotations

import json

from inventory import task_meta


def test_default_path() -> None:
    path = task_meta.default_path()
    assert path.endswith("data/task_notes.json") or path.endswith("data\\task_notes.json")


def test_load_missing_or_broken_returns_empty(tmp_path) -> None:
    assert task_meta.load(str(tmp_path / "missing.json")) == {}
    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    assert task_meta.load(str(broken)) == {}


def test_load_filters_invalid_entries(tmp_path) -> None:
    path = tmp_path / "notes.json"
    path.write_text(
        json.dumps({"t1": "雪地测试", "t2": "  ", "t3": 123, "": "无键"}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert task_meta.load(str(path)) == {"t1": "雪地测试"}


def test_set_note_and_clear(tmp_path) -> None:
    path = str(tmp_path / "notes.json")
    task_meta.set_note("t1", "  回归测试  ", path)
    assert task_meta.get_note("t1", task_meta.load(path)) == "回归测试"
    task_meta.set_note("t1", "", path)  # 空字符串清除
    assert task_meta.get_note("t1", task_meta.load(path)) == ""


def test_set_note_rejects_empty_id(tmp_path) -> None:
    path = str(tmp_path / "notes.json")
    task_meta.set_note("   ", "备注", path)
    assert task_meta.load(path) == {}


def test_save_is_atomic_written_json(tmp_path) -> None:
    path = str(tmp_path / "notes.json")
    assert task_meta.save({"t1": "备注"}, path) is True
    assert json.loads(open(path, encoding="utf-8").read()) == {"t1": "备注"}
    assert not (tmp_path / "notes.json.tmp").exists()
