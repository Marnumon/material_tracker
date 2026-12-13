"""任务显示名映射测试：纯逻辑，不创建窗口。"""

from __future__ import annotations

import json

from inventory import task_labels


def test_auto_label_from_timestamp() -> None:
    assert task_labels.auto_label("20261212_165304") == "12-12 16:53"
    assert task_labels.auto_label("20260103_090500") == "01-03 09:05"


def test_auto_label_keeps_unparsable_id() -> None:
    assert task_labels.auto_label("my_custom_task") == "my_custom_task"
    assert task_labels.auto_label("") == ""


def test_auto_label_ignores_summary_keeps_time_only() -> None:
    # 净变化已由任务面板独立列展示，任务名只保留时间。
    assert task_labels.auto_label("20261212_165304", {"net_delta": 52869}) == "12-12 16:53"
    assert task_labels.auto_label("20261212_165304", {"net_delta": -220299}) == "12-12 16:53"
    assert task_labels.auto_label("20261212_165304", {"net_delta": 0}) == "12-12 16:53"


def test_display_label_custom_overrides_auto() -> None:
    labels = {"20261212_165304": "雪地场景测试"}
    assert task_labels.display_label("20261212_165304", {"net_delta": 52869}, labels) == "雪地场景测试"
    assert task_labels.display_label("20261212_192247") == "12-12 19:22"


def test_display_with_id_keeps_stable_key() -> None:
    labels = {"20261212_165304": "雪地场景测试"}
    assert task_labels.display_with_id("20261212_165304", None, labels) == "雪地场景测试（20261212_165304）"
    assert task_labels.display_with_id("20261212_192247") == "12-12 19:22（20261212_192247）"
    assert task_labels.display_with_id("custom") == "custom"


def test_load_filters_invalid_entries(tmp_path) -> None:
    path = tmp_path / "task_labels.json"
    path.write_text(
        json.dumps(
            {
                "20261212_165304": "  雪地测试  ",
                "bad": "",
                "  ": "名字",
                "num": 123,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert task_labels.load(str(path)) == {"20261212_165304": "雪地测试"}


def test_load_missing_or_broken_file(tmp_path) -> None:
    assert task_labels.load(str(tmp_path / "missing.json")) == {}
    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    assert task_labels.load(str(broken)) == {}
