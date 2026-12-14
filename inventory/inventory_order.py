"""展示层材料排序：按游戏背包默认顺序排列材料列表。

用户核对材料时习惯按背包里的顺序从上到下扫一遍，因此看板不再按变化量
大小排序。这里只提供展示顺序，不参与识别、比较、统计，也不改动任何落盘证据。

名单外的 material_id（例如历史数据里的旧材料）统一排在末尾，并按 id
字典序排列，避免顺序在多次加载之间抖动。
"""

from __future__ import annotations

from typing import Any

INVENTORY_ORDER: tuple[str, ...] = (
    "向阳花",
    "喵喵草",
    "蓝掌",
    "睡铃",
    "天使草",
    "石耳",
    "伞伞菌",
    "蜜黄菌",
    "喷气菇",
    "凤眼莲",
    "幽幽草",
    "星霜花",
    "雪菇",
    "骨片",
    "花星角",
    "荧光兰",
    "大嘴花",
    "流星兰",
    "紫晶菇",
    "海桑花",
    "恶魔雪茄",
    "火焰花",
    "藻羽花",
    "彩玉花",
    "象牙花",
    "风卷草",
    "海珊瑚",
    "海神花",
    "幽幽鬼火",
    "紫雀花",
    "洋红珊瑚",
    "杏黄贝",
    "短木莲",
    "结晶花",
    "紫绒花",
    "魔菇",
    "蝠蝶兰",
    "黑晶琉璃",
    "黄石榴石",
    "蓝晶碧玺",
    "紫莲刚玉",
)

_ORDER_INDEX = {material_id: index for index, material_id in enumerate(INVENTORY_ORDER)}
_UNKNOWN_RANK = len(INVENTORY_ORDER)


def sort_key(material_id: Any) -> tuple[int, str]:
    """排序键：先按背包顺序，名单外材料按 material_id 排在末尾。"""
    key = str(material_id)
    return _ORDER_INDEX.get(key, _UNKNOWN_RANK), key


def sort_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按背包顺序原地排序带 material_id 的行列表，并返回同一列表。"""
    rows.sort(key=lambda row: sort_key(row.get("material_id", "")))
    return rows
