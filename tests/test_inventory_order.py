"""背包顺序测试：只测展示排序，不涉及识别与落盘数据。"""

from __future__ import annotations

from inventory import inventory_order


def test_inventory_order_matches_backpack() -> None:
    assert inventory_order.INVENTORY_ORDER[:5] == (
        "向阳花", "喵喵草", "蓝掌", "睡铃", "天使草",
    )
    assert inventory_order.INVENTORY_ORDER[-4:] == (
        "黑晶琉璃", "黄石榴石", "蓝晶碧玺", "紫莲刚玉",
    )
    assert len(inventory_order.INVENTORY_ORDER) == 41
    assert len(set(inventory_order.INVENTORY_ORDER)) == 41


def test_sort_key_unknown_ids_go_last() -> None:
    known = [inventory_order.sort_key(mid) for mid in ("向阳花", "喵喵草", "伞伞菌", "紫莲刚玉")]
    assert known == sorted(known)

    unknown = inventory_order.sort_key("未知材料")
    assert unknown[0] == len(inventory_order.INVENTORY_ORDER)
    assert unknown > inventory_order.sort_key("紫莲刚玉")
    assert inventory_order.sort_key("aaa") < inventory_order.sort_key("zzz")  # 名单外按 id 字典序


def test_sort_rows_sorts_in_place_by_material_id() -> None:
    rows = [
        {"material_id": "紫莲刚玉", "delta": 1},
        {"material_id": "星霜花", "delta": 999},
        {"material_id": "向阳花", "delta": -3},
        {"material_id": "喵喵草", "delta": 2},
    ]
    result = inventory_order.sort_rows(rows)
    assert result is rows
    assert [row["material_id"] for row in result] == [
        "向阳花", "喵喵草", "星霜花", "紫莲刚玉",
    ]
