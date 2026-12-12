"""阶段 4：从关联后的堆叠格构建库存快照。

按 material_id 汇总数量与堆叠格数。只有身份与数量都成功的堆叠格才计入
汇总；任何失败 / 待复核格都保留下来并影响快照完整性，绝不猜测数值。
"""

from __future__ import annotations

from models.schema import (
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_NOT_MATERIAL,
    STATUS_OK,
    InventorySnapshot,
    MaterialTotal,
)
from inventory.association import LinkedStack

_COMPLETE = "complete"
_INCOMPLETE = "incomplete"
_NEEDS_REVIEW = "needs_review"


def build_snapshot(
    task_id: str,
    phase: str,
    stacks: list[LinkedStack],
    unresolved_frame_count: int = 0,
) -> InventorySnapshot:
    """把堆叠格列表汇总成快照。

    Args:
        task_id: 任务标识。
        phase: before / after。
        stacks: 关联后的堆叠格。
        unresolved_frame_count: 因偏移证据不足未能关联的帧数，计入完整性。

    Returns:
        InventorySnapshot。completeness 反映是否存在未解析数据。
    """
    materials: dict[str, MaterialTotal] = {}
    observation_ids: list[str] = []
    problems: list[str] = []
    resolution_notes: list[str] = []
    has_failed = False
    has_review = False
    ignored = 0

    for stack in stacks:
        observation_ids.extend(stack.observation_ids)
        if stack.resolution_note:
            resolution_notes.append(f"{stack.stack_id} {stack.resolution_note}")

        # templates/ 已覆盖全部采集物：非采集物（药瓶等）本就不该统计，
        # 不计入 totals、也不把快照标成 incomplete。
        if stack.identity.status == STATUS_NOT_MATERIAL:
            ignored += 1
            continue

        if stack.link_status != STATUS_OK:
            has_review = True
            problems.append(f"{stack.stack_id} 跨帧关联待复核：{stack.failure_reason}")
        if stack.identity.status == STATUS_FAILED or stack.quantity.status == STATUS_FAILED:
            has_failed = True
            problems.append(f"{stack.stack_id} 识别失败（身份或数量）")
        elif (
            stack.identity.status == STATUS_NEEDS_REVIEW
            or stack.quantity.status == STATUS_NEEDS_REVIEW
        ):
            has_review = True
            problems.append(f"{stack.stack_id} 识别待复核")

        # 只有身份与数量都成功才计入汇总，避免猜测值污染库存总量。
        if (
            stack.identity.status == STATUS_OK
            and stack.quantity.status == STATUS_OK
            and stack.identity.material_id
            and stack.quantity.quantity is not None
        ):
            material_id = stack.identity.material_id
            total = materials.setdefault(
                material_id,
                MaterialTotal(material_id=material_id, quantity=0, stack_count=0),
            )
            total.quantity += stack.quantity.quantity
            total.stack_count += 1

    if unresolved_frame_count > 0:
        has_failed = True
        problems.append(f"{unresolved_frame_count} 帧无法与其他帧关联")

    if has_failed:
        completeness = _INCOMPLETE
    elif has_review:
        completeness = _NEEDS_REVIEW
    else:
        completeness = _COMPLETE

    return InventorySnapshot(
        task_id=task_id,
        phase=phase,
        materials=dict(sorted(materials.items())),
        completeness=completeness,
        observation_ids=observation_ids,
        ignored_stack_count=ignored,
        failure_reason="；".join(problems),
        resolution_notes=resolution_notes,
    )
