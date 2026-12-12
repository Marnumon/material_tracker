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
    SEVERITY_HIGH,
    SEVERITY_LOW,
    SEVERITY_MEDIUM,
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    UnmatchedMaterial,
)

# 快照完整性取值（InventorySnapshot.completeness 用字符串，不用 STATUS_*）。
_COMPLETE = "complete"
# 数量低于该值的无法比较项影响可忽略，标低醒目级别。
_LOW_QUANTITY_MAX = 100
# 数量突变校验：双边都存在的材料，若前后倍数 >= 该阈值且基数足够大，
# 则视为疑似 OCR 误读（如末位多读一位导致的 3~4 倍放大），标待复核。
# 真实采集增长在三个真实任务里最高仅 1.34 倍，2.0 留足裕度。
_JUMP_RATIO = 2.0
# 基数下限：小额数量翻倍（如 3->9）是正常波动，不值得标待复核。
_JUMP_BASE_MIN = 1000


def _severity(present_in: str, quantity: int) -> str:
    """按通用规则给无法比较项分级，不绑定任何具体材料名。

    - 数量极小：low（误判影响可忽略）。
    - 仅 BEFORE 有（AFTER 消失）：high（最易被误读为材料丢失，后果最重）。
    - 仅 AFTER 有：medium（BEFORE 漏读，数值通常连续，风险次之一）。
    """
    if quantity < _LOW_QUANTITY_MAX:
        return SEVERITY_LOW
    return SEVERITY_HIGH if present_in == "before" else SEVERITY_MEDIUM


def _jump_reason(b: int, a: int) -> str:
    """前后数量突变时返回复核原因，否则返回空串。

    只处理双边都存在的材料（单边缺失归零由 unmatched 逻辑负责）。
    倍数按 max/min 计算，增长和骤减都覆盖；基数取较小值，避免小额翻倍误报。
    """
    low = min(b, a)
    high = max(b, a)
    if low < _JUMP_BASE_MIN or low <= 0:
        return ""
    if high / low < _JUMP_RATIO:
        return ""
    ratio = high / low
    direction = "放大" if a > b else "骤减"
    return (
        f"数量突变：{b} -> {a}（{direction} {ratio:.1f} 倍），"
        "疑似末位误读，待人工复核"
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
    # 单边缺失的材料是否真归零，取决于「缺失那一侧」的快照是否可信。
    # 若缺失侧含待复核格，材料消失可能是识别退化（如亮/雪背景下图标擦边被
    # 判成非采集物），把缺失当 0 会伪造出巨额减少。此时列入 unmatched 让人
    # 工复核，不计入增减；缺失侧是 complete 时才按真实 0 处理。
    before_trustworthy = before.completeness == _COMPLETE
    after_trustworthy = after.completeness == _COMPLETE

    for material_id in sorted(set(before_map) | set(after_map)):
        in_before = material_id in before_map
        in_after = material_id in after_map

        if in_before and not in_after:
            if not after_trustworthy:
                result.unmatched.append(
                    UnmatchedMaterial(
                        material_id=material_id,
                        present_in="before",
                        quantity=before_map[material_id],
                        reason=f"AFTER 快照 {after.completeness}，材料缺失可能是识别退化，未当作 0",
                        severity=_severity("before", before_map[material_id]),
                    )
                )
                continue
            b, a = before_map[material_id], 0
        elif in_after and not in_before:
            if not before_trustworthy:
                result.unmatched.append(
                    UnmatchedMaterial(
                        material_id=material_id,
                        present_in="after",
                        quantity=after_map[material_id],
                        reason=f"BEFORE 快照 {before.completeness}，材料缺失可能是识别退化，未当作 0",
                        severity=_severity("after", after_map[material_id]),
                    )
                )
                continue
            b, a = 0, after_map[material_id]
        else:
            b, a = before_map[material_id], after_map[material_id]

        delta = a - b
        if delta == 0:
            continue
        # 双边都存在时才做突变校验；单边缺失归零/新增由 unmatched 逻辑处理。
        jump_reason = ""
        if in_before and in_after:
            jump_reason = _jump_reason(b, a)
        result.net.append(
            Difference(
                material_id=material_id,
                before=b,
                after=a,
                delta=delta,
                reason=jump_reason,
            )
        )
        if delta > 0:
            result.increased.append(result.net[-1])
        else:
            result.decreased.append(result.net[-1])

    # 三个列表都按绝对幅度降序，方便阅读且结果确定。
    by_magnitude = lambda d: (-abs(d.delta), d.material_id)
    result.net.sort(key=by_magnitude)
    result.increased.sort(key=by_magnitude)
    result.decreased.sort(key=by_magnitude)

    # 待复核来自三处：快照本身含待复核项、无法可靠比较的单边材料、
    # 以及双边数量的突变（疑似 OCR 末位误读）。
    jumps = [d for d in result.net if d.reason]
    review = (
        before.completeness == "needs_review"
        or after.completeness == "needs_review"
        or bool(result.unmatched)
        or bool(jumps)
    )
    global_status = STATUS_NEEDS_REVIEW if review else STATUS_OK
    # 快照级待复核或突变项都标 needs_review；其余项在整体可信时才标 ok。
    # 突变项即使两轮都 complete 也要单独标待复核，不随大流标 ok。
    for diff in result.net:
        diff.status = (
            STATUS_NEEDS_REVIEW
            if diff.reason or global_status == STATUS_NEEDS_REVIEW
            else STATUS_OK
        )
    result.completeness = "needs_review" if review else "complete"
    reasons: list[str] = []
    if before.completeness == "needs_review" or after.completeness == "needs_review":
        reasons.append("快照含待复核项，差值需人工复核")
    if result.unmatched:
        reasons.append(
            f"{len(result.unmatched)} 种材料仅存于单轮且该轮快照不可信，"
            "未当作 0，列为无法比较"
        )
    if jumps:
        names = "、".join(d.material_id for d in jumps[:5])
        more = f" 等 {len(jumps)} 项" if len(jumps) > 5 else ""
        reasons.append(f"数量突变疑似误读：{names}{more}，数值保留待人工复核")
    result.failure_reason = "；".join(reasons)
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
