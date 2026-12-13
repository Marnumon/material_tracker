"""展示层排除名单测试：三项非采集物在识别源与展示层都不复存在。

原始识别 JSON 保持只读，过滤只发生在展示/汇总入口。
"""

from __future__ import annotations

import json
import os

import desktop
import history
from inventory import display_names, excluded_materials
from modules import storage


def test_excluded_ids_are_exactly_the_three() -> None:
    assert excluded_materials.EXCLUDED_MATERIAL_IDS == {"蜂窝", "火焰石", "美愿结晶"}
    for name in ("蜂窝", "火焰石", "美愿结晶"):
        assert excluded_materials.is_excluded(name)
        assert excluded_materials.filter_id(name) == ""
    assert not excluded_materials.is_excluded("黑晶琉璃")
    assert excluded_materials.filter_id("黑晶琉璃") == "黑晶琉璃"


def test_filter_dict_and_rows() -> None:
    assert excluded_materials.filter_dict({"蜂窝": 1, "黑晶琉璃": 2}) == {"黑晶琉璃": 2}
    rows = [{"material_id": "火焰石"}, {"material_id": "伞伞菌"}, {"material_id": "美愿结晶"}]
    assert excluded_materials.filter_rows(rows) == [{"material_id": "伞伞菌"}]


def test_templates_and_icons_removed() -> None:
    root = desktop.PROJECT_ROOT
    for directory, exts in (
        (os.path.join(root, "resources", "templates"), (".png",)),
        (os.path.join(root, "resources", "material_icons"), (".webp", ".png")),
    ):
        if not os.path.isdir(directory):
            continue
        present = {os.path.splitext(name)[0] for name in os.listdir(directory) if name.lower().endswith(exts)}
        assert not (present & excluded_materials.EXCLUDED_MATERIAL_IDS)


def test_display_name_dict_removed() -> None:
    with open(display_names.default_path(), encoding="utf-8") as handle:
        names = json.load(handle)
    assert not (set(names) & excluded_materials.EXCLUDED_MATERIAL_IDS)


def test_load_board_filters_rows_and_snapshots(tmp_path) -> None:
    """构造含三项的分析数据，确认看板在展示层过滤，原始 JSON 不动。"""
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    comparison = {
        "net": [
            {"material_id": "蜂窝", "delta": 40, "status": "ok"},
            {"material_id": "黑晶琉璃", "delta": 10, "status": "ok"},
        ],
        "unmatched": [{"material_id": "火焰石", "quantity": 5, "present_in": "after"}],
    }
    before = {"materials": {"蜂窝": {"material_id": "蜂窝", "quantity": 100}}}
    after = {
        "materials": {
            "蜂窝": {"material_id": "蜂窝", "quantity": 140},
            "黑晶琉璃": {"material_id": "黑晶琉璃", "quantity": 10},
        }
    }
    envelope = lambda data: {"schema_version": "5", "kind": "test", "payload": data}
    storage.save_raw(envelope(comparison), str(analysis_dir / "comparison.json"))
    storage.save_raw(envelope(before), str(analysis_dir / "before_snapshot.json"))
    storage.save_raw(envelope(after), str(analysis_dir / "after_snapshot.json"))

    board = desktop.load_board("t_filter", analysis_dir=str(analysis_dir), names={})
    assert board is not None
    assert {row["material_id"] for row in board["rows"]} == {"黑晶琉璃"}
    assert "蜂窝" not in board["desired_before"]
    assert "蜂窝" not in board["desired_after"]

    # 原始 comparison.json 未被修改（数据在其 payload 层）
    with open(str(analysis_dir / "comparison.json"), encoding="utf-8") as handle:
        raw = json.load(handle)
    assert any(item["material_id"] == "蜂窝" for item in raw["payload"]["net"])


def test_history_counts_exclude_removed_materials() -> None:
    payload = {
        "net": [{"material_id": "蜂窝", "delta": 40}],
        "increased": [{"material_id": "蜂窝"}],
        "decreased": [],
        "unmatched": [{"material_id": "火焰石"}],
    }
    before = {"materials": {"蜂窝": {"material_id": "蜂窝", "quantity": 100}}}
    after = {"materials": {"蜂窝": {"material_id": "蜂窝", "quantity": 140}}}
    assert history._material_quantities(before) == {}
    assert history._material_quantities(after) == {}
    assert excluded_materials.filter_rows(payload["increased"]) == []
    assert excluded_materials.filter_rows(payload["unmatched"]) == []
