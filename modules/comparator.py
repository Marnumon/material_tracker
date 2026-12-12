"""阶段 4：前后库存快照差值计算。

职责：
- 比较 BEFORE / AFTER 两个库存快照，计算每种材料的数量变化。
- 增加、减少、净变化分开呈现；只输出 delta != 0 的材料。
- 保留快照的完整性状态；快照不完整时在结果里标记，不把缺口当成 0。
"""

from __future__ import annotations

from models.schema import (
    ComparisonResult,
    Difference,
    InventorySnapshot,
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
)


def _quantity_map(snapshot: InventorySnapshot) -> dict[str, int]:
    if not snapshot or snapshot.completeness == "incomplete":
        return {}
    return {
        material_id: total.quantity
        for material_id, total in snapshot.materials.items()
    }


def compare_snapshots(
    before: InventorySnapshot,
    after: InventorySnapshot,
    task_id: str | None = None,
) -> ComparisonResult:
    """比较两个快照，返回分增/减/净的结果。

    完整性为 incomplete 的快照整体不参与差值——缺口不能被当成 0，
    否则会伪造出材料「减少」的错误结论。needs_review 的快照仍参与比较，
    但结果状态标为 needs_review 提醒人工复核。
    """
    result = ComparisonResult(task_id=task_id or before.task_id)
    before_ok = before is not None and before.completeness != "incomplete"
    after_ok = after is not None and after.completeness != "incomplete"

    if not before_ok or not after_ok:
        result.completeness = "incomplete"
        result.failure_reason = "快照不完整，未计算差值（缺口不能当作 0）"
        return result

    before_map = _quantity_map(before)
    after_map = _quantity_map(after)
    review = (
        before.completeness == "needs_review"
        or after.completeness == "needs_review"
    )
    status = STATUS_NEEDS_REVIEW if review else STATUS_OK

    for material_id in sorted(set(before_map) | set(after_map)):
        b = before_map.get(material_id, 0)
        a = after_map.get(material_id, 0)
        delta = a - b
        if delta == 0:
            continue
        diff = Difference(
            material_id=material_id,
            before=b,
            after=a,
            delta=delta,
            status=status,
        )
        result.net.append(diff)
        if delta > 0:
            result.increased.append(diff)
        else:
            result.decreased.append(diff)

    # 三个列表都按绝对幅度降序，方便阅读且结果确定。
    by_magnitude = lambda d: (-abs(d.delta), d.material_id)
    result.net.sort(key=by_magnitude)
    result.increased.sort(key=by_magnitude)
    result.decreased.sort(key=by_magnitude)
    result.completeness = "needs_review" if review else "complete"
    if review:
        result.failure_reason = "快照含待复核项，差值需人工复核"
    return result


def compare(before: dict[str, int], after: dict[str, int]) -> dict:
    """兼容旧接口的字典差值计算：{"details": [...], "total_delta": n}。"""
    details = []
    for name in sorted(set(before) | set(after)):
        b = before.get(name, 0)
        a = after.get(name, 0)
        delta = a - b
        if delta != 0:
            details.append({"name": name, "before": b, "after": a, "delta": delta})
    details.sort(key=lambda item: abs(item["delta"]), reverse=True)
    return {"details": details, "total_delta": sum(d["delta"] for d in details)}
