"""阶段 2：卡片检测的单元测试。

使用合成网格图，验证算法不依赖任何真实截图坐标或固定卡片尺寸。
"""

import cv2
import numpy as np

from recognition import detect_backpack_region, detect_cards, detect_grid_lines
from recognition.card_detector import STATUS_EMPTY, STATUS_NEEDS_REVIEW, STATUS_OK


def _synthetic_grid(
    width: int,
    height: int,
    pitch: int,
    card_w: int,
    card_h: int,
    offset_x: int,
    offset_y: int,
    skip: set[tuple[int, int]] | None = None,
) -> tuple[np.ndarray, list[tuple[int, int, int, int]]]:
    """生成规则卡片网格，返回图像与真实卡片框。"""
    skip = skip or set()
    img = np.full((height, width, 3), 25, dtype=np.uint8)
    boxes: list[tuple[int, int, int, int]] = []
    row = 0
    y = offset_y
    while y + card_h < height:
        col = 0
        x = offset_x
        while x + card_w < width:
            if (row, col) not in skip:
                cv2.rectangle(img, (x, y), (x + card_w, y + card_h), (225, 225, 225), -1)
                cv2.rectangle(img, (x + 8, y + 8), (x + card_w - 8, y + card_h - 8), (110, 110, 110), 2)
                cv2.line(img, (x + 8, y + card_h - 16), (x + card_w - 8, y + card_h - 16), (30, 30, 30), 3)
                boxes.append((x, y, x + card_w, y + card_h))
            col += 1
            x += pitch
        row += 1
        y += pitch
    return img, boxes


def test_period_is_derived_from_image_not_hardcoded() -> None:
    img, _ = _synthetic_grid(720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50)
    grid = detect_grid_lines(img)

    assert abs(grid.x_period - 120) <= 3
    assert abs(grid.y_period - 120) <= 3
    assert len(grid.x_lines) >= 5
    assert len(grid.y_lines) >= 4


def test_period_follows_different_scale() -> None:
    img, _ = _synthetic_grid(960, 800, pitch=160, card_w=128, card_h=112, offset_x=80, offset_y=70)
    grid = detect_grid_lines(img)

    assert abs(grid.x_period - 160) <= 4
    assert abs(grid.y_period - 160) <= 4


def test_detected_cards_match_synthetic_boxes() -> None:
    img, boxes = _synthetic_grid(720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50)
    candidates = [c for c in detect_cards(img) if c.status == STATUS_OK]

    assert len(candidates) >= 12
    for candidate in candidates:
        x1, y1, x2, y2 = candidate.bbox
        assert any(
            abs(x1 - bx1) <= 14
            and abs(y1 - by1) <= 14
            and abs(x2 - bx2) <= 14
            and abs(y2 - by2) <= 14
            for bx1, by1, bx2, by2 in boxes
        ), candidate.bbox


def test_empty_cell_is_not_treated_as_recognition_failure() -> None:
    img, _ = _synthetic_grid(
        720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50, skip={(1, 1)}
    )
    candidates = detect_cards(img)

    assert any(c.status == STATUS_EMPTY for c in candidates)
    assert all(c.failure_reason != "" for c in candidates if c.status == STATUS_EMPTY)


def test_backpack_region_excludes_sparse_panel_columns() -> None:
    img, _ = _synthetic_grid(900, 600, pitch=150, card_w=100, card_h=90, offset_x=50, offset_y=50)
    # 右侧详情面板只放一张卡片，密度远低于背包区
    cv2.rectangle(img, (760, 50), (850, 140), (225, 225, 225), -1)
    region = detect_backpack_region(img)

    assert region is not None
    assert region.bbox[0] <= 80
    assert region.bbox[2] < 900
    assert region.bbox[2] - region.bbox[0] > 300

    filtered = detect_cards(img, region=region)
    assert all(c.col <= region.col_range[1] for c in filtered)


def test_partial_card_is_flagged_needs_review() -> None:
    img, _ = _synthetic_grid(720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50)
    cv2.rectangle(img, (180, -20), (276, 40), (225, 225, 225), -1)
    candidates = detect_cards(img)

    assert any(c.status in (STATUS_NEEDS_REVIEW, STATUS_EMPTY) and not c.complete for c in candidates)
