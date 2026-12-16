"""阶段 3 数量识别测试：合成图 + 注入字形模板，不依赖字体文件或真实截图。"""

from __future__ import annotations

import cv2
import numpy as np

from models.schema import STATUS_FAILED, STATUS_NEEDS_REVIEW, STATUS_OK
from recognition.quantity import (
    QuantityRecognizer,
    _enclosed_hole_count,
    _resolve_glyph_choice,
    _segment_glyphs,
    cursor_occludes_quantity_band,
)


# 真实截图里游戏数字字形峰值约 238，纯白 255 只出现在鼠标指针高亮块上；
# 合成字形按真实字形的亮度绘制，避免被指针遮挡检测（>245）误当成指针。
_GLYPH_LEVEL = 238


def _draw_char(char: str) -> np.ndarray:
    image = np.zeros((32, 26), dtype=np.uint8)
    cv2.putText(
        image, char, (1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.8, _GLYPH_LEVEL, 2, cv2.LINE_AA
    )
    ys, xs = np.where(image > 60)
    if len(xs) == 0:
        raise AssertionError(f"字形 {char} 渲染为空")
    return image[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]


def _templates() -> dict[str, np.ndarray]:
    return {char: _draw_char(char) for char in "x0123456789"}


def _card_with_text(text: str) -> np.ndarray:
    card = np.full((110, 160, 3), 210, dtype=np.uint8)
    card[66:, :] = 35  # 黑底数量条
    y, x = 88, 10
    for char in text:
        glyph = _draw_char(char)
        h, w = glyph.shape
        card[y : y + h, x : x + w] = cv2.cvtColor(glyph, cv2.COLOR_GRAY2BGR)
        x += w + 2
    return card


def test_recognize_quantity_from_synthetic_band():
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(_card_with_text("x12596"))
    assert result.status == STATUS_OK
    assert result.quantity == 12596
    assert result.raw_text == "x12596"
    assert result.confidence > 0.2


def test_missing_prefix_marks_needs_review():
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(_card_with_text("12596"))
    assert result.status == STATUS_NEEDS_REVIEW
    assert result.quantity == 12596
    assert "x 前缀" in result.failure_reason


def _card_with_border_artifacts(text: str) -> np.ndarray:
    """在数量条两端画细高的白色竖条，模拟卡片圆角边框被误当字符的情况。"""
    card = _card_with_text(text)
    band_top = int(card.shape[0] * 0.6)
    # 左端与右端各一条细高竖条，宽高比远低于真实字形。
    cv2.rectangle(card, (1, band_top + 4), (4, card.shape[0] - 2), 210, -1)
    cv2.rectangle(card, (card.shape[1] - 5, band_top + 2), (card.shape[1] - 2, card.shape[0] - 1), 210, -1)
    return card


def test_border_artifacts_are_not_counted_as_digits():
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(_card_with_border_artifacts("x1258"))
    assert result.status == STATUS_OK
    assert result.quantity == 1258
    assert result.raw_text == "x1258"


def test_cursor_occlusion_is_detected_by_bright_blob():
    """灰色数字不算遮挡，纯白鼠标指针覆盖数量条才算。"""
    card = np.full((110, 160, 3), 210, dtype=np.uint8)
    card[66:, :] = 35
    cv2.rectangle(card, (20, 75), (60, 100), (238, 238, 238), -1)

    assert not cursor_occludes_quantity_band(card)

    cv2.rectangle(card, (70, 70), (95, 100), (255, 255, 255), -1)

    assert cursor_occludes_quantity_band(card)


def _card_with_wide_gaps(text: str, gap: int = 16) -> tuple[np.ndarray, list[int]]:
    """字形之间留出空隙，返回卡片与各空隙中心 x，便于放入模拟指针亮块。"""
    card = np.full((110, 220, 3), 210, dtype=np.uint8)
    card[66:, :] = 35
    y, x = 88, 10
    gap_centers: list[int] = []
    for char in text:
        glyph = _draw_char(char)
        h, w = glyph.shape
        card[y : y + h, x : x + w] = cv2.cvtColor(glyph, cv2.COLOR_GRAY2BGR)
        gap_centers.append(x + w + gap // 2)
        x += w + gap
    return card, gap_centers


def test_cursor_over_quantity_marks_needs_review_instead_of_ok():
    """指针亮块落在数字区域时，即使数字都匹配成功也不能给 ok。"""
    card, gaps = _card_with_wide_gaps("x1258")
    # 在两块数字之间的空隙里放一个纯白指针亮块（面积足够触发检测）。
    cx = gaps[1]
    cv2.rectangle(card, (cx - 4, 82), (cx + 3, 104), (255, 255, 255), -1)

    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(card)

    assert result.status == STATUS_NEEDS_REVIEW
    assert "遮挡" in result.failure_reason or "非数字" in result.failure_reason


def _synthetic_band(text: str, spacing: int = 34) -> np.ndarray:
    """接近真实比例的数量条：字高约 24px、条高 52px，字形彼此分开。"""
    band = np.full((52, 220, 3), 35, dtype=np.uint8)
    x = 10
    for char in text:
        cv2.putText(
            band, char, (x, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.15,
            (_GLYPH_LEVEL,) * 3, 2, cv2.LINE_AA,
        )
        x += spacing
    return band


def test_tiny_corner_artifact_is_not_counted_as_extra_digit():
    """圆角露出的亮背景碎块明显矮于字形，不应被当成多出来的数字。"""
    band = _synthetic_band("x1258")
    assert len(_segment_glyphs(band)) == 5

    cv2.rectangle(band, (180, 30), (189, 40), (210, 210, 210), -1)  # 10x11 碎块

    assert len(_segment_glyphs(band)) == 5


def test_corner_reveal_touching_side_and_bottom_is_ignored():
    """贴着数量条侧边和底边的亮块是卡片圆角外的背景，不应计入数字。"""
    band = _synthetic_band("x1258")

    cv2.rectangle(band, (210, 32), (219, 51), (210, 210, 210), -1)

    assert len(_segment_glyphs(band)) == 5


def test_non_digit_glyph_after_prefix_marks_needs_review():
    """前缀之后再出现 x 等非数字字形，说明粘连/残片，不能静默丢弃。"""
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(_card_with_text("x12x8"))

    assert result.status == STATUS_NEEDS_REVIEW
    assert "非数字字形" in result.failure_reason


def test_empty_card_fails_with_reason():
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(np.empty((0, 0, 3), dtype=np.uint8))
    assert result.status == STATUS_FAILED
    assert result.quantity is None
    assert result.failure_reason


def _solid_block(height: int = 12, width: int = 10) -> np.ndarray:
    return np.full((height, width), 255, dtype=np.uint8)


def _loop_block(height: int = 12, width: int = 10, border: int = 3) -> np.ndarray:
    mask = np.zeros((height, width), dtype=np.uint8)
    mask[:border, :] = 255
    mask[-border:, :] = 255
    mask[:, :border] = 255
    mask[:, -border:] = 255
    return mask


def _double_loop_block() -> np.ndarray:
    mask = np.zeros((18, 10), dtype=np.uint8)
    mask[0:3, :] = 255
    mask[8:11, :] = 255
    mask[15:18, :] = 255
    mask[:, :3] = 255
    mask[:, -3:] = 255
    return mask


def test_enclosed_hole_count_distinguishes_open_and_closed_glyphs():
    assert _enclosed_hole_count(_solid_block()) == 0
    assert _enclosed_hole_count(_loop_block()) == 1
    assert _enclosed_hole_count(_double_loop_block()) == 2


def test_hole_tie_break_prefers_closed_six_over_open_five():
    """6 与 5 分数几乎并列时，按字形闭合环拓扑选孔洞一致的 6。"""
    five = _solid_block(10, 10)
    six = _loop_block(12, 10)
    six[2, :] = 255
    glyph = six.copy()
    scored = [("5", 0.444, five), ("6", 0.441, six), ("8", 0.300, five)]

    char, score = _resolve_glyph_choice(scored, glyph)

    assert char == "6"
    assert score == 0.441


def test_hole_tie_break_keeps_clear_winner_even_if_holes_differ():
    """分差超过容差时保持原最高分结果，不靠拓扑翻盘。"""
    five = _solid_block(10, 10)
    six = _loop_block(12, 10)
    glyph = five.copy()  # 7 等无孔字形也可能分子领先

    char, score = _resolve_glyph_choice(
        [("7", 0.60, five), ("6", 0.40, six)], glyph
    )

    assert char == "7"
    assert score == 0.60


def test_hole_tie_break_noop_when_best_already_matches_topology():
    five = _solid_block(10, 10)
    six = _loop_block(12, 10)
    char, score = _resolve_glyph_choice(
        [("5", 0.70, five), ("6", 0.69, six)], five
    )
    assert char == "5"
    assert score == 0.70


def test_recognize_tries_threshold_candidates_and_keeps_best(monkeypatch):
    """数量识别对每张卡尝试多档阈值分割，按匹配质量选最优，不再靠整帧开关。"""
    import recognition.quantity as module

    calls: list[float] = []
    original = module._segment_glyphs

    def spy(band, threshold_ratio=0.30):
        calls.append(threshold_ratio)
        return original(band, threshold_ratio)

    monkeypatch.setattr(module, "_segment_glyphs", spy)
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)

    result = recognizer.recognize(_card_with_text("x12596"))

    assert result.status == STATUS_OK
    assert result.quantity == 12596
    assert calls == list(module._THRESHOLD_CANDIDATES)


def test_small_card_threshold_is_selected_per_card(monkeypatch):
    """小字号卡片同样逐档尝试，能在高阈值档读对而不影响其他卡片。"""
    import recognition.quantity as module

    calls: list[float] = []
    original = module._segment_glyphs

    def spy(band, threshold_ratio=0.30):
        calls.append(threshold_ratio)
        return original(band, threshold_ratio)

    monkeypatch.setattr(module, "_segment_glyphs", spy)
    full = _card_with_text("x12596")
    small = cv2.resize(full, None, fx=0.70, fy=0.70, interpolation=cv2.INTER_AREA)
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)

    result = recognizer.recognize(small)

    assert result.status == STATUS_OK
    assert result.quantity == 12596
    assert calls == list(module._THRESHOLD_CANDIDATES)
    assert 0.50 in calls


def test_skips_empty_threshold_candidate_and_still_recognizes(monkeypatch):
    """某档阈值分割不出字形时跳过该候选，仍由其他档产出结果。"""
    import recognition.quantity as module

    original = module._segment_glyphs

    def spy(band, threshold_ratio=0.30):
        if threshold_ratio == 0.30:
            return []
        return original(band, threshold_ratio)

    monkeypatch.setattr(module, "_segment_glyphs", spy)
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)

    result = recognizer.recognize(_card_with_text("x12596"))

    assert result.status == STATUS_OK
    assert result.quantity == 12596


def test_candidate_quality_prefers_prefix_and_weakest_digit():
    """候选质量键：前缀完整优先，其次最弱单字分、均分、无杂字与数字个数。"""
    from recognition.quantity import GlyphMatch, QuantityRecognizer

    quality = QuantityRecognizer._candidate_quality

    def matches(chars: str, scores: list[float]) -> list[GlyphMatch]:
        return [
            GlyphMatch(char, score, index * 10)
            for index, (char, score) in enumerate(zip(chars, scores))
        ]

    good = quality(matches("x21", [0.70, 0.45, 0.50]))
    weak_min = quality(matches("x21", [0.70, 0.20, 0.50]))
    stray = quality(matches("x2x1", [0.70, 0.45, 0.50, 0.50]))
    no_prefix = quality(matches("21", [0.70, 0.50, 0.50]))
    fewer = quality(matches("x2", [0.70, 0.50]))
    more = quality(matches("x21", [0.70, 0.50, 0.50]))

    assert good > weak_min
    assert good > stray
    assert good > no_prefix
    assert more > fewer  # 单字分相同时数字更多（少漏一位）优先
