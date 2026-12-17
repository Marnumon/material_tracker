"""矿/花两类净变化统计的纯逻辑测试。

口径（用户确认）：统计本次净变化量，只统计有可靠 delta 的 changed 行；
unmatched 不参与（缺失侧不可信，绝不当 0）；矿按稳定 material_id 判定。
"""

from __future__ import annotations

import desktop


def _changed(material_id: str, delta: int) -> dict:
    return {"kind": "changed", "material_id": material_id, "delta": delta}


def _unmatched(material_id: str, present_in: str = "after") -> dict:
    return {
        "kind": "unmatched",
        "material_id": material_id,
        "delta": None,
        "present_in": present_in,
    }


def test_ore_ids_are_the_four_defined_by_user() -> None:
    assert desktop.ORE_MATERIAL_IDS == {"黑晶琉璃", "黄石榴石", "蓝晶碧玺", "紫莲刚玉"}


def test_category_net_totals_splits_ore_and_flower() -> None:
    rows = [
        _changed("黑晶琉璃", 1000),   # 矿
        _changed("黄石榴石", 500),    # 矿
        _changed("蓝晶碧玺", -200),   # 矿（减少）
        _changed("紫莲刚玉", 50),     # 矿
        _changed("伞伞菌", 300),      # 花
        _changed("喵喵草", -80),      # 花（减少）
    ]
    assert desktop.category_net_totals(rows) == {"ore": 1350, "flower": 220}


def test_unmatched_rows_are_excluded_not_treated_as_zero() -> None:
    rows = [
        _changed("黑晶琉璃", 100),
        _unmatched("黑晶琉璃", "after"),   # 同名 unmatched 也不能混入
        _unmatched("睡铃"),                # 花，但无 delta，不参与
        _changed("伞伞菌", 40),
    ]
    assert desktop.category_net_totals(rows) == {"ore": 100, "flower": 40}


def test_non_integer_delta_is_skipped() -> None:
    rows = [
        _changed("黑晶琉璃", 100),
        {"kind": "changed", "material_id": "喵喵草", "delta": None},
        {"kind": "changed", "material_id": "伞伞菌", "delta": "12"},
        {"kind": "changed", "material_id": "彩玉花", "delta": True},  # bool 不是有效数量
    ]
    assert desktop.category_net_totals(rows) == {"ore": 100, "flower": 0}


def test_empty_rows_returns_zero_totals() -> None:
    assert desktop.category_net_totals([]) == {"ore": 0, "flower": 0}


def test_format_category_summary_uses_thousands_separator_and_sign() -> None:
    assert desktop.format_category_summary({"ore": 1000, "flower": 2000}) == "[花] + 2,000 - [矿] + 1,000"
    assert desktop.format_category_summary({"ore": -500, "flower": 1200000}) == "[花] + 1,200,000 - [矿] -500"
    assert desktop.format_category_summary({"ore": 0, "flower": 0}) == "[花] 0 - [矿] 0"


def test_summary_splits_by_material_id_not_display_name() -> None:
    # 即便显示名被改（如「矿石A」），只要 material_id 在矿集合内就仍归矿。
    rows = [_changed("黑晶琉璃", 70), _changed("某改名花", 30)]
    assert desktop.format_category_summary(desktop.category_net_totals(rows)) == "[花] + 30 - [矿] + 70"


def test_category_summary_parts_color_by_direction() -> None:
    # 花增加绿、矿减少红；分隔符中性；三段文本拼起来等于整串汇总。
    parts = desktop.category_summary_parts({"flower": 2000, "ore": -500})
    assert parts == [
        ("[花] + 2,000", desktop.COLOR_INCREASE),
        ("  -  ", desktop.COLOR_MUTED),
        ("[矿] -500", desktop.COLOR_DECREASE),
    ]
    # 分隔符为了 UI 间距用了双空格，忽略空白后应与整串汇总一致。
    joined = "".join(text for text, _ in parts)
    assert joined.split() == desktop.format_category_summary(
        {"flower": 2000, "ore": -500}
    ).split()


def test_category_summary_parts_zero_is_neutral() -> None:
    parts = desktop.category_summary_parts({"flower": 0, "ore": 0})
    assert parts[0][1] == desktop.COLOR_MUTED
    assert parts[2][1] == desktop.COLOR_MUTED
