"""材料显示名字典测试：别名覆盖、回退与失败降级。"""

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
