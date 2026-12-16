"""截图轮次 -> 库存快照的可复用分析链路。

链路：卡片检测 -> 身份识别 -> 数量识别 -> 跨帧关联 -> 库存快照。
本模块只做编排，不实现识别算法；所有失败/待复核状态都通过快照的
completeness 与 failure_reason 保留，不把缺口当成 0。

analyze.py（业务入口）与 experiments/verify_stage4.py（验证脚本）
共用这里的逻辑，避免两处实现漂移。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

import cv2
import numpy as np

from inventory.association import (
    CellObservation,
    FrameCells,
    FrameLayout,
    associate,
)
from inventory.snapshot import build_snapshot
from models.schema import (
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    IdentityResult,
    InventorySnapshot,
    QuantityResult,
)
from recognition.card_detector import (
    STATUS_OK as CARD_OK,
    detect_backpack_region,
    detect_cards,
    detect_grid_lines,
)
from recognition.identity import IdentityRecognizer
from recognition.quantity import QuantityRecognizer, cursor_occludes_quantity_band


@dataclass
class RoundAnalysis:
    """一轮截图的分析结果：快照 + 可展示的链路统计。"""

    snapshot: InventorySnapshot
    frame_count: int
    frame_counts: list[int]
    raw_observation_count: int
    stack_count: int
    overlap_count: int
    offsets: list[int | None]


def read_image(path: str) -> np.ndarray:
    """按路径读取图片（兼容中文路径），失败返回 None。"""
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def _median_card_width(cards: list[Any]) -> float | None:
    widths = sorted(
        float(card.bbox[2] - card.bbox[0])
        for card in cards
        if card.bbox[2] > card.bbox[0]
    )
    if not widths:
        return None
    return float(median(widths))


def _median_card_height(cards: list[Any]) -> float:
    heights = sorted(
        float(card.bbox[3] - card.bbox[1])
        for card in cards
        if card.bbox[3] > card.bbox[1]
    )
    return float(median(heights)) if heights else 0.0


def frame_from_image(
    path: str, identity: IdentityRecognizer, quantity: QuantityRecognizer
) -> FrameCells:
    """从一张截图构造 FrameCells（检测 + 身份 + 数量）。"""
    image = read_image(path)
    if image is None:
        return FrameCells(frame_id=Path(path).stem, cells=[])
    grid = detect_grid_lines(image)
    region = detect_backpack_region(image)
    height, width = image.shape[:2]
    partial_crop = False
    if region is not None:
        rx1, ry1, rx2, ry2 = region.bbox
        # 网格区域几乎铺满整张图：截图本身只裁剪了材料区域，没有全屏场景留白。
        partial_crop = (
            (rx2 - rx1) >= width * 0.85 and (ry2 - ry1) >= height * 0.85
        )
    cards = detect_cards(image, grid, region)
    ok_cards = [card for card in cards if card.status == CARD_OK]
    # 身份模板尺度以同帧卡片中位宽度为基准动态选取；一帧内卡片等宽。
    card_width = _median_card_width(ok_cards)

    raw_entries: list[tuple[Any, IdentityResult, QuantityResult, bool, bool, list[str]]] = []
    deferred_partial: list[tuple[Any, np.ndarray]] = []
    for card in cards:
        x1, y1, x2, y2 = card.bbox
        if x2 <= x1 or y2 <= y1:
            continue
        crop = image[y1:y2, x1:x2]
        if card.status != CARD_OK:
            # 图标区被界面截断、只剩数量条的残行先记下；待确认同帧真实
            # 材料列后再决定是否保留，排除左侧圆形导航图标等列外假卡。
            deferred_partial.append((card, crop))
            continue
        identity_result = identity.recognize(crop, card_width=card_width)
        quantity_result = quantity.recognize(crop)
        cursor_occluded = cursor_occludes_quantity_band(crop)
        occlusion_reasons: list[str] = []
        if card.truncated:
            occlusion_reasons.append(card.failure_reason)
        if cursor_occluded:
            occlusion_reasons.append("鼠标指针遮挡数量条，读数可能不完整")
        raw_entries.append(
            (
                card,
                identity_result,
                quantity_result,
                False,
                card.truncated or cursor_occluded,
                occlusion_reasons,
            )
        )

    # 真实材料列以同帧成功识别出采集物的列为准：某帧顶部被截的残卡可能
    # 恰好落在左侧导航栏列（例如极左上角截断卡仍被检测层判为 ok），不能
    # 因此把导航栏列当成材料列；列集合必须跨帧一致才能对齐行偏移。
    material_cols = {
        card.col
        for card, identity_result, *_ in raw_entries
        if identity_result.status == STATUS_OK
    }
    if not material_cols:
        material_cols = {card.col for card, *_ in raw_entries}
    if not material_cols:
        material_cols = {card.col for card, _ in deferred_partial}
    if not material_cols:
        return FrameCells(
            frame_id=Path(path).stem, cells=[], partial_crop=partial_crop
        )
    raw_entries = [
        entry for entry in raw_entries if entry[0].col in material_cols
    ]

    for card, crop in deferred_partial:
        if card.col not in material_cols:
            continue
        # 图标区被上/下界面截掉、只剩数量条的残行：保留为部分观察，
        # 用可见数量条作为跨帧对齐证据，身份等待完整帧覆盖，不当作
        # 已确认材料计数。
        quantity_result = quantity.recognize(crop)
        if (
            quantity_result.status != STATUS_OK
            or quantity_result.quantity is None
            or not quantity_result.raw_text.startswith("x")
        ):
            continue
        identity_result = IdentityResult(
            status=STATUS_NEEDS_REVIEW,
            failure_reason=(
                "卡片图标区被界面截断，仅数量条可见；"
                "身份需由完整帧证据覆盖或人工复核"
            ),
        )
        raw_entries.append(
            (
                card,
                identity_result,
                quantity_result,
                True,
                False,
                ["仅数量条可见（图标区被界面截断）"],
            )
        )

    if not raw_entries:
        return FrameCells(
            frame_id=Path(path).stem, cells=[], partial_crop=partial_crop
        )

    # 行列编号以真实材料列为基准对齐到 0：同布局各帧的材料列集合一致，
    # 归一后跨帧行偏移投票才能落在同一列号上。
    min_row = min(card.row for card, *_ in raw_entries)
    min_col = min(material_cols)
    columns = tuple(sorted(col - min_col for col in material_cols))
    layout = FrameLayout(
        columns=columns,
        card_width=float(card_width)
        if card_width is not None
        else float(_median_card_width([card for card, *_ in raw_entries]) or 0.0),
        card_height=_median_card_height(ok_cards)
        or _median_card_height([card for card, *_ in raw_entries]),
        col_period=float(grid.x_period) if grid is not None else 0.0,
        row_period=float(grid.y_period) if grid is not None else 0.0,
        image_width=int(width),
        image_height=int(height),
    )

    cells: list[CellObservation] = []
    for card, identity_result, quantity_result, is_partial, truncated, reasons in raw_entries:
        row = card.row - min_row
        col = card.col - min_col
        cells.append(
            CellObservation(
                row=row,
                col=col,
                identity=identity_result,
                quantity=quantity_result,
                observation_id=f"{Path(path).stem}-r{row}c{col}",
                screenshot_path=path,
                status=STATUS_OK,
                truncated=truncated,
                truncation_reason="；".join(reasons),
                partial=is_partial,
            )
        )
    return FrameCells(
        frame_id=Path(path).stem,
        cells=cells,
        partial_crop=partial_crop,
        layout=layout,
    )


def analyze_round(
    frame_paths: list[str],
    task_id: str,
    phase: str,
    identity: IdentityRecognizer | None = None,
    quantity: QuantityRecognizer | None = None,
) -> RoundAnalysis:
    """把一轮截图路径分析成库存快照。

    Args:
        frame_paths: 按编号排序的截图路径。空列表会得到 incomplete 快照。
        task_id / phase: 写入快照的标识。
        identity / quantity: 可注入的识别器（测试用），默认使用真实识别器。
    """
    templates_dir = str(Path(__file__).resolve().parents[1] / "resources" / "templates")
    recognizer_id = identity if identity is not None else IdentityRecognizer(templates_dir)
    recognizer_qty = quantity if quantity is not None else QuantityRecognizer()

    frames = [frame_from_image(path, recognizer_id, recognizer_qty) for path in frame_paths]
    # 是否允许无交集帧顺序追加由关联层按网格结构同构 + 无共同材料判定，
    # 不再依赖「局部裁剪占比」这类固定场景条件。
    stacks, offsets = associate(frames, allow_disjoint=bool(frames))
    snapshot = build_snapshot(
        task_id,
        phase,
        stacks,
        unresolved_frame_count=sum(1 for offset in offsets if offset is None),
    )
    raw_count = sum(len(frame.cells) for frame in frames)
    return RoundAnalysis(
        snapshot=snapshot,
        frame_count=len(frames),
        frame_counts=[len(frame.cells) for frame in frames],
        raw_observation_count=raw_count,
        stack_count=len(stacks),
        overlap_count=sum(1 for stack in stacks if len(stack.source_frames) > 1),
        offsets=offsets,
    )
