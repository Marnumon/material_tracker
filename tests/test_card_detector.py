"""卡片检测的单元测试。

使用合成网格图，验证算法不依赖任何真实截图坐标或固定卡片尺寸。
"""

import cv2
import numpy as np

from recognition import detect_backpack_region, detect_cards, detect_grid_lines
from recognition.card_detector import (
    STATUS_EMPTY,
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    CardCandidate,
    _card_color_mask,
    flag_truncated_cards,
)


def _synthetic_grid(
    width: int,
    height: int,
    pitch: int,
    card_w: int,
    card_h: int,
    offset_x: int,
    offset_y: int,
    skip: set[tuple[int, int]] | None = None,
    background: tuple[int, int, int] = (25, 25, 25),
) -> tuple[np.ndarray, list[tuple[int, int, int, int]]]:
    """生成规则卡片网格，返回图像与真实卡片框。

    background 为 BGR 背景色，可模拟任意地图/光照下的背景。
    卡片本身保持浅灰（低饱和高亮），与背景颜色无关。
    """
    skip = skip or set()
    img = np.full((height, width, 3), background, dtype=np.uint8)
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


def test_phase_is_not_pulled_by_strong_inner_icon_edges() -> None:
    """卡片内部图标的边缘比卡片边界更强时，网格相位仍应落在卡片缝隙。

    回归真实帧的半格错位：Canny 边缘投票会被内部图标带偏，
    必须用亮度谷确定相位，让检测框覆盖完整卡片而不是切在中间。
    """
    img, boxes = _synthetic_grid(720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50)
    # 在每张卡片中央画高对比强边缘块，模拟真实图标比卡片边框更显著
    for bx1, by1, bx2, by2 in boxes:
        cv2.rectangle(img, (bx1 + 20, by1 + 18), (bx2 - 20, by2 - 26), (20, 20, 20), 3)

    grid = detect_grid_lines(img)
    # 卡片列左边缘 60,180,...，缝隙中心 168（mod 120 = 48）。
    # 旧 Canny 投票会因内部图标偏到 36，亮度谷相位稳定落在 48。
    assert abs(grid.x_lines[1] - 168) <= 6, grid.x_lines[:4]

    candidates = [c for c in detect_cards(img, grid) if c.status == STATUS_OK]
    assert len(candidates) >= 12
    for c in candidates:
        x1, y1, x2, y2 = c.bbox
        assert any(
            abs(x1 - b[0]) <= 14 and abs(y1 - b[1]) <= 14
            and abs(x2 - b[2]) <= 14 and abs(y2 - b[3]) <= 14
            for b in boxes
        ), c.bbox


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


def test_backpack_region_excludes_dense_dark_panel() -> None:
    """密集文字面板的列密度可与背包相当，但底色偏暗，不能并入背包区。

    回归 frame_002 的详情面板：面板伪候选与背包候选每列数量相同，
    旧算法按全部候选统计列密度，把区域右边界拉到图像边缘。
    """
    width = 1260
    pitch = 140
    card_w, card_h = 110, 96
    offset_x, offset_y = 60, 50
    rows = 6
    img = np.full((offset_y + rows * pitch + 40, width, 3), 25, dtype=np.uint8)

    for row in range(rows):
        for col in range(5):  # 背包：浅色卡片
            x = offset_x + col * pitch
            y = offset_y + row * pitch
            cv2.rectangle(img, (x, y), (x + card_w, y + card_h), (225, 225, 225), -1)
            cv2.rectangle(img, (x + 8, y + 8), (x + card_w - 8, y + card_h - 8), (110, 110, 110), 2)
            cv2.line(img, (x + 8, y + card_h - 16), (x + card_w - 8, y + card_h - 16), (30, 30, 30), 3)
        for col in range(5, 8):  # 详情面板：多行文字，候选密度与背包相当但底色偏暗
            x = offset_x + col * pitch
            y = offset_y + row * pitch
            for line in range(4):
                cv2.putText(
                    img, "QQQWWWEEE", (x + 6, y + 20 + line * 22),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220, 220, 220), 1, cv2.LINE_AA,
                )

    region = detect_backpack_region(img)
    assert region is not None
    panel_start_x = offset_x + 6 * pitch  # 面板主体（第 7 列起）
    assert region.bbox[2] < panel_start_x, "区域不应伸入密集面板"
    assert region.bbox[2] < width, "区域不应贴到图像右边界"
    assert region.bbox[0] <= 80 and region.bbox[2] - region.bbox[0] > 600

    filtered = detect_cards(img, region=region)
    assert filtered
    assert all(c.col <= region.col_range[1] for c in filtered)
    assert max(c.col for c in filtered) < 7, "面板主体的列不应进入过滤结果"


def test_partial_card_is_flagged_needs_review() -> None:
    img, _ = _synthetic_grid(720, 600, pitch=120, card_w=96, card_h=88, offset_x=60, offset_y=50)
    cv2.rectangle(img, (180, -20), (276, 40), (225, 225, 225), -1)
    candidates = detect_cards(img)

    assert any(c.status in (STATUS_NEEDS_REVIEW, STATUS_EMPTY) and not c.complete for c in candidates)


def _grid_with_ui_and_partial_rows() -> np.ndarray:
    """合成图：完整材料网格 + 左侧图标栏 + 右侧空白栏 + 顶部 UI + 底部残缺行。

    材料格是浅色、高大于宽的块；侧栏/顶部 UI 是深色或宽扁块；
    底部残缺行只有浅色块的上半部分（高/宽不足）。
    """
    pitch, card_w, card_h = 120, 96, 108
    x0, y0 = 120, 120
    rows, cols = 5, 5
    img = np.full((y0 + (rows + 2) * pitch, x0 + (cols + 2) * pitch, 3), 25, np.uint8)
    for row in range(rows):
        for col in range(cols):
            x, y = x0 + col * pitch, y0 + row * pitch
            cv2.rectangle(img, (x, y), (x + card_w, y + card_h), (225, 225, 225), -1)
            cv2.line(img, (x + 8, y + card_h - 16), (x + card_w - 8, y + card_h - 16), (30, 30, 30), 3)
    # 左侧图标栏：深色底 + 小亮图标（亮度低，不应成为锚定候选）
    for row in range(rows):
        y = y0 + row * pitch
        cv2.rectangle(img, (10, y), (100, y + card_h), (45, 45, 45), -1)
        cv2.circle(img, (55, y + 50), 14, (120, 120, 120), -1)
    # 右侧空白栏：深色
    right_x = x0 + cols * pitch
    for row in range(rows):
        y = y0 + row * pitch
        cv2.rectangle(img, (right_x, y), (right_x + card_w, y + card_h), (40, 40, 40), -1)
    # 顶部 UI：深色宽条 + 少量偏亮但宽扁的块
    cv2.rectangle(img, (0, 0), (img.shape[1] - 1, 80), (35, 35, 35), -1)
    cv2.rectangle(img, (200, 20), (350, 60), (180, 180, 180), -1)
    # 底部残缺行：浅色但只露出上半，高/宽不足
    partial_y = y0 + rows * pitch
    for col in range(cols):
        x = x0 + col * pitch
        cv2.rectangle(img, (x, partial_y), (x + card_w, partial_y + 36), (225, 225, 225), -1)
    return img


def test_region_excludes_ui_bars_and_partial_rows() -> None:
    """区域只覆盖完整材料网格，不把侧栏、顶部 UI 和底部残缺行纳入。"""
    img = _grid_with_ui_and_partial_rows()
    region = detect_backpack_region(img)

    assert region is not None
    # 材料列是第 1..5 列（第 0 列是左侧图标栏，第 6 列是右侧空白栏）
    assert region.col_range[0] >= 1, region.col_range
    assert region.col_range[1] <= 5, region.col_range
    # 材料行是第 1..5 行（第 0 行顶部 UI，第 6 行残缺）
    assert region.row_range[0] >= 1, region.row_range
    assert region.row_range[1] <= 5, region.row_range

    filtered = detect_cards(img, region=region)
    assert filtered
    assert all(c.col >= 1 and c.col <= 5 for c in filtered)
    assert all(c.row >= 1 and c.row <= 5 for c in filtered)


def _signature(image: np.ndarray) -> tuple[tuple[int, int], tuple[int, int, int, int] | None, int]:
    grid = detect_grid_lines(image)
    region = detect_backpack_region(image)
    cards = detect_cards(image, grid, region)
    return (grid.x_period, grid.y_period), (region.bbox if region else None), len(cards)


def test_translation_preserves_period_and_geometry() -> None:
    """同背景色填充的平移不应改变周期、候选数与区域几何。"""
    img, _ = _synthetic_grid(1000, 700, pitch=140, card_w=110, card_h=96, offset_x=60, offset_y=50)
    base = _signature(img)

    dx, dy = 53, 31
    shifted = np.pad(img, ((dy, dy), (dx, dx), (0, 0)), mode="constant", constant_values=25)
    moved = _signature(shifted)

    assert moved[0] == base[0], "周期不应随平移改变"
    assert moved[2] == base[2], "候选数不应随平移改变"
    assert moved[1] is not None and base[1] is not None
    # 右下角应精确平移；宽度应保持不变
    assert abs(moved[1][2] - base[1][2] - dx) <= 2
    assert abs(moved[1][3] - base[1][3] - dy) <= 2
    assert abs((moved[1][2] - moved[1][0]) - (base[1][2] - base[1][0])) <= 2


def test_scaling_preserves_period_ratio_and_normalized_geometry() -> None:
    """缩放应使周期按比例变化，归一化后的区域几何保持一致。"""
    img, _ = _synthetic_grid(1000, 700, pitch=140, card_w=110, card_h=96, offset_x=60, offset_y=50)
    base = _signature(img)

    scale = 0.8
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    shrunk = _signature(small)

    assert abs(shrunk[0][0] - base[0][0] * scale) <= 2, "x 周期应按比例缩放（不能取倍频）"
    assert abs(shrunk[0][1] - base[0][1] * scale) <= 2, "y 周期应按比例缩放（不能取倍频）"
    assert shrunk[2] == base[2], "候选数不应随缩放改变"
    assert shrunk[1] is not None and base[1] is not None
    norm_x2 = shrunk[1][2] / scale
    assert abs(norm_x2 - base[1][2]) <= 3


def test_deharmonic_rejects_doubled_period() -> None:
    """自相关全局最大落在 2P 时，应降到基频 P。"""
    from recognition.card_detector import _deharmonic

    lo = 20
    acf = np.zeros(400)  # 对应 lag 20..419
    acf[300 - lo] = 1.0  # 全局最大在 2P=300
    acf[150 - lo] = 0.9  # 基频 P=150 处有接近的峰
    got, _ = _deharmonic(300, acf, lo)
    assert got == 150

    # 子周期处没有明显峰时，不应降级
    acf2 = np.zeros(400)
    acf2[300 - lo] = 1.0
    acf2[150 - lo] = 0.2
    got2, _ = _deharmonic(300, acf2, lo)
    assert got2 == 300


# 背景无关性：同一网格在不同背景色下，周期、相位与卡片框应保持一致。
# 覆盖真实背包可能打开的几类场景：暗场景、亮天空、绿地、深水。
# 卡片图标区是低饱和浅米色，这些场景背景要么低亮度、要么高饱和，
# 能与卡片分离；极浅纯白场景在真实游戏中会被 UI 遮挡，不在覆盖范围内。
_BACKGROUND_COLORS = [
    (25, 25, 25),     # 暗色场景
    (235, 190, 120),  # 亮蓝天（BGR）
    (240, 238, 235),  # 低饱和冷白/雪地，色相与卡片底色不同
    (90, 170, 70),    # 绿地
    (120, 80, 45),    # 深水/夜景
]


def _grid_signature(background: tuple[int, int, int]) -> tuple:
    img, boxes = _synthetic_grid(
        900, 700, pitch=140, card_w=112, card_h=100,
        offset_x=70, offset_y=60, background=background,
    )
    grid = detect_grid_lines(img)
    cards = [c for c in detect_cards(img, grid) if c.status == STATUS_OK]
    aligned = sum(
        1 for c in cards
        if any(
            abs(c.bbox[0] - b[0]) <= 14 and abs(c.bbox[1] - b[1]) <= 14
            for b in boxes
        )
    )
    return (grid.x_period, grid.y_period), tuple(grid.x_lines[:6]), aligned


def test_grid_is_invariant_to_background_color() -> None:
    """网格地基只依赖卡片自身结构，不随背景颜色改变。"""
    signatures = [_grid_signature(bg) for bg in _BACKGROUND_COLORS]
    base_period, base_lines, base_aligned = signatures[0]

    for bg, (period, lines, aligned) in zip(_BACKGROUND_COLORS, signatures):
        assert period == base_period, f"背景 {bg} 的周期漂移: {period} vs {base_period}"
        assert lines == base_lines, f"背景 {bg} 的列线漂移: {lines} vs {base_lines}"
        assert aligned >= 12, f"背景 {bg} 下对齐的卡片过少: {aligned}"
    assert base_aligned >= 12


def test_backpack_region_covers_full_grid_on_cold_white_background() -> None:
    """低饱和冷白背景不能把背包区域缩成局部一小块。"""
    img, _ = _synthetic_grid(
        900, 700, pitch=140, card_w=112, card_h=100,
        offset_x=70, offset_y=60, background=(240, 238, 235),
    )

    region = detect_backpack_region(img)

    assert region is not None
    assert region.bbox[2] - region.bbox[0] > 500
    assert region.col_range[1] - region.col_range[0] >= 4


def test_card_color_mask_rejects_cold_bright_background() -> None:
    """低饱和冷白雪地不能与暖米色卡片共用同一个浅色掩膜。"""
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    img[0, 0] = (224, 237, 243)  # 卡片暖米色（BGR）
    img[1, 1] = (239, 216, 202)  # 雪地冷白色（BGR）

    mask = _card_color_mask(img)

    assert mask[0, 0] == 255
    assert mask[1, 1] == 0


def test_card_color_mask_rejects_bright_warm_background() -> None:
    """黄昏/金色场景的高亮暖背景不能并入卡片掩码，否则网格周期会被拉成 2 倍。"""
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    img[0, 0] = (224, 237, 243)  # 卡片暖米色（BGR）
    # 暖金色背景：色相 29 / 饱和度 40，旧阈值会接受，导致背景与卡片连通。
    img[1, 1] = cv2.cvtColor(np.uint8([[[29, 40, 215]]]), cv2.COLOR_HSV2BGR)[0, 0]
    # 高饱和暖背景：色相在范围内但饱和度 70 超出收紧后的上限。
    img[2, 2] = cv2.cvtColor(np.uint8([[[21, 70, 220]]]), cv2.COLOR_HSV2BGR)[0, 0]

    mask = _card_color_mask(img)

    assert mask[0, 0] == 255
    assert mask[1, 1] == 0
    assert mask[2, 2] == 0


def test_truncated_card_is_flagged_by_same_frame_baseline() -> None:
    """同帧多数卡尺寸一致时，明显变窄的卡应标记为残缺观察。"""
    cards = [
        CardCandidate((col * 120, 0, col * 120 + 100, 120), 0, col, 1.0, STATUS_OK, True)
        for col in range(10)
    ]
    narrow = CardCandidate((0, 200, 80, 320), 1, 0, 1.0, STATUS_OK, True)
    cards.append(narrow)

    flagged = flag_truncated_cards(cards)

    assert [c for c in flagged if c.truncated] == [flagged[-1]]
    assert "残缺" in flagged[-1].failure_reason
    assert all(not c.truncated for c in flagged[:-1])


def test_quantity_extension_covers_rows_where_digit_stroke_lowers_dark_ratio() -> None:
    """数字横笔占满大半栏宽的行，深色占比降到约 0.2 也应继续纳入数量条。

    旧阈值 0.40 会在第一个横笔行提前停止扩展，切掉数字下半截导致结构性错读。
    """
    from recognition.card_detector import _extend_to_quantity_band

    gray = np.full((60, 100), 200, dtype=np.uint8)
    gray[30:50, :] = 35  # 黑底数量条
    # 数字横笔：覆盖 78% 栏宽，深色占比约 0.22。
    gray[32:50, 11:89] = 238

    bbox = _extend_to_quantity_band(gray, (0, 0, 100, 30), cell_bottom=60)

    assert bbox[3] >= 50, bbox


def test_quantity_extension_ignores_pure_background_rows() -> None:
    """整行都是深色背景（占比≈1.0）不算数量条，避免把背景当成卡片扩展。"""
    from recognition.card_detector import _extend_to_quantity_band

    gray = np.full((60, 100), 200, dtype=np.uint8)
    gray[30:60, :] = 25  # 纯背景深色

    bbox = _extend_to_quantity_band(gray, (0, 0, 100, 30), cell_bottom=60)

    assert bbox == (0, 0, 100, 30)


def test_normalize_card_columns_restores_narrow_cell_from_column_consensus() -> None:
    """单格左右边界被内部强边缘抢占缩窄时，用同列中位数回填到一致宽度。"""
    from recognition.card_detector import _normalize_card_columns

    raw = []
    for row, y in enumerate((0, 160)):
        for col, x in enumerate((100, 300, 500)):
            bbox = (x, y, x + 150, y + 150)
            if (row, col) == (1, 1):
                bbox = (330, y, 450, y + 150)  # 该格被内部图标抢占，宽度缩到 120
            raw.append((row, col, bbox, 0.9, 1.0, True))

    normalized = _normalize_card_columns(raw)

    for row, col, bbox, _, _, _ in normalized:
        assert bbox[2] - bbox[0] == 150, (row, col, bbox)
        assert bbox[0] == (100, 300, 500)[col], (row, col, bbox)


def _partial_crop_grid(
    cols: int, rows: int, pitch: int = 158, card_w: int = 137, card_h: int = 152
) -> np.ndarray:
    """局部裁剪截图：材料网格紧贴画面四边，没有全屏场景留白。"""
    width = (cols - 1) * pitch + card_w
    height = (rows - 1) * pitch + card_h
    img = np.full((height, width, 3), (25, 25, 25), dtype=np.uint8)
    for row in range(rows):
        for col in range(cols):
            x, y = col * pitch, row * pitch
            cv2.rectangle(img, (x, y), (x + card_w - 1, y + card_h - 1), (225, 225, 225), -1)
            cv2.rectangle(img, (x + 20, y + 20), (x + card_w - 20, y + 90), (110, 110, 110), 2)
            cv2.rectangle(img, (x + 4, y + card_h - 42), (x + card_w - 4, y + card_h - 4), (35, 35, 35), -1)
    return img


def test_partial_crop_grid_without_margins_is_detected() -> None:
    """网格占满整图时（2 行大图/多行图）仍应估计出周期并识别所有卡片。"""
    for cols, rows in ((6, 2), (6, 5)):
        img = _partial_crop_grid(cols, rows)
        grid = detect_grid_lines(img)

        assert abs(grid.x_period - 158) <= 4
        assert abs(grid.y_period - 158) <= 4
        region = detect_backpack_region(img)
        cards = detect_cards(img, grid, region)
        assert len(cards) == cols * rows
        assert all(card.status == STATUS_OK for card in cards)
        # 贴图像边界的卡片尺寸与其它卡一致，不应被当成被裁掉的残卡。
        assert all(not card.truncated for card in cards)


def test_single_row_grid_reuses_period_from_other_axis(monkeypatch) -> None:
    """单行/单列没有同轴中心差时，用另一轴周期补齐而不是直接失败。"""
    from recognition import card_detector as module

    img = np.zeros((300, 600, 3), dtype=np.uint8)
    monkeypatch.setattr(
        module, "_card_blocks",
        lambda mask: [(50, 100), (210, 100), (370, 100), (530, 100)],
    )
    x_lines, y_lines, px, py = module._card_grid_lines(img)

    assert (px, py) == (160, 160)
    assert x_lines and y_lines
    assert y_lines[1] - y_lines[0] == 160


def test_snap_bbox_to_border_when_card_extends_to_frame_edge() -> None:
    from recognition.card_detector import _snap_bbox_to_frame_border

    mask = np.ones((100, 100), dtype=np.uint8)
    assert _snap_bbox_to_frame_border((8, 8, 92, 92), (0, 0, 100, 100), mask) == (
        0, 0, 100, 100
    )
    # 条带里不是卡片色（例如卡片与图像边之间有背景间隙）时不吸附。
    sparse = np.zeros((100, 100), dtype=np.uint8)
    sparse[30:70, 30:70] = 1
    assert _snap_bbox_to_frame_border((28, 28, 72, 72), (0, 0, 100, 100), sparse) == (
        28, 28, 72, 72
    )
    # 灰度图没有卡片色 mask，保持原框。
    assert _snap_bbox_to_frame_border((8, 8, 92, 92), (0, 0, 100, 100), None) == (
        8, 8, 92, 92
    )
    # 网格单元不贴图像边界时不做吸附。
    assert _snap_bbox_to_frame_border((12, 12, 88, 88), (10, 10, 90, 90), mask) == (
        12, 12, 88, 88
    )

