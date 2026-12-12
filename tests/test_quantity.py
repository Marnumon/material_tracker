"""阶段 3 数量识别测试：合成图 + 注入字形模板，不依赖字体文件或真实截图。"""

from __future__ import annotations

import cv2
import numpy as np

from models.schema import STATUS_FAILED, STATUS_NEEDS_REVIEW, STATUS_OK
from recognition.quantity import QuantityRecognizer, cursor_occludes_quantity_band


def _draw_char(char: str) -> np.ndarray:
    image = np.zeros((32, 26), dtype=np.uint8)
    cv2.putText(
        image, char, (1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 255, 2, cv2.LINE_AA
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


def test_empty_card_fails_with_reason():
    recognizer = QuantityRecognizer(glyph_templates=_templates(), band_ratio=0.6)
    result = recognizer.recognize(np.empty((0, 0, 3), dtype=np.uint8))
    assert result.status == STATUS_FAILED
    assert result.quantity is None
    assert result.failure_reason
