"""阶段 3 身份识别测试：只用合成图，不依赖真实截图答案。"""

from __future__ import annotations

import cv2
import numpy as np

from models.schema import STATUS_FAILED, STATUS_NEEDS_REVIEW, STATUS_NOT_MATERIAL, STATUS_OK
from recognition.identity import (
    _SCORE_OK,
    _SCORE_REVIEW,
    IdentityRecognizer,
)


def _template(shape: str) -> np.ndarray:
    """生成形状明显不同的合成图标，避免灰度化后近似相同。"""
    image = np.full((60, 80, 3), 245, dtype=np.uint8)
    if shape == "circle":
        cv2.circle(image, (40, 30), 22, (200, 30, 30), -1)
    elif shape == "square":
        cv2.rectangle(image, (12, 8), (68, 52), (30, 30, 200), -1)
    else:
        cv2.ellipse(image, (40, 30), (28, 12), 30, 0, 360, (30, 200, 30), -1)
    return image


def _card_with(template: np.ndarray) -> np.ndarray:
    """把模板放进更大的卡片裁剪，并加入无关的底部数量条。"""
    card = np.full((110, 120, 3), 200, dtype=np.uint8)
    card[15:75, 20:100] = template
    card[80:105, :] = 35
    return card


def test_chinese_filename_is_material_id(tmp_path):
    a = _template("circle")
    b = _template("square")
    cv2.imencode(".png", a)[1].tofile(str(tmp_path / "幽影石.png"))
    cv2.imencode(".png", b)[1].tofile(str(tmp_path / "彩玉花.png"))

    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    result = recognizer.recognize(_card_with(a))

    assert result.status == STATUS_OK
    assert result.material_id == "幽影石"
    assert result.confidence > 0.8
    assert result.failure_reason == ""


def test_unknown_icon_is_non_material_not_failure(tmp_path):
    """模板库即完整采集物清单：匹配不上的是非采集物，不是识别失败。"""
    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))

    unknown = np.full((60, 80, 3), 10, dtype=np.uint8)
    cv2.circle(unknown, (40, 30), 20, (200, 200, 200), -1)
    result = recognizer.recognize(_card_with(unknown))

    assert result.status == STATUS_NOT_MATERIAL
    assert result.material_id is None
    assert "非采集物" in result.failure_reason


def test_default_review_band_bounds() -> None:
    """擦边下界低于 ok 阈值，区间非空；默认下界为 0.75。"""
    assert _SCORE_REVIEW < _SCORE_OK
    assert _SCORE_REVIEW == 0.75


def test_borderline_score_is_needs_review_not_non_material(tmp_path):
    """擦边分落在 [review, ok) 时标待复核，不静默判成非采集物。"""
    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    # 用自定义阈值把"未知图标"的实际分（~0.53）纳入擦边区，
    # 把完全匹配（1.0）留在 ok 区，从而稳定覆盖三个区间。
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path), scores=(0.95, 0.50))

    unknown = np.full((60, 80, 3), 10, dtype=np.uint8)
    cv2.circle(unknown, (40, 30), 20, (200, 200, 200), -1)
    result = recognizer.recognize(_card_with(unknown))

    assert result.status == STATUS_NEEDS_REVIEW
    assert result.material_id is None  # 不猜测身份
    assert "擦边" in result.failure_reason
    assert "待复核" in result.failure_reason


def test_score_below_review_is_still_non_material(tmp_path):
    """低于擦边下界的真低分仍判非采集物，不把噪声也标成待复核。"""
    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))  # 默认 review=0.75

    unknown = np.full((60, 80, 3), 10, dtype=np.uint8)
    cv2.circle(unknown, (40, 30), 20, (200, 200, 200), -1)
    result = recognizer.recognize(_card_with(unknown))

    assert result.status == STATUS_NOT_MATERIAL
    assert "非采集物" in result.failure_reason


def test_empty_image_is_still_failed(tmp_path):
    cv2.imencode(".png", _template("circle"))[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    result = recognizer.recognize(np.zeros((0, 0, 3), dtype=np.uint8))
    assert result.status == STATUS_FAILED


def test_ambiguous_templates_are_marked_needs_review(tmp_path):
    """两张几乎相同的模板不应被强行判成其中一种。"""
    a = _template("circle")
    b = a.copy()
    cv2.circle(b, (70, 12), 3, (200, 30, 30), -1)
    templates = [("甲", a), ("乙", b)]
    recognizer = IdentityRecognizer(
        templates_dir=str(tmp_path), templates=templates, margin=1.0
    )

    result = recognizer.recognize(_card_with(a))

    assert result.status == "needs_review"
    assert result.material_id is None
    assert "分差" in result.failure_reason
