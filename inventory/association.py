"""阶段 4：跨截图堆叠格关联。

输入是每个截图里已经识别好的卡片观察（身份 + 数量结果），
输出是跨帧去重后的堆叠格列表 LinkedStack。

核心原则：
- 帧间行偏移必须由数据估计（用两帧里 ok 的字段一致性投票），绝不写死。
- 同一堆叠格在多帧重复出现时只保留一份，数量不累加。
- 残缺观察（检测框明显小于同帧基准）不参与投票；有完整帧证据时自动消解，
  没有完整帧证据时仍保留原状态与原因，不猜测、不强行合并。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from models.schema import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    IdentityResult,
    QuantityResult,
)

# 行偏移搜索范围：截图滚动通常只跨几行，限制范围避免偶然一致。
_DEFAULT_MAX_OFFSET = 12
# 接受偏移所需的最小一致投票数：低于此值认为两帧无可关联证据。
_DEFAULT_MIN_VOTES = 3


@dataclass
class CellObservation:
    """一张截图里、某一网格单元的一次卡片观察。"""

    row: int
    col: int
    identity: IdentityResult
    quantity: QuantityResult
    observation_id: str = ""
    screenshot_path: str = ""
    status: str = STATUS_OK
    failure_reason: str = ""
    truncated: bool = False  # 检测框尺寸异常，疑似被 UI 遮挡/截断
    truncation_reason: str = ""


@dataclass
class FrameCells:
    """一张截图的全部卡片观察。"""

    frame_id: str
    cells: list[CellObservation] = field(default_factory=list)
    # 截图是否本身就是紧贴材料网格的局部裁剪（网格区域几乎铺满整张图）。
    # 全屏截图有周围场景/UI，不会满足该条件。
    partial_crop: bool = False


@dataclass
class LinkedStack:
    """跨帧关联后的一个堆叠格（同一物理格的多帧观察合并结果）。"""

    stack_id: str
    row: int
    col: int
    identity: IdentityResult
    quantity: QuantityResult
    source_frames: list[str] = field(default_factory=list)
    observation_ids: list[str] = field(default_factory=list)
    link_status: str = STATUS_OK
    link_confidence: float = 0.0
    failure_reason: str = ""
    resolution_note: str = ""  # 残缺观察被完整帧证据取代的说明


def _vote(a: FrameCells, b: FrameCells, offset: int) -> int:
    """给定 b.row + offset == a.row 的假设，统计两帧字段一致的证据数。

    身份和数量各算一票，但只统计双方都是 ok 的字段——
    待复核/失败字段不参与投票，避免猜测值制造虚假的偏移证据。
    """
    map_a = {(c.row, c.col): c for c in a.cells}
    votes = 0
    for cell in b.cells:
        if cell.truncated:
            continue
        counterpart = map_a.get((cell.row + offset, cell.col))
        if counterpart is None or counterpart.truncated:
            continue
        if (
            cell.identity.status == STATUS_OK
            and counterpart.identity.status == STATUS_OK
            and cell.identity.material_id == counterpart.identity.material_id
        ):
            votes += 1
        if (
            cell.quantity.status == STATUS_OK
            and counterpart.quantity.status == STATUS_OK
            and cell.quantity.quantity == counterpart.quantity.quantity
        ):
            votes += 1
    return votes


def estimate_row_offset(
    reference: FrameCells,
    candidate: FrameCells,
    max_offset: int = _DEFAULT_MAX_OFFSET,
    min_votes: int = _DEFAULT_MIN_VOTES,
) -> int | None:
    """估计 candidate 相对 reference 的行偏移 d，使 candidate.row + d == reference.row。

    返回 None 表示没有足够证据关联（两帧可能是不同的采集轮次或内容）。
    """
    best_offset, best_votes = None, 0
    for offset in range(-max_offset, max_offset + 1):
        votes = _vote(reference, candidate, offset)
        if votes > best_votes:
            best_offset, best_votes = offset, votes
    if best_offset is None or best_votes < min_votes:
        return None
    return best_offset


def _trusted_ok(results, observations: list[CellObservation]):
    """取可用于合并的 ok 结果：完整帧优先，没有完整帧时才用残缺帧。

    残缺观察识别出的值可能只是完整值的一部分（例如末尾数字被 UI 箭头挡住）。
    只要同一格存在未被标记为残缺的 ok 结果，就不让残缺值参与投票或合并。
    """
    ok_pairs = [
        (result, observation)
        for result, observation in zip(results, observations)
        if result.status == STATUS_OK
    ]
    trusted = [
        (result, observation)
        for result, observation in ok_pairs
        if not observation.truncated
    ]
    return trusted if trusted else ok_pairs


def _merge_identity(
    results: list[IdentityResult], observations: list[CellObservation]
) -> tuple[IdentityResult, bool]:
    """合并同一格的多帧身份。返回（合并结果，是否冲突）。"""
    ok_pairs = _trusted_ok(results, observations)
    ok = [result for result, _ in ok_pairs]
    if not ok:
        # 没有任何成功的识别：保留最优先的状态与原因。
        pick = next((r for r in results if r.status == STATUS_NEEDS_REVIEW), results[0])
        return pick, False
    ids = {r.material_id for r in ok}
    if len(ids) == 1 and None not in ids:
        return IdentityResult(
            material_id=next(iter(ids)),
            confidence=max(r.confidence for r in ok),
            status=STATUS_OK,
        ), False
    # 多帧给出不同身份 -> 冲突，不猜测。
    return IdentityResult(
        confidence=min(r.confidence for r in ok),
        status=STATUS_NEEDS_REVIEW,
        failure_reason=f"跨帧身份不一致：{sorted(str(x) for x in ids)}",
    ), True


def _merge_quantity(
    results: list[QuantityResult], observations: list[CellObservation]
) -> tuple[QuantityResult, bool]:
    """合并同一格的多帧数量。返回（合并结果，是否冲突）。"""
    ok_pairs = _trusted_ok(results, observations)
    ok = [result for result, _ in ok_pairs]
    if not ok:
        pick = next((r for r in results if r.status == STATUS_NEEDS_REVIEW), results[0])
        return pick, False
    values = {r.quantity for r in ok}
    if len(values) == 1 and None not in values:
        return QuantityResult(
            quantity=next(iter(values)),
            raw_text=next((r.raw_text for r in ok if r.raw_text), ""),
            confidence=max(r.confidence for r in ok),
            status=STATUS_OK,
        ), False
    return QuantityResult(
        confidence=min(r.confidence for r in ok),
        status=STATUS_NEEDS_REVIEW,
        failure_reason=f"跨帧数量不一致：{sorted(str(x) for x in values)}",
    ), True


def _resolution_note(members: list[tuple[str, CellObservation]]) -> str:
    """说明哪些残缺观察被完整帧证据取代。"""
    if len(members) < 2:
        return ""
    has_full_identity = any(
        not cell.truncated and cell.identity.status == STATUS_OK
        for _, cell in members
    )
    has_full_quantity = any(
        not cell.truncated and cell.quantity.status == STATUS_OK
        for _, cell in members
    )
    notes: list[str] = []
    for frame_id, cell in members:
        if not cell.truncated:
            continue
        fields: list[str] = []
        if has_full_identity and cell.identity.status == STATUS_OK:
            fields.append("身份")
        if has_full_quantity and cell.quantity.status == STATUS_OK:
            fields.append("数量")
        if not fields:
            continue
        reason = cell.truncation_reason or "尺寸异常"
        notes.append(
            f"{frame_id} 残缺观察（{reason}）的{'/'.join(fields)}已由完整帧证据取代"
        )
    return "；".join(notes)


def associate(
    frames: list[FrameCells],
    max_offset: int = _DEFAULT_MAX_OFFSET,
    min_votes: int = _DEFAULT_MIN_VOTES,
    allow_disjoint: bool = False,
) -> tuple[list[LinkedStack], list[int | None]]:
    """把多帧观察关联成去重后的堆叠格列表。

    frames[0] 作为参考帧，其余帧各自估计相对它的行偏移；偏移证据不足的帧
    被跳过（其观察不进入快照），并返回 None 供调用方标记完整性。

    allow_disjoint=True 时（局部裁剪截图，多张图可能分别只拍上下不重叠的
    几行）：若某帧与已纳入帧没有任何共同采集物（不存在需要去重的重叠格），
    不强行决定它相对参考帧的真实行号，而是把它作为独立数据块追加到已占用
    行之后，保留全部观察且避免行号冲突；一旦存在共同材料却凑不够偏移票数，
    仍返回 None 标为未解析，不猜测对齐。

    Returns:
        (堆叠格列表, 每帧相对参考帧的偏移列表)；参考帧偏移为 0。
    """
    if not frames:
        return [], []

    reference = frames[0]
    offsets: list[int | None] = [0]
    occupied_rows = {cell.row for cell in reference.cells}
    accepted_ids = {
        cell.identity.material_id
        for cell in reference.cells
        if cell.identity.status == STATUS_OK and cell.identity.material_id
    }
    for frame in frames[1:]:
        offset = estimate_row_offset(reference, frame, max_offset, min_votes)
        frame_ids = {
            cell.identity.material_id
            for cell in frame.cells
            if cell.identity.status == STATUS_OK and cell.identity.material_id
        }
        if (
            offset is None
            and allow_disjoint
            and frame.cells
            and not (frame_ids & accepted_ids)
        ):
            next_row = max(occupied_rows) + 1 if occupied_rows else 0
            offset = next_row - min(cell.row for cell in frame.cells)
        offsets.append(offset)
        if offset is not None:
            occupied_rows.update(cell.row + offset for cell in frame.cells)
            accepted_ids.update(frame_ids)

    # 用参考帧坐标系汇总：键为 (row, col)，值为该格各帧观察。
    grouped: dict[tuple[int, int], list[tuple[str, CellObservation]]] = defaultdict(list)
    for cell in reference.cells:
        grouped[(cell.row, cell.col)].append((reference.frame_id, cell))
    for frame, offset in zip(frames[1:], offsets[1:]):
        if offset is None:
            continue
        for cell in frame.cells:
            grouped[(cell.row + offset, cell.col)].append((frame.frame_id, cell))

    stacks: list[LinkedStack] = []
    for (row, col), members in sorted(grouped.items()):
        cells = [cell for _, cell in members]
        identities = [cell.identity for cell in cells]
        quantities = [cell.quantity for cell in cells]
        identity, id_conflict = _merge_identity(identities, cells)
        quantity, qty_conflict = _merge_quantity(quantities, cells)

        reasons: list[str] = []
        if id_conflict:
            reasons.append(identity.failure_reason)
        if qty_conflict:
            reasons.append(quantity.failure_reason)
        # 单帧观察没有跨帧证据；多帧观察的置信度取合并后字段的最小值。
        link_confidence = (
            0.0 if len(members) == 1 else round(min(identity.confidence, quantity.confidence), 4)
        )
        link_status = (
            STATUS_NEEDS_REVIEW if (id_conflict or qty_conflict) else STATUS_OK
        )

        source_frames = []
        for frame_id, _ in members:
            if frame_id not in source_frames:
                source_frames.append(frame_id)

        stacks.append(
            LinkedStack(
                stack_id=f"stack-r{row:03d}-c{col:03d}",
                row=row,
                col=col,
                identity=identity,
                quantity=quantity,
                source_frames=source_frames,
                observation_ids=[
                    cell.observation_id for _, cell in members if cell.observation_id
                ],
                link_status=link_status,
                link_confidence=link_confidence,
                failure_reason="；".join(reasons),
                resolution_note=_resolution_note(members),
            )
        )
    return stacks, offsets
