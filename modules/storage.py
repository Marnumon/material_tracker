"""JSON 存储模块。

职责：
- 保存/加载库存快照与差值结果，统一加 schema_version 封装。
- 写文件用 UTF-8 + ensure_ascii=False，保证中文材料名可读。
- 文件损坏或缺失时返回空结构，不抛异常到调用方。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict

from models.schema import SCHEMA_VERSION, envelope

SNAPSHOT_KIND = "snapshot"
RESULT_KIND = "comparison_result"


def _write_json(payload: Dict[str, Any], path: str) -> bool:
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return True
    except (OSError, TypeError, ValueError) as exc:
        print(f"[storage] 写入失败：{path}（{exc}）")
        return False


def _read_json(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        print(f"[storage] 读取失败：{path}（{exc}）")
        return {}


def save_snapshot(snapshot: Any, path: str) -> bool:
    """保存 InventorySnapshot（或等价 dataclass），自动加 schema 封装。"""
    return _write_json(envelope(SNAPSHOT_KIND, snapshot), path)


def load_snapshot(path: str) -> Dict[str, Any]:
    """读取快照文件，返回带 schema_version 的字典；失败返回空 dict。"""
    return _read_json(path)


def save_result(result: Any, path: str) -> bool:
    """保存 ComparisonResult（或等价 dataclass），自动加 schema 封装。"""
    return _write_json(envelope(RESULT_KIND, result), path)


def load_result(path: str) -> Dict[str, Any]:
    """读取差值结果文件，返回带 schema_version 的字典；失败返回空 dict。"""
    return _read_json(path)


def load_json(path: str) -> Dict[str, Any]:
    """通用 JSON 读取（用于 manifest 等非快照文件）；失败返回空 dict。"""
    return _read_json(path)


def save_raw(payload: Dict[str, Any], path: str) -> bool:
    """保存已经封装好的字典，不重复加 envelope（用于测试与迁移）。"""
    return _write_json(payload, path)


def check_schema(payload: Dict[str, Any]) -> bool:
    """校验字典是否带当前 schema_version，防止旧数据误读。"""
    return payload.get("schema_version") == SCHEMA_VERSION
