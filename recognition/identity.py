"""材料身份识别（图标模板匹配）。

约定：
- material_id 直接使用 ``resources/templates/`` 下模板文件的中文文件名（不含扩展名）：
  用户已确认该命名由本人维护，作为稳定材料 id。
- 身份只由图标模板匹配决定，不依赖文字识别。
- 模板库已覆盖全部采集物：分数低于 review 阈值的卡片判为 not_material
  （非采集物，如药瓶），不进入统计、不算识别失败；只有图像为空等真正
  错误才标 failed。
- 分数落在 review 与 ok 之间的擦边卡（疑似被反光/遮挡压低的采集物）标
  needs_review，不当成非采集物静默丢弃；material_id 保持 None 不猜测，
  疑似模板与分数写入失败原因供审计。分数够但与次优接近时同样标 needs_review。
- 不依赖任何真实截图像素坐标；尺度搜索是模板自身的相对缩放。
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass

import cv2
import numpy as np

import app_paths
from models.schema import (
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_NOT_MATERIAL,
    STATUS_OK,
    IdentityResult,
)

# 动态尺度搜索：同一帧内卡片尺寸一致，用「帧内卡片宽度 / 模板基准宽度」
# 估计缩放中心，再量化到 0.05 网格只搜索中心及相邻两档（共 3 档）。
# 这样任意分辨率/横竖屏/局部裁剪都由帧自身的卡片尺寸决定，不依赖固定
# 场景分类，耗时也比原来静态 9~15 档更少。
_DYNAMIC_SCALE_STEP = 0.05
_DYNAMIC_SCALE_OFFSETS = (-1, 0, 1)
_MIN_DYNAMIC_SCALE = 0.05
# 未提供卡片宽度（单卡调试脚本或旧调用）时使用的保底集合，仍覆盖常见的
# 全屏/局部范围；pipeline 总是传入帧内测得的卡片宽度走动态路径。
_TEMPLATE_SCALES = (
    0.60, 0.65, 0.70, 0.75, 0.78, 0.80, 0.85, 0.90,
    0.95, 1.00, 1.05, 1.10, 1.15, 1.20, 1.30,
)
# 贴边裁切容错：局部截图可能把卡片上沿/侧边裁掉几像素，模板整体必须落在
# 裁剪内会错位。匹配前用复制边界补一圈窄边，让模板可略微探出裁剪边缘，
# 同时不改变正常卡片（原本高分匹配）的判定。
_BORDER_PAD_RATIO = 0.025
# 分数阈值：真实帧上正确匹配普遍 >=0.87。
# - >= _SCORE_OK：认定为采集物（还要过 margin 关）。
# - [_SCORE_REVIEW, _SCORE_OK)：擦边区，疑似被反光/遮挡压低的采集物，标待复核，
#   不静默判成非采集物；真实非采集物（药瓶等）最高分通常 <0.70。
# - < _SCORE_REVIEW：判非采集物，不参与统计。
_SCORE_OK = 0.85
_SCORE_REVIEW = 0.75
# 与次优模板过于接近时标为待复核，避免把相似图标强行判为某个材料。
_MARGIN_OK = 0.08
# 低分高分差放行通道：部分浅色/低纹理采集物（如结晶花、杏黄贝）与模板的
# 绝对匹配分系统性偏低（0.70~0.82，达不到 _SCORE_OK），但与次优模板分差
# 很大（>=0.12），身份判定本身是明确的。这类卡片曾被误当擦边/非采集物丢弃，
# 导致整项材料不进快照。只要分数达到 _SCORE_WEAK 且与次优拉开 _MARGIN_WEAK
# 就认定为采集物。实测 6 个真实任务共 826 次观察，该通道新增 37 次放行，
# top1 全部落在采集物清单内，零误纳非采集物。
_SCORE_WEAK = 0.70
_MARGIN_WEAK = 0.12


@dataclass
class TemplateMatch:
    """单个模板对一张卡片的最佳匹配证据。"""

    material_id: str
    score: float
    scale: float


def imread_unicode(path: str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """读取可能含中文路径的图片，避免 cv2.imread 在 Windows 上的编码问题。"""
    data = np.fromfile(path, dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, flags)


def load_templates(directory: str) -> list[tuple[str, np.ndarray]]:
    """加载目录下所有图片模板。

    返回 ``(material_id, BGR 图像)`` 列表。material_id 为文件名主干。
    """
    paths: list[str] = []
    for ext in ("png", "jpg", "jpeg", "bmp"):
        paths.extend(glob.glob(os.path.join(directory, f"*.{ext}")))
        paths.extend(glob.glob(os.path.join(directory, f"*.{ext.upper()}")))
    templates: list[tuple[str, np.ndarray]] = []
    for path in sorted(set(paths)):
        image = imread_unicode(path, cv2.IMREAD_UNCHANGED)
        if image is None:
            continue
        # Alpha 模板按白底合成，避免透明像素在匹配中被当成黑色纹理。
        if image.ndim == 3 and image.shape[2] == 4:
            alpha = image[:, :, 3:4].astype(np.float32) / 255.0
            rgb = image[:, :, :3].astype(np.float32)
            white = np.full_like(rgb, 255.0)
            image = (rgb * alpha + white * (1.0 - alpha)).astype(np.uint8)
        elif image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        templates.append((os.path.splitext(os.path.basename(path))[0], image))
    return templates


class IdentityRecognizer:
    """用模板匹配识别卡片材料身份。"""

    def __init__(
        self,
        templates_dir: str | None = None,
        templates: list[tuple[str, np.ndarray]] | None = None,
        scores: tuple[float, float] = (_SCORE_OK, _SCORE_REVIEW),
        margin: float = _MARGIN_OK,
        scales: tuple[float, ...] | None = None,
        weak_scores: tuple[float, float] = (_SCORE_WEAK, _MARGIN_WEAK),
    ) -> None:
        if templates_dir is None:
            templates_dir = app_paths.templates_dir()
        self._items = templates if templates is not None else load_templates(templates_dir)
        if not self._items:
            raise ValueError(f"没有可用模板：{templates_dir}")
        self.score_ok, self.score_review = scores
        self.margin = margin
        # 保底集合：没有卡片宽度上下文时使用；常规链路走动态尺度。
        self.scales = tuple(scales) if scales is not None else _TEMPLATE_SCALES
        widths = sorted(float(t.shape[1]) for _, t in self._items)
        self._base_template_width = widths[len(widths) // 2] if widths else 0.0
        self.score_weak, self.margin_weak = weak_scores

    def _scales_for(self, card_width: float | None) -> tuple[float, ...]:
        """按帧内卡片宽度返回动态尺度列表。

        卡片宽度相对模板基准宽度的比例作为缩放中心，量化到固定网格后
        只取主档和左右相邻档；未提供有效宽度时退回保底集合。
        """
        if card_width is None or card_width <= 0 or self._base_template_width <= 0:
            return self.scales
        center = float(card_width) / self._base_template_width
        base = max(
            _MIN_DYNAMIC_SCALE,
            round(center / _DYNAMIC_SCALE_STEP) * _DYNAMIC_SCALE_STEP,
        )
        scales = [
            round(base + offset * _DYNAMIC_SCALE_STEP, 4)
            for offset in _DYNAMIC_SCALE_OFFSETS
        ]
        return tuple(scale for scale in scales if scale >= _MIN_DYNAMIC_SCALE)

    def rank(
        self,
        card_image: np.ndarray,
        top_n: int = 2,
        card_width: float | None = None,
    ) -> list[TemplateMatch]:
        """返回按匹配分降序排列的模板证据。

        模板作为匹配核在卡片裁剪内滑动，因此不要求 bbox 精确对齐图标；
        缩放搜索只作用于模板自身，不含任何截图绝对坐标。
        card_width 由调用方按整帧传入：帧内卡片中位宽度用于估计本帧
        实际缩放，仅搜索附近少量尺度；未提供时用构造时的保底尺度集合。
        """
        if card_image is None or card_image.size == 0:
            return []
        scales = self._scales_for(card_width)
        card = (
            cv2.cvtColor(card_image, cv2.COLOR_GRAY2BGR)
            if card_image.ndim == 2
            else card_image
        )
        # 补边只提供平移余量，让模板可略微探出裁剪边缘；模板是否放得下
        # 仍按未补边的原卡片尺寸判断，否则复制出来的边缘会让更大的模板尺度
        # 也变成「可匹配」，平白多跑无效匹配。
        original_height, original_width = card.shape[:2]
        pad = max(1, int(round(min(card.shape[:2]) * _BORDER_PAD_RATIO)))
        card = cv2.copyMakeBorder(
            card, pad, pad, pad, pad, cv2.BORDER_REPLICATE
        )
        results: list[TemplateMatch] = []
        for material_id, template in self._items:
            tpl = (
                cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)
                if template.ndim == 2
                else template
            )
            best_score, best_scale = -1.0, 1.0
            for scale in scales:
                scaled = cv2.resize(
                    tpl,
                    None,
                    fx=scale,
                    fy=scale,
                    interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC,
                )
                if (
                    scaled.shape[0] > original_height
                    or scaled.shape[1] > original_width
                ):
                    continue
                response = cv2.matchTemplate(card, scaled, cv2.TM_CCOEFF_NORMED)
                _, maximum, _, _ = cv2.minMaxLoc(response)
                if maximum > best_score:
                    best_score, best_scale = float(maximum), scale
            results.append(TemplateMatch(material_id, best_score, best_scale))
        results.sort(key=lambda item: item.score, reverse=True)
        return results[:top_n]

    def recognize(
        self, card_image: np.ndarray, card_width: float | None = None
    ) -> IdentityResult:
        """识别一张卡片的材料身份，失败时保留状态与原因。

        card_width 语义见 rank：由 pipeline 按整帧卡片中位宽度传入。
        """
        ranked = self.rank(card_image, top_n=2, card_width=card_width)
        if not ranked:
            return IdentityResult(
                status=STATUS_FAILED,
                failure_reason="卡片图像为空，无法匹配模板",
            )
        best = ranked[0]
        second = ranked[1] if len(ranked) > 1 else TemplateMatch("", 0.0, 1.0)
        margin = best.score - second.score

        if best.score < self.score_ok:
            # 低分高分差通道：浅色/低纹理采集物（结晶花、杏黄贝等）与模板的
            # 绝对匹配分系统性偏低，但与次优模板分差很大，身份判定是明确的。
            # 这类卡片曾被误当擦边或非采集物丢弃，导致整项材料不进快照。
            # 分数达到弱阈值且与次优拉开足够差距即放行；实测零误纳非采集物。
            if best.score >= self.score_weak and margin >= self.margin_weak:
                return IdentityResult(
                    material_id=best.material_id,
                    confidence=round(best.score, 4),
                    status=STATUS_OK,
                )
            # 擦边区：分数够不上 ok，但明显高于真正非采集物的噪声水平，
            # 很可能是被亮背景反光/图标变化压低的采集物。标待复核而不是静默
            # 判成非采集物——后者会让整轮快照看起来 complete，却悄悄丢掉材料。
            # 不猜测 material_id，只把疑似模板与分数写进原因供审计。
            if best.score >= self.score_review:
                return IdentityResult(
                    material_id=None,
                    confidence=round(best.score, 4),
                    status=STATUS_NEEDS_REVIEW,
                    failure_reason=(
                        f"最高模板匹配分 {best.score:.3f} 落在擦边区 "
                        f"[{self.score_review:.2f}, {self.score_ok:.2f})，"
                        f"疑似 {best.material_id} 被反光/遮挡压低，待复核（未猜测身份）"
                    ),
                )
            # templates/ 已覆盖全部采集物：分数明显低于擦边下界说明这张卡
            # 是非采集物（药瓶、结晶等），不是识别失败，也不影响快照完整性。
            return IdentityResult(
                material_id=None,
                confidence=round(best.score, 4),
                status=STATUS_NOT_MATERIAL,
                failure_reason=(
                    f"最高模板匹配分 {best.score:.3f} 低于擦边下界 "
                    f"{self.score_review:.2f}，判定为非采集物（不参与统计）"
                ),
            )
        if margin < self.margin:
            return IdentityResult(
                material_id=None,
                confidence=round(best.score, 4),
                status=STATUS_NEEDS_REVIEW,
                failure_reason=(
                    f"模板匹配分 {best.score:.3f} 或与次优 {second.material_id} "
                    f"的分差 {margin:.3f} 不足"
                ),
            )
        return IdentityResult(
            material_id=best.material_id,
            confidence=round(best.score, 4),
            status=STATUS_OK,
        )
