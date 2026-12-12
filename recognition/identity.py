"""阶段 3：材料身份识别（图标模板匹配）。

约定：
- material_id 直接使用 ``templates/`` 下模板文件的中文文件名（不含扩展名）：
  用户已确认该命名由本人维护，作为稳定材料 id。
- 身份不由 OCR 文字决定；OCR 只负责数量条文字。这里只做图像匹配。
- 模板库已覆盖全部采集物：分数低于 ok 阈值的卡片判为 not_material
  （非采集物，如药瓶），不进入统计、不算识别失败；
  只有图像为空等真正错误才标 failed。分数够但与次优接近时标 needs_review。
- 不依赖任何真实截图像素坐标；尺度搜索是模板自身的相对缩放。
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass

import cv2
import numpy as np

from models.schema import (
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_NOT_MATERIAL,
    STATUS_OK,
    IdentityResult,
)

# 模板相对缩放搜索。真实卡片与模板尺寸接近，少量相对缩放即可覆盖采集差异。
_TEMPLATE_SCALES = (0.85, 0.90, 0.95, 1.00, 1.05, 1.10, 1.15, 1.20, 1.30)
# 分数阈值：真实帧上正确匹配普遍 >=0.87，错配/残缺通常 <0.75。
_SCORE_OK = 0.85
_SCORE_REVIEW = 0.70
# 与次优模板过于接近时标为待复核，避免把相似图标强行判为某个材料。
_MARGIN_OK = 0.08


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

    返回 ``(material_id, BGR 图像)`` 列表。material_id 为文件名主干；
    ``data/extracted_templates/`` 等临时图片不在该目录中，不会被加载。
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
        templates_dir: str = "templates",
        templates: list[tuple[str, np.ndarray]] | None = None,
        scores: tuple[float, float] = (_SCORE_OK, _SCORE_REVIEW),
        margin: float = _MARGIN_OK,
        scales: tuple[float, ...] = _TEMPLATE_SCALES,
    ) -> None:
        self._items = templates if templates is not None else load_templates(templates_dir)
        if not self._items:
            raise ValueError(f"没有可用模板：{templates_dir}")
        self.score_ok, self.score_review = scores
        self.margin = margin
        self.scales = scales

    def rank(self, card_image: np.ndarray, top_n: int = 2) -> list[TemplateMatch]:
        """返回按匹配分降序排列的模板证据。

        模板作为匹配核在卡片裁剪内滑动，因此不要求 bbox 精确对齐图标；
        缩放搜索只作用于模板自身，不含任何截图绝对坐标。
        """
        if card_image is None or card_image.size == 0:
            return []
        card = (
            cv2.cvtColor(card_image, cv2.COLOR_GRAY2BGR)
            if card_image.ndim == 2
            else card_image
        )
        results: list[TemplateMatch] = []
        for material_id, template in self._items:
            tpl = (
                cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)
                if template.ndim == 2
                else template
            )
            best_score, best_scale = -1.0, 1.0
            for scale in self.scales:
                scaled = cv2.resize(
                    tpl,
                    None,
                    fx=scale,
                    fy=scale,
                    interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC,
                )
                if (
                    scaled.shape[0] > card.shape[0]
                    or scaled.shape[1] > card.shape[1]
                ):
                    continue
                response = cv2.matchTemplate(card, scaled, cv2.TM_CCOEFF_NORMED)
                _, maximum, _, _ = cv2.minMaxLoc(response)
                if maximum > best_score:
                    best_score, best_scale = float(maximum), scale
            results.append(TemplateMatch(material_id, best_score, best_scale))
        results.sort(key=lambda item: item.score, reverse=True)
        return results[:top_n]

    def recognize(self, card_image: np.ndarray) -> IdentityResult:
        """识别一张卡片的材料身份，失败时保留状态与原因。"""
        ranked = self.rank(card_image, top_n=2)
        if not ranked:
            return IdentityResult(
                status=STATUS_FAILED,
                failure_reason="卡片图像为空，无法匹配模板",
            )
        best = ranked[0]
        second = ranked[1] if len(ranked) > 1 else TemplateMatch("", 0.0, 1.0)
        margin = best.score - second.score

        # templates/ 已覆盖全部采集物：匹配不上任何模板说明这张卡是背包里的
        # 非采集物（药瓶、结晶等），不是识别失败，也不该让库存快照变不完整。
        if best.score < self.score_ok:
            return IdentityResult(
                material_id=None,
                confidence=round(best.score, 4),
                status=STATUS_NOT_MATERIAL,
                failure_reason=(
                    f"最高模板匹配分 {best.score:.3f} 低于采集物阈值 "
                    f"{self.score_ok:.2f}，判定为非采集物（不参与统计）"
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
