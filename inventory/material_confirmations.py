"""材料核对确认记录：用户显式标记哪些材料已确认。

与 corrections.json 一样属于用户操作记录，不修改原始识别证据：
- 每条确认只记 material_id，不记数量、不记识别状态；
- 改数量、删误识别、补录材料都不会自动写入确认；
- 重新分析时清空，避免旧确认套用到新一轮结果上。

文件放在任务 analysis 目录下，与快照/comparison 同处，便于按任务归档。
"""

from __future__ import annotations

import os
from typing import Iterable

from models.schema import SCHEMA_VERSION
from modules import storage

CONFIRMATIONS_FILENAME = "material_confirmations.json"
KIND_CONFIRMATIONS = "material_confirmations"


def confirmations_path(analysis_dir: str) -> str:
    return os.path.join(analysis_dir, CONFIRMATIONS_FILENAME)


def load_confirmations(analysis_dir: str) -> set[str]:
    """读取已确认的 material_id 集合；文件缺失/损坏时返回空集合。"""
    data = storage.load_json(confirmations_path(analysis_dir))
    if not isinstance(data, dict):
        return set()
    payload = data.get("payload")
    if not isinstance(payload, dict):
        return set()
    items = payload.get("confirmed_ids", [])
    if not isinstance(items, list):
        return set()
    return {str(item) for item in items if item}


def save_confirmations(task_id: str, analysis_dir: str, material_ids: Iterable[str]) -> bool:
    """原子写入确认集合，返回是否成功。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_CONFIRMATIONS,
        "payload": {
            "task_id": task_id,
            "confirmed_ids": sorted({str(item) for item in material_ids if item}),
        },
    }
    return storage.save_raw(payload, confirmations_path(analysis_dir))


def clear_confirmations(analysis_dir: str) -> bool:
    """删除确认文件（重新分析时调用）；文件不存在视为已清空。"""
    path = confirmations_path(analysis_dir)
    if not os.path.isfile(path):
        return True
    try:
        os.remove(path)
        return True
    except OSError as exc:
        print(f"[material_confirmations] 清空失败：{path}（{exc}）")
        return False
