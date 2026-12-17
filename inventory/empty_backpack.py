"""采集轮次「背包为空」显式声明。

用户在截图区点击「背包为空」声明某一轮背包确实为空，替代旧的
「按有无截图自动推断空背包」——只有用户明确声明时，比较器才把另一侧
材料按 0 计算采集量 / 消耗量；没有声明时，缺失侧仍按「缺失不等于 0」
走 unmatched，绝不自动归零。

声明与截图互斥：该轮一旦成功提交截图，声明自动清除；把截图删光后
声明状态回到未声明，按钮恢复可点。

声明落盘在轮次目录下的 empty_backpack.json（与截图同生命周期，删任务
即随之删除），analyze 子进程据此把该轮标记为 empty_round。
"""

from __future__ import annotations

import json
import os
from typing import Any

from inventory import task

FLAG_NAME = "empty_backpack.json"


def flag_path(task_id: str, phase: str) -> str:
    """声明文件路径；phase 合法性由 task.round_directory 校验。"""
    return os.path.join(task.round_directory(task_id, phase), FLAG_NAME)


def is_declared(task_id: str, phase: str) -> bool:
    """该轮是否被用户声明为空背包；文件缺失/损坏一律视为未声明。"""
    path = flag_path(task_id, phase)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("declared"))


def declare(task_id: str, phase: str) -> bool:
    """写入空背包声明；返回是否成功。"""
    directory = task.round_directory(task_id, phase)
    try:
        os.makedirs(directory, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": 1,
            "task_id": task_id,
            "phase": phase,
            "declared": True,
        }
        with open(os.path.join(directory, FLAG_NAME), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return True
    except OSError as exc:
        print(f"[empty_backpack] 写入声明失败：{exc}")
        return False


def clear(task_id: str, phase: str) -> bool:
    """清除声明；文件本就不存在也视为成功。"""
    path = flag_path(task_id, phase)
    if not os.path.isfile(path):
        return True
    try:
        os.remove(path)
        return True
    except OSError as exc:
        print(f"[empty_backpack] 清除声明失败：{exc}")
        return False
