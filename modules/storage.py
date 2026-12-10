"""JSON 读写模块。

职责：
- 保存/加载快照（采集前、采集后）。
- 保存/加载差值结果。
- 所有文件放在 data/ 目录下，文件名带时间戳。
"""

from typing import Any, Dict


def save_snapshot(snapshot: Dict[str, Any], path: str) -> bool:
    """将一次快照写入 JSON 文件。

    Args:
        snapshot: 快照对象，形如
            {"timestamp": "2026-12-10T15:30:00", "materials": {"铁矿石": 152}}。
        path: 目标 JSON 路径。

    Returns:
        成功返回 True，失败返回 False。
    """
    # TODO(阶段3): json.dump（ensure_ascii=False, indent=2）
    raise NotImplementedError("阶段3 实现")


def load_snapshot(path: str) -> Dict[str, Any]:
    """从 JSON 文件读取快照。

    Args:
        path: JSON 路径。

    Returns:
        快照字典；文件不存在或解析失败时返回空 dict。
    """
    # TODO(阶段3): json.load
    raise NotImplementedError("阶段3 实现")


def save_result(result: Dict[str, Any], path: str) -> bool:
    """保存差值结果到 JSON 文件。

    Args:
        result: comparator.compare() 的返回值。
        path: 目标 JSON 路径。

    Returns:
        成功返回 True，失败返回 False。
    """
    # TODO(阶段3): json.dump
    raise NotImplementedError("阶段3 实现")