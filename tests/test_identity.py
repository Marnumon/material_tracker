"""阶段 3 身份识别测试：只用合成图，不依赖真实截图答案。"""

from __future__ import annotations

import cv2
import numpy as np

from models.schema import STATUS_FAILED, STATUS_NEEDS_REVIEW, STATUS_NOT_MATERIAL, STATUS_OK
from recognition.identity import (
    _MARGIN_WEAK,
    _SCORE_OK,
    _SCORE_REVIEW,
    _SCORE_WEAK,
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


def test_weak_score_with_strong_margin_is_accepted(tmp_path):
    """低分但与次优拉开差距的采集物应放行，不被擦边区吞掉。"""
    known = _template("circle")
    other = _template("square")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "甲.png"))
    cv2.imencode(".png", other)[1].tofile(str(tmp_path / "乙.png"))
    # 完全匹配分=1.0；把 score_ok 抬到 1.01 令其落入低分区，
    # 再用高分差通道放行（次优约 0.51，分差约 0.49）。
    recognizer = IdentityRecognizer(
        templates_dir=str(tmp_path),
        scores=(1.01, 0.50),
        margin=0.90,
        weak_scores=(0.90, 0.20),
    )
    result = recognizer.recognize(_card_with(known))
    assert result.status == STATUS_OK
    assert result.material_id == "甲"


def test_weak_score_without_margin_stays_review(tmp_path):
    """低分且分差不足时仍待复核，不强行放行。"""
    known = _template("circle")
    near = known.copy()
    cv2.circle(near, (70, 12), 3, (200, 30, 30), -1)
    templates = [("甲", known), ("乙", near)]
    recognizer = IdentityRecognizer(
        templates_dir=str(tmp_path),
        templates=templates,
        scores=(0.95, 0.50),
        margin=0.90,
        weak_scores=(0.40, 0.60),
    )
    result = recognizer.recognize(_card_with(known))
    assert result.status == STATUS_NEEDS_REVIEW
    assert result.material_id is None


def test_weak_channel_bounds_ordered() -> None:
    """弱通道：弱分阈值低于 ok、弱分差阈值高于常规 margin。"""
    assert _SCORE_WEAK < _SCORE_OK
    assert _SCORE_WEAK > 0
    assert _MARGIN_WEAK > 0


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


def test_card_smaller_than_fullscreen_template_is_recognized(tmp_path):
    """局部截图卡片约缩到全屏的 0.7 倍，尺度搜索必须覆盖更小模板。"""
    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    small_card = cv2.resize(
        _card_with(known), None, fx=0.70, fy=0.70, interpolation=cv2.INTER_AREA
    )

    result = recognizer.recognize(small_card)

    assert result.status == STATUS_OK
    assert result.material_id == "幽影石"


def test_icon_clipped_at_crop_border_is_recognized(tmp_path):
    """局部截图把图标边缘裁到贴边时，补边容错应保证仍可匹配。"""
    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    card = _card_with(known)
    clipped = card[:, 30:]  # 裁掉卡片左侧并切进圆形图标左缘

    result = recognizer.recognize(clipped)

    assert result.status == STATUS_OK
    assert result.material_id == "幽影石"


def test_frame_type_scale_lists_cover_only_their_own_range(tmp_path):
    """按帧类型裁剪尺度：全屏沿用原 9 个尺度，局部裁剪只搜小尺度。"""
    from recognition.identity import _FULLSCREEN_SCALES, _PARTIAL_CROP_SCALES

    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))

    assert recognizer._scales_for(None) == recognizer.scales
    assert recognizer._scales_for(False) == _FULLSCREEN_SCALES
    assert recognizer._scales_for(True) == _PARTIAL_CROP_SCALES
    assert len(_FULLSCREEN_SCALES) == 9
    assert _FULLSCREEN_SCALES[0] >= 0.85
    assert min(_PARTIAL_CROP_SCALES) <= 0.60
    assert 1.00 in _PARTIAL_CROP_SCALES  # 兜底只裁剪不缩放的局部截图

    full_card = _card_with(known)
    small_card = cv2.resize(
        full_card, None, fx=0.70, fy=0.70, interpolation=cv2.INTER_AREA
    )
    assert recognizer.rank(full_card, partial_crop=False)[0].scale == 1.0
    assert recognizer.rank(small_card, partial_crop=True)[0].scale == 0.70


def test_frame_type_limits_scale_search_calls(monkeypatch, tmp_path):
    """确认实际搜索的尺度随帧类型裁剪，而不是每张卡都扫全部 15 个尺度。"""
    from recognition.identity import _FULLSCREEN_SCALES, _PARTIAL_CROP_SCALES

    known = _template("circle")
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    full_card = _card_with(known)
    small_card = cv2.resize(
        full_card, None, fx=0.70, fy=0.70, interpolation=cv2.INTER_AREA
    )
    seen: list[float] = []
    original = cv2.resize

    def spy(src, dsize, *args, **kwargs):
        if dsize is None and "fx" in kwargs:
            seen.append(kwargs["fx"])
        return original(src, dsize, *args, **kwargs)

    monkeypatch.setattr(cv2, "resize", spy)
    recognizer.rank(full_card, partial_crop=False)
    assert seen == list(_FULLSCREEN_SCALES)
    seen.clear()
    recognizer.rank(small_card, partial_crop=True)
    assert seen == list(_PARTIAL_CROP_SCALES)


def test_padding_does_not_let_oversized_templates_match(monkeypatch, tmp_path):
    """补边只给平移余量：模板放不下的尺度不能因复制边缘而变成可匹配。"""
    known = _template("circle")  # 模板 60x80
    cv2.imencode(".png", known)[1].tofile(str(tmp_path / "幽影石.png"))
    recognizer = IdentityRecognizer(templates_dir=str(tmp_path))
    card = _card_with(known)[:60, :80]  # 卡片恰好 60x80：原尺寸只能匹配 <=1.0 倍
    seen: list[tuple[int, int]] = []
    original = cv2.matchTemplate

    def spy(image, templ, method):
        seen.append(templ.shape[:2])
        return original(image, templ, method)

    monkeypatch.setattr(cv2, "matchTemplate", spy)
    recognizer.rank(card)

    assert seen
    assert all(height <= 60 and width <= 80 for height, width in seen)
