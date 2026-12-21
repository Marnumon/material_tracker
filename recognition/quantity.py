"""材料数量识别（数量条数字字形匹配）。

为什么不用整图 OCR：
- RapidOCR 直接读数量条会漏字/反读（如 x17806 被读成 908）。
- 本模块把黑底数量条中的白色字符分割为单字形，用系统字体渲染的数字字形模板做匹配。
  游戏字体与 Verdana 的字形高度接近，跨两张截图（存在重叠行）结果完全一致。

约定：
- 只识别数量文本，不判断材料身份。
- 字符模板由字体渲染得到，不含任何截图坐标、数量答案或游戏数据。
- 低置信度时保留 needs_review / failed 状态和失败原因，不猜测数量。
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from models.schema import (
    STATUS_FAILED,
    STATUS_NEEDS_REVIEW,
    STATUS_OK,
    QuantityResult,
)

# 数量条位于卡片裁剪底部的相对区间，不含任何绝对像素坐标。
_BAND_BOTTOM_RATIO = 0.72
# 阈值 = 深色背景分位数 + (高亮分位数 - 深色背景分位数) * 该比例。
# 数量条上方可能带图标残片，中位数会被拉高；低分位数更接近纯黑背景。
_BACKGROUND_PERCENTILE = 10
_THRESHOLD_RATIO = 0.30
# 不同分辨率/截图方式下字体笔画抗锯齿程度不同：固定 0.30 阈值在局部
# 截图（数字约 21px）和手机横屏（约 17px）上会把笔画二值化得偏粗，
# 2/6 等字形被糊成 1/5；而全屏截图（数字约 19px，但更锐利/个别底边
# 略被裁）维持 0.30 才稳定。单看字形高度无法区分这两类（两者都低于
# 模板 30px 的 0.8 倍），因此改为对每张卡尝试多档相对阈值，按字形与
# 模板的匹配质量（最弱字形的分辨余量优先）连续选最可信的一档，不再
# 用整帧布尔开关。
_THRESHOLD_CANDIDATES = (0.30, 0.40, 0.50)
# 字符连通域的相对筛选条件。
_MIN_AREA_RATIO = 0.005
_MIN_HEIGHT_RATIO = 0.20
_LOWER_REGION_RATIO = 0.35
# 数量条两端的圆角边框在二值化后会形成细高的白色竖条（宽高比约 0.2~0.4），
# 容易被误当成一个数字，既读错位数又拉低置信度。真实数字/前缀宽高比 >=0.7，
# 用相对宽高比下限滤掉竖条；与绝对坐标无关，缩放后仍成立。
_MIN_GLYPH_ASPECT = 0.45
# 字形模板渲染参数。
_RENDER_SIZE = 40
_GLYPH_THRESHOLD = 60
# 单字形置信度阈值：真实帧上正确字形约 0.41~0.70，残缺/错配更低。
_GLYPH_OK = 0.30
_GLYPH_REVIEW = 0.20
# 任一数字字形低于该分数时，可能是边缘残片，整条数量标为待复核。
_GLYPH_WEAK = 0.35
# 同带字形高度一致性：真实字形高度接近（数字约 26px，x 约 18px = 0.69 倍），
# 卡片圆角露出的亮背景等碎块明显更矮（实测 7x14 = 0.54 倍），按本带字形高度
# 中位数的比例下限滤掉，避免被当成多出来的数字（如 x1572 读成 x15722）。
_MIN_RELATIVE_HEIGHT = 0.60
# 鼠标指针是纯白高亮块（255），真实数字字形最高约 238。
# 用高亮阈值 + 连通域面积识别数量条上的指针遮挡，避免把灰色数字误判成遮挡。
_CURSOR_BRIGHT = 245
_CURSOR_MIN_AREA_RATIO = 0.01
# 字形与模板的孔洞拓扑一致化：游戏字体较方粗，数字 6 顶部横笔与 5 几乎一样，
# 小字号（15x19）下字形与字体模板 5/6 的相关系数仅差 0.003~0.015，容易把 6 读成 5。
# 但 6 的下半环闭合（有 1 个内部孔洞）、5 下半左侧开口（无孔洞），拓扑稳定可分。
# 仅当最高分模板与字形孔洞数不一致、且存在孔洞数一致的近似并列候选（差距在
# 该容差内）时，改选孔洞一致的候选；其余情况完全保持原匹配结果与置信度。
_HOLE_TIE_MARGIN = 0.02
# 常见 Windows 字体路径；按优先级选择第一个存在的。
_FONT_CANDIDATES = (
    "C:/Windows/Fonts/verdana.ttf",
    "C:/Windows/Fonts/verdanab.ttf",
)


@dataclass
class GlyphMatch:
    """单个字符的匹配证据。"""

    char: str
    score: float
    x: int
    # 最佳字符相对最强同拓扑竞争字形的分差（越小越接近并列，
    # 说明该档阈值下这个字形的边界不清晰，读数不可靠）。
    margin: float = 0.0


def render_glyph_templates(
    font_path: str | None = None, render_size: int = _RENDER_SIZE
) -> dict[str, np.ndarray]:
    """用系统字体渲染 0-9 与 x 的二值字形模板。

    可通过 ``font_path`` 覆盖；渲染结果与截图内容无关，不含任何答案。
    """
    if font_path is None:
        font_path = next((p for p in _FONT_CANDIDATES if os.path.exists(p)), "")
        if not font_path:
            matches = glob.glob("C:/Windows/Fonts/verdana*.ttf")
            font_path = matches[0] if matches else ""
    if not font_path or not os.path.exists(font_path):
        raise FileNotFoundError("未找到 Verdana 字体，无法生成数字字形模板")

    font = ImageFont.truetype(font_path, render_size)
    templates: dict[str, np.ndarray] = {}
    for char in "x0123456789":
        image = Image.new("L", (80, 80), 0)
        draw = ImageDraw.Draw(image)
        draw.text((10, -5), char, font=font, fill=255)
        array = np.asarray(image)
        ys, xs = np.where(array > _GLYPH_THRESHOLD)
        if len(xs) == 0:
            continue
        templates[char] = array[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    if "x" not in templates or not any(ch in templates for ch in "0123456789"):
        raise ValueError("字体渲染出的字形模板不完整")
    return templates


def _enclosed_hole_count(mask: np.ndarray) -> int:
    """统计二值字形（前景 >127）内部被笔画完全包围的背景孔洞数量。

    只数不接触外边框的背景连通域：0 无孔洞、8 两个、6/9/0 一个。
    与具体像素尺寸、字体来源无关，只是拓扑特征。
    """
    foreground = (mask > 127).astype(np.uint8)
    if foreground.size == 0:
        return 0
    background = (1 - foreground).astype(np.uint8)
    height, width = foreground.shape[:2]
    count, _, stats, _ = cv2.connectedComponentsWithStats(background, 4)
    holes = 0
    for index in range(1, count):
        x, y, hole_w, hole_h, _ = (int(v) for v in stats[index])
        if (
            x > 0
            and y > 0
            and x + hole_w < width
            and y + hole_h < height
        ):
            holes += 1
    return holes


def _resolve_glyph_choice(
    scored: list[tuple[str, float, np.ndarray]], glyph: np.ndarray
) -> tuple[str, float]:
    """在字形模板匹配结果中选出最终字符（孔洞拓扑平局再判定）。

    取相关系数最高的模板；若它与字形的孔洞数不一致，而存在孔洞数一致、
    分差不超过 ``_HOLE_TIE_MARGIN`` 的候选，则改选该候选中分数最高者。
    这样 6/5 形状相近、分数几乎并列时用闭合环拓扑纠正，其他数字和
    分差明显的场景不受影响。
    """
    best_char, best_score, best_template = max(
        scored, key=lambda item: item[1]
    )
    glyph_holes = _enclosed_hole_count(glyph)
    if _enclosed_hole_count(best_template) == glyph_holes:
        return best_char, best_score
    consistent = [
        item
        for item in scored
        if item[1] >= best_score - _HOLE_TIE_MARGIN
        and _enclosed_hole_count(item[2]) == glyph_holes
    ]
    if not consistent:
        return best_char, best_score
    char, score, _ = max(consistent, key=lambda item: item[1])
    return char, score


def _selection_margin(
    scored: list[tuple[str, float, np.ndarray]],
    glyph: np.ndarray,
    chosen_char: str,
    chosen_score: float,
) -> float:
    """最佳字符相对最强同拓扑竞争字形的分差（越小越接近并列）。

    只与孔洞拓扑一致的字符比较：5/6 等形状相近但拓扑不同的对手已由
    ``_resolve_glyph_choice`` 的拓扑规则处理，不应把正确的拓扑纠正当成
    歧义；而同拓扑的近似并列（如 2 与 1 的分差 0.002）说明这一档阈值把
    字形二值化坏了，不能只凭最高分选中它。
    """
    glyph_holes = _enclosed_hole_count(glyph)
    rivals = [
        score
        for char, score, template in scored
        if char != chosen_char and _enclosed_hole_count(template) == glyph_holes
    ]
    if not rivals:
        return max(0.0, float(chosen_score))
    return max(0.0, float(chosen_score) - max(rivals))


def _quantity_band(card_image: np.ndarray) -> np.ndarray:
    """按相对位置取卡片底部数量条区域。"""
    if card_image is None or card_image.size == 0:
        return np.empty((0, 0, 3), dtype=np.uint8)
    top = int(card_image.shape[0] * _BAND_BOTTOM_RATIO)
    return card_image[top:, :]


def _gray_of(image: np.ndarray) -> np.ndarray:
    """BGR/灰度输入统一转灰度。"""
    return image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def _cursor_bright_boxes(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    """数量条内的纯白高亮块包围框 (x, y, w, h)。

    鼠标指针是纯白（>245），真实数字字形最高约 238。
    卡片底部圆角会露出场景亮背景（雪地/天空/强光），在裁剪框的左右边与
    底边相交处形成贴着两条边的亮块；它不是指针，需排除，否则会把正常
    读数对应的卡片误判成被遮挡。
    """
    bright = (gray > _CURSOR_BRIGHT).astype(np.uint8)
    if not bright.any():
        return []
    height, width = gray.shape[:2]
    count, _, stats, _ = cv2.connectedComponentsWithStats(bright, 8)
    min_area = gray.size * _CURSOR_MIN_AREA_RATIO
    boxes: list[tuple[int, int, int, int]] = []
    for index in range(1, count):
        x, y, bw, bh, area = (int(v) for v in stats[index])
        if area < min_area:
            continue
        touches_side = x <= 0 or x + bw >= width
        touches_bottom = y + bh >= height
        if touches_side and touches_bottom:
            # 卡片圆角外的亮背景，不是指针。
            continue
        boxes.append((x, y, bw, bh))
    return boxes


def cursor_occludes_quantity_band(card_image: np.ndarray) -> bool:
    """判断数量条是否被鼠标指针遮挡。

    不依赖截图绝对坐标：只看卡片底部数量条里的纯白高亮连通域。
    数字字形是灰色（本字体实测峰值约 238），指针箭头才是接近 255 的
    高亮块；因此该检测不会把正常数字误判成遮挡。
    """
    band = _quantity_band(card_image)
    if band.size == 0:
        return False
    return bool(_cursor_bright_boxes(_gray_of(band)))


def _cursor_hides_glyphs(
    gray_band: np.ndarray, glyphs: list[tuple[int, int, int, int, np.ndarray]]
) -> bool:
    """指针高亮块是否落进字形覆盖区域（可能遮住/粘连数字）。"""
    boxes = _cursor_bright_boxes(gray_band)
    if not boxes or not glyphs:
        return False
    left = min(glyph[0] for glyph in glyphs)
    right = max(glyph[0] + glyph[2] for glyph in glyphs)
    top = min(glyph[1] for glyph in glyphs)
    bottom = max(glyph[1] + glyph[3] for glyph in glyphs)
    for x, y, width, height in boxes:
        if x <= right and x + width >= left and y <= bottom and y + height >= top:
            return True
    return False


def _segment_glyphs(
    band: np.ndarray, threshold_ratio: float = _THRESHOLD_RATIO
) -> list[tuple[int, int, int, int, np.ndarray]]:
    """在数量条中分割白色字符，返回按 x 排序的 (x, y, w, h, 二值图)。"""
    gray = _gray_of(band)
    if gray.size == 0:
        return []
    background = float(np.percentile(gray, _BACKGROUND_PERCENTILE))
    highlight = float(np.percentile(gray, 95))
    threshold = int(
        max(40.0, background + (highlight - background) * threshold_ratio)
    )
    binary = (gray > threshold).astype(np.uint8) * 255
    count, _, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    min_area = max(20.0, binary.size * _MIN_AREA_RATIO)
    min_height = max(6.0, gray.shape[0] * _MIN_HEIGHT_RATIO)
    lower_start = gray.shape[0] * _LOWER_REGION_RATIO
    glyphs: list[tuple[int, int, int, int, np.ndarray]] = []
    band_height, band_width = binary.shape[:2]
    for index in range(1, count):
        x, y, width, height, area = (int(v) for v in stats[index])
        aspect = width / max(height, 1)
        # 卡片底部圆角会露出场景亮背景，形成同时贴着数量条侧边与底边的
        # 亮块（如左上角/右下角被裁进数量条的背景块），它不是字。
        corner_reveal = (
            (x <= 0 or x + width >= band_width) and y + height >= band_height
        )
        if (
            not corner_reveal
            and area >= min_area
            and height >= min_height
            and aspect >= _MIN_GLYPH_ASPECT
            and y >= lower_start
            and x + width <= binary.shape[1]
            and y + height <= binary.shape[0]
        ):
            glyphs.append((x, y, width, height, binary[y : y + height, x : x + width]))
    if glyphs:
        # 按本带字形高度中位数做相对过滤：圆角亮背景等碎块高度明显小于完整字形。
        heights = [item[3] for item in glyphs]
        min_full_height = float(np.median(heights)) * _MIN_RELATIVE_HEIGHT
        glyphs = [item for item in glyphs if item[3] >= min_full_height]
    glyphs.sort(key=lambda item: item[0])
    return glyphs


def _split_matches(
    matches: list[GlyphMatch],
) -> tuple[str, int | None, list[GlyphMatch], list[GlyphMatch]]:
    """按 x 前缀拆分匹配结果：返回（原始文本、前缀下标、数字、非数字）。"""
    raw_text = "".join(match.char for match in matches)
    prefix = next(
        (index for index, match in enumerate(matches) if match.char == "x"), None
    )
    tail = matches[prefix + 1 :] if prefix is not None else matches
    digits = [match for match in tail if match.char.isdigit()]
    stray = [match for match in tail if not match.char.isdigit()]
    return raw_text, prefix, digits, stray


class QuantityRecognizer:
    """用分割 + 字形模板匹配识别卡片数量。"""

    def __init__(
        self,
        font_path: str | None = None,
        glyph_templates: dict[str, np.ndarray] | None = None,
        band_ratio: float = _BAND_BOTTOM_RATIO,
        score_ok: float = _GLYPH_OK,
        score_review: float = _GLYPH_REVIEW,
    ) -> None:
        self.templates = (
            glyph_templates
            if glyph_templates is not None
            else render_glyph_templates(font_path)
        )
        self.band_ratio = band_ratio
        self.score_ok = score_ok
        self.score_review = score_review

    def _match_glyphs(self, glyphs) -> list[GlyphMatch]:
        """把分割出的字形逐一与所有模板比对，取最佳字符与分数。"""
        matches: list[GlyphMatch] = []
        for x, _, width, height, glyph in glyphs:
            scored: list[tuple[str, float, np.ndarray]] = []
            for char, template in self.templates.items():
                scaled = cv2.resize(
                    template, (width, height), interpolation=cv2.INTER_AREA
                )
                score = float(cv2.matchTemplate(glyph, scaled, cv2.TM_CCOEFF_NORMED)[0, 0])
                scored.append((char, score, scaled))
            best_char, best_score = _resolve_glyph_choice(scored, glyph)
            margin = _selection_margin(scored, glyph, best_char, best_score)
            matches.append(GlyphMatch(best_char, best_score, x, margin))
        return matches

    @staticmethod
    def _candidate_quality(matches: list[GlyphMatch]) -> tuple:
        """候选阈值的质量键：前缀完整、数字个数、最弱字形分辨余量。

        余量 = 最佳字符分数 - 最强同拓扑竞争字符分数。取最小值，是为了
        避免某个数字在最接近并列的阈值下被误读（例如 2 与 1 只差 0.002
        时读成 1），却因其他数字分数略高而被选中；绝对单字分作为次级，
        再比较均分与杂字。

        数字个数必须排在余量之前：过高的阈值会把末位数字打碎/滤掉，
        剩下的数字分辨余量反而更高（如 x3974 被读成 x397），若余量优先
        就会选中漏字的候选。前缀数字个数相同的候选之间再比较余量。
        余量都相同的旧构造（默认 0）仍会自然回退到按最弱单字分排序。
        """
        _, prefix, digits, stray = _split_matches(matches)
        has_prefix = 1 if prefix is not None else 0
        if digits:
            scores = [match.score for match in digits]
            min_score = min(scores)
            mean_score = sum(scores) / len(scores)
            min_margin = min(match.margin for match in digits)
        else:
            min_score = -1e6
            mean_score = -1e6
            min_margin = -1e6
        return (has_prefix, len(digits), min_margin, min_score, mean_score, -len(stray))

    def recognize(self, card_image: np.ndarray) -> QuantityResult:
        """识别一张卡片的数量；失败时保留状态与原因。

        对多档二值化阈值分别分割/匹配，选择字形匹配质量最高的结果；
        不再依赖调用方传入整帧类型的布尔开关，从而适配不同分辨率与
        截图缩放比例。
        """
        band = _quantity_band(card_image)
        if band.size == 0:
            return QuantityResult(
                status=STATUS_FAILED, failure_reason="卡片图像为空，无法读取数量条"
            )
        # band_ratio 可被注入（测试用），重新按实例比例截取。
        if self.band_ratio != _BAND_BOTTOM_RATIO and card_image.ndim >= 2:
            band = card_image[int(card_image.shape[0] * self.band_ratio) :, :]
        candidates: list[tuple[tuple, list, list[GlyphMatch]]] = []
        for ratio in _THRESHOLD_CANDIDATES:
            glyphs = _segment_glyphs(band, ratio)
            if not glyphs:
                continue
            matches = self._match_glyphs(glyphs)
            candidates.append((self._candidate_quality(matches), glyphs, matches))
        if not candidates:
            return QuantityResult(
                status=STATUS_FAILED,
                failure_reason="数量条中没有可分割的白色字符",
            )
        # 同分时保留候选顺序中更靠前（默认阈值）的结果，避免无谓改变。
        _, glyphs, matches = max(candidates, key=lambda item: item[0])

        raw_text, prefix, digits, stray = _split_matches(matches)
        if not digits:
            return QuantityResult(
                raw_text=raw_text,
                confidence=round(float(np.mean([m.score for m in matches])), 4),
                status=STATUS_FAILED,
                failure_reason="没有识别出数字字符",
            )

        string = "".join(match.char for match in digits)
        confidence = float(np.mean([m.score for m in digits]))
        # 前缀之前的字形属于图标残片/圆角亮块，不计入数量文本。
        raw = (
            "".join(match.char for match in matches[prefix:])
            if prefix is not None
            else f"(无x前缀){raw_text}"
        )
        if prefix is None:
            return QuantityResult(
                quantity=int(string),
                raw_text=raw,
                confidence=round(confidence, 4),
                status=STATUS_NEEDS_REVIEW,
                failure_reason="未识别到 x 前缀，数字仅部分可见",
            )
        if stray:
            return QuantityResult(
                quantity=int(string),
                raw_text=raw,
                confidence=round(confidence, 4),
                status=STATUS_NEEDS_REVIEW,
                failure_reason=(
                    f"数量条中出现非数字字形（{''.join(m.char for m in stray)}），"
                    "疑似字形粘连或残片，待复核"
                ),
            )
        if _cursor_hides_glyphs(_gray_of(band), glyphs):
            return QuantityResult(
                quantity=int(string),
                raw_text=raw,
                confidence=round(confidence, 4),
                status=STATUS_NEEDS_REVIEW,
                failure_reason="鼠标指针遮挡数字区域，读数可能缺位，待复核",
            )
        if confidence < self.score_review:
            return QuantityResult(
                raw_text=raw,
                confidence=round(confidence, 4),
                status=STATUS_FAILED,
                failure_reason=f"字形匹配均分 {confidence:.3f} 过低",
            )
        if confidence < self.score_ok or any(
            match.score < _GLYPH_WEAK for match in digits
        ):
            return QuantityResult(
                quantity=int(string),
                raw_text=raw,
                confidence=round(confidence, 4),
                status=STATUS_NEEDS_REVIEW,
                failure_reason=(
                    f"字形匹配均分 {confidence:.3f} 不足或存在低置信度单字"
                ),
            )
        return QuantityResult(
            quantity=int(string),
            raw_text=raw,
            confidence=round(confidence, 4),
            status=STATUS_OK,
        )
