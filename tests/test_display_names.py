"""材料显示名字典测试：别名覆盖、回退、模板生成与失败降级。"""

import os

from inventory import display_names
from modules import storage


def _write(path, payload):
    storage.save_raw(payload, path)


def test_load_missing_or_broken_returns_empty(tmp_path) -> None:
    assert display_names.load(str(tmp_path / "none.json")) == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert display_names.load(str(broken)) == {}


def test_load_keeps_only_nonempty_string_pairs(tmp_path) -> None:
    path = str(tmp_path / "names.json")
    _write(
        path,
        {
            "wood": "木材",
            "stone": "石头",
            "": "空键",
            "empty": "",
            "num": 123,
            "none": None,
        },
    )
    loaded = display_names.load(path)
    assert loaded == {"wood": "木材", "stone": "石头"}


def test_display_name_falls_back_to_id() -> None:
    names = {"wood": "木材"}
    assert display_names.display_name("wood", names) == "木材"
    assert display_names.display_name("stone", names) == "stone"
    assert display_names.display_name("stone", None) == "stone"


def test_display_with_id_appends_stable_id_only_for_alias() -> None:
    names = {"wood": "木材"}
    assert display_names.display_with_id("wood", names) == "木材（wood）"
    assert display_names.display_with_id("stone", names) == "stone"
    # 键=值时不重复显示 ID，避免"短木莲（短木莲）"。
    assert display_names.display_with_id("短木莲", {"短木莲": "短木莲"}) == "短木莲"


def test_display_with_id_escapes_from_caller_not_here() -> None:
    """本模块只产出文本，HTML 转义由报告层负责。"""
    assert display_names.display_with_id("<x>", {"<x>": "别名"}) == "别名（<x>）"


def test_template_from_ids_dedupes_and_sorts() -> None:
    tpl = display_names.template_from_ids(["stone", "wood", "wood", "", None])
    assert tpl == {"stone": "stone", "wood": "wood"}


def test_template_from_directory_reads_image_stems(tmp_path) -> None:
    (tmp_path / "短木莲.png").write_bytes(b"x")
    (tmp_path / "wood.jpg").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("skip", encoding="utf-8")
    assert display_names.template_from_directory(str(tmp_path)) == {
        "wood": "wood",
        "短木莲": "短木莲",
    }


def test_save_template_does_not_overwrite_existing(tmp_path) -> None:
    path = str(tmp_path / "names.json")
    _write(path, {"wood": "木头"})
    assert display_names.save_template(["wood", "stone"], path) is None
    assert display_names.load(path) == {"wood": "木头"}


def test_save_template_creates_new(tmp_path) -> None:
    path = str(tmp_path / "names.json")
    assert display_names.save_template(["wood", "stone"], path) == path
    assert os.path.isfile(path)
    assert display_names.load(path) == {"wood": "wood", "stone": "stone"}
