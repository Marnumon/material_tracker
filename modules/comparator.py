"""差值计算模块。

职责：
- 输入“采集前”和“采集后”两个快照。
- 计算每种材料的增量，汇总总增量。
- 只保留 delta != 0 的材料，按 delta 降序排列。
"""

from typing import Any, Dict, List


def compare(before: Dict[str, int], after: Dict[str, int]) -> Dict[str, Any]:
    """比较前后快照，返回每种材料与总量增量。

    Args:
        before: 采集前快照，{"材料名": 数量}。
        after:  采集后快照，{"材料名": 数量}。

    Returns:
        {
            "details": [
                {"name": "铁矿石", "before": 152, "after": 200, "delta": 48},
                ...
            ],
            "total_delta": 156,
        }

    边界处理：
        - before 有、after 没有 -> delta 为负（材料减少/消失）。
        - before 没有、after 有 -> 视为新增，before 记 0。
        - 两边都没有的材料不出现。
    """
    # TODO(阶段3): 实现差值计算
    raise NotImplementedError("阶段3 实现")