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

import cv2
import numpy as np

from inventory.association import CellObservation, FrameCells, associate
from inventory.snapshot import build_snapshot
from models.schema import STATUS_OK, InventorySnapshot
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
    cards = [c for c in detect_cards(image, grid, region) if c.status == CARD_OK]
    cells = []
    for card in cards:
        x1, y1, x2, y2 = card.bbox
        crop = image[y1:y2, x1:x2]
        # 按帧类型裁剪模板尺度搜索：局部裁剪只搜小尺度、全屏只搜原尺度，
        # 与数量的小字号阈值一样由整帧是否局部裁剪决定。
        identity_result = identity.recognize(crop, partial_crop=partial_crop)
        # 局部裁剪截图整体缩小，数量数字需启用小字号阈值；全屏截图禁用。
        quantity_result = quantity.recognize(crop, small_glyphs=partial_crop)
        cursor_occluded = cursor_occludes_quantity_band(crop)
        occlusion_reasons: list[str] = []
        if card.truncated:
            occlusion_reasons.append(card.failure_reason)
        if cursor_occluded:
            occlusion_reasons.append("鼠标指针遮挡数量条，读数可能不完整")
        cells.append(
            CellObservation(
                row=card.row,
                col=card.col,
                identity=identity_result,
                quantity=quantity_result,
                observation_id=f"{Path(path).stem}-r{card.row}c{card.col}",
                screenshot_path=path,
                status=STATUS_OK,
                truncated=card.truncated or cursor_occluded,
                truncation_reason="；".join(occlusion_reasons),
            )
        )
    return FrameCells(
        frame_id=Path(path).stem, cells=cells, partial_crop=partial_crop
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
    # 局部裁剪截图可能多张分别只拍上下不重叠的行；全屏截图保持原有严格规则。
    allow_disjoint = bool(frames) and all(frame.partial_crop for frame in frames)
    stacks, offsets = associate(frames, allow_disjoint=allow_disjoint)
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
