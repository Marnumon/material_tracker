"""材料显式确认记录测试：只测数据层，不创建 GUI 窗口。"""

from __future__ import annotations

import os

from inventory import material_confirmations


def test_load_missing_confirmations_returns_empty_set(tmp_path) -> None:
    directory = str(tmp_path / "analysis")
    os.makedirs(directory, exist_ok=True)
    assert material_confirmations.load_confirmations(directory) == set()


def test_save_and_load_confirmations_roundtrip(tmp_path) -> None:
    directory = str(tmp_path / "analysis")
    os.makedirs(directory, exist_ok=True)
    assert material_confirmations.save_confirmations(
        "t1", directory, ["喵喵草", "向阳花", "喵喵草", ""]
    ) is True
    assert material_confirmations.load_confirmations(directory) == {"喵喵草", "向阳花"}
    # 落盘内容带 envelope，字段稳定。
    import json

    data = json.load(open(material_confirmations.confirmations_path(directory), encoding="utf-8"))
    assert data["kind"] == "material_confirmations"
    assert data["payload"]["task_id"] == "t1"
    assert data["payload"]["confirmed_ids"] == ["向阳花", "喵喵草"]


def test_save_overwrites_previous_set(tmp_path) -> None:
    directory = str(tmp_path / "analysis")
    os.makedirs(directory, exist_ok=True)
    material_confirmations.save_confirmations("t1", directory, ["A", "B"])
    material_confirmations.save_confirmations("t1", directory, ["B"])
    assert material_confirmations.load_confirmations(directory) == {"B"}


def test_clear_confirmations_removes_file(tmp_path) -> None:
    directory = str(tmp_path / "analysis")
    os.makedirs(directory, exist_ok=True)
    material_confirmations.save_confirmations("t1", directory, ["A"])
    assert os.path.isfile(material_confirmations.confirmations_path(directory))
    assert material_confirmations.clear_confirmations(directory) is True
    assert material_confirmations.load_confirmations(directory) == set()
    # 重复清空是空操作。
    assert material_confirmations.clear_confirmations(directory) is True


def test_load_corrupt_confirmations_is_tolerant(tmp_path) -> None:
    directory = str(tmp_path / "analysis")
    os.makedirs(directory, exist_ok=True)
    with open(material_confirmations.confirmations_path(directory), "w", encoding="utf-8") as f:
        f.write("not json")
    assert material_confirmations.load_confirmations(directory) == set()
