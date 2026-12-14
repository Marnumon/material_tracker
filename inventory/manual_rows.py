"""用户手动加入材料列表的材料 ID 记录。

只影响展示：这些材料本来就在快照里、但因前后数量相同没有进入 comparison，
用户补录后仅把它们显示到材料列表，不修改数量、不生成修正、不碰原始证据。
文件与快照/comparison 同放在任务 analysis 目录，便于按任务归档。
"""

from __future__ import annotations

import os
from typing import Iterable

from models.schema import SCHEMA_VERSION
from modules import storage

MANUAL_ROWS_FILENAME = "manual_rows.json"
KIND_MANUAL_ROWS = "manual_rows"


def manual_rows_path(analysis_dir: str) -> str:
    return os.path.join(analysis_dir, MANUAL_ROWS_FILENAME)


def load_manual_rows(analysis_dir: str) -> set[str]:
    """读取手动加入的材料 ID 集合；文件缺失/损坏时返回空集合。"""
    data = storage.load_json(manual_rows_path(analysis_dir))
    if not isinstance(data, dict):
        return set()
    payload = data.get("payload")
    if not isinstance(payload, dict):
        return set()
    items = payload.get("material_ids", [])
    if not isinstance(items, list):
        return set()
    return {str(item) for item in items if item}


def save_manual_rows(task_id: str, analysis_dir: str, material_ids: Iterable[str]) -> bool:
    """原子写入手动加入的材料 ID 集合，返回是否成功。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_MANUAL_ROWS,
        "payload": {
            "task_id": task_id,
            "material_ids": sorted({str(item) for item in material_ids if item}),
        },
    }
    return storage.save_raw(payload, manual_rows_path(analysis_dir))
