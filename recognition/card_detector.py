"""阶段 2：背包材料卡片检测（网格驱动，不依赖固定坐标或固定卡片尺寸）。

思路：
1. 用 Canny 边缘的行列投影找周期性结构，自相关估计行列间距。
2. 用投影能量选择网格相位，得到整幅图的网格线。
3. 在每个网格单元内按边缘强度细化卡片边界，输出候选卡片。

限制（尚未验证真实识别可靠性）：
- 只检测“看起来像卡片”的网格单元，不判断材料是什么，也不读数量。
- 残缺卡片（贴图像边界）标记为 needs_review，不参与后续汇总。
- 纹理过弱的单元标记为 empty，不当作识别失败。
- 参数中的比例均为相对量，随图像尺寸缩放；没有针对某张截图的坐标常量。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

STATUS_OK = "ok"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_EMPTY = "empty"

_MIN_LAG_RATIO = 0.03
_MAX_LAG_RATIO = 0.35
_SMOOTH_RATIO = 0.002
_EDGE_ZONE_RATIO = 0.30
_TEXTURE_EMPTY_RATIO = 0.20
_TEXTURE_REVIEW_RATIO = 0.50
_CONFIDENCE_REVIEW = 0.35
_REGION_DENSITY_RATIO = 0.60
# 核心列两侧允许保留锚点数达到峰值一半的相邻列：材料列首尾常因卡片颜色偏暗
# 少一两个锚点，但详情面板/图标栏几乎没有锚点，不会被纳入。
_REGION_EDGE_RATIO = 0.50
# 行方向没有详情面板混入的问题，边缘行常因残缺候选偏少，
# 用更宽松的阈值避免把底部有效卡片行判到区域外。
_REGION_ROW_DENSITY_RATIO = 0.40
# 背包卡片是浅色底，详情面板是深色底。用候选框内亮度做区域锚定，
# 比固定 confidence 阈值更稳健（confidence 受边缘对比度影响，跨图不可比）。
_REGION_LUMINANCE_PERCENTILE = 75
_REGION_LUMINANCE_RATIO = 0.70
# 材料卡片是"高大于宽"的浅色块；左侧图标栏、右侧空白栏的顶部 UI 元素
# 常是宽扁形。用 h/w 作为形状锚定，与亮度一起排除非材料候选。
_REGION_CARD_MIN_ASPECT = 0.80
_HARMONIC_RATIO = 0.75

# 网格地基：用卡片自身颜色结构定位，不依赖背景亮度。
# 背景可能是任意地图/画面的任意颜色，亮度谷会把相位拉到左侧图标栏或
# 背景纹理上。卡片图标区是浅米色（HSV 高 V、低 S），在任意背景下都稳定。
_CARD_V_MIN = 185          # 卡片浅色区的亮度下限（HSV V，0-255）
_CARD_S_MAX = 75           # 卡片浅色区的饱和度上限（米/灰/白均低饱和）
# 卡片底色是暖米色（OpenCV H 约 15~30），雪地/蓝天是冷色（H 约 100+）。
# 只看 V/S 会把高亮低饱和的雪地当成卡片，令连通块合并、行周期失效。
_CARD_H_MAX = 45           # 暖色/中性色上限；灰度图 H=0 天然满足
_CARD_H_WRAP_MIN = 170      # 红色环绕段也视为暖色
_CLOSE_W_RATIO = 1 / 300   # 形态学闭合核宽，按图宽比例
_CLOSE_H_RATIO = 1 / 200   # 形态学闭合核高，按图高比例
# 块宽/高占图比例。局部截图只裁剪材料区域、画面里几乎没有界面留白时，
# 卡片块占画面比例会远高于全屏截图（例如 2 行截图里块高占比约 0.35，
# 单行截图可到 0.7）；上限放宽，再靠高宽比与周期投票排除非卡片噪声。
_BLK_W_RANGE = (0.03, 0.35)   # 卡片块宽占图宽比例（兼容高分辨率真实图与合成图）
_BLK_H_RANGE = (0.02, 0.95)   # 卡片块高占图高比例
_BLK_ASPECT_RANGE = (0.4, 1.2) # 卡片块高宽比
# 周期占图比例。局部截图只有 2~3 行/列时，周期可占画面一半以上。
_COL_PERIOD_RANGE = (0.04, 0.60)  # 列间距占图宽比例
_ROW_PERIOD_RANGE = (0.04, 0.95)  # 行间距占图高比例
_GRID_TOL_RATIO = 0.065       # 块中心距网格线多少算「对齐」，按周期比例
# 局部截图会把卡片贴边裁切：卡片本身延伸到图像边界时，Canny 在图像边框上
# 不产生边缘，细化会误抓内部图标边缘使框缩窄。若图像边界与细化边之间的
# 条带里卡片色占比足够高，说明该卡片确实延伸到边界，把边吸附回图像边界。
_SNAP_STRIP_MASK_RATIO = 0.25
_SNAP_STRIP_MAX_RATIO = 0.35

# 同一帧内材料卡尺寸一致；被 UI 箭头/悬浮物遮挡时检测框会明显变小。
# 用同帧完整卡的中位数尺寸作基准，低于该比例视为残缺观察。
_TRUNCATED_SIZE_RATIO = 0.88
# 数量条行判定：行内深色像素（灰度 < 70）的占比。
# - 上限：纯背景铺满整行（≈1.0）不算数量条行。
# - 下限：数量条底色行接近 1.0，但数字横笔占满大半栏宽的行会低到约 0.20
#   （实测最小 0.20~0.22）。旧下限 0.40 会把数字底部横笔所在行误判为
#   "已离开数量条"而提前截断 bbox，切掉数字下半截，导致字形结构性错读
#   （真实样本 x28016 被读成 x78034）。放宽到 0.18 以覆盖完整数量条。
_BAR_DARK_MAX = 70
_BAR_ROW_MIN_RATIO = 0.18
_BAR_ROW_MAX_RATIO = 0.98


@dataclass
class CardCandidate:
    """一张检测到的材料卡片候选，不是识别结论。"""

    bbox: tuple[int, int, int, int]
    row: int
    col: int
    confidence: float
    status: str
    complete: bool
    failure_reason: str = ""
    truncated: bool = False  # 尺寸明显小于同帧基准，疑似被遮挡/截断


@dataclass
class BackpackRegion:
    """从卡片候选密度推断出的背包区域，不是固定屏幕坐标。"""

    bbox: tuple[int, int, int, int]
    col_range: tuple[int, int]
    row_range: tuple[int, int]
    confidence: float


@dataclass
class GridInfo:
    """从图像统计出的网格参数。"""

    x_lines: list[int]
    y_lines: list[int]
    x_period: int
    y_period: int
    x_period_score: float
    y_period_score: float


def _card_color_mask(gray_or_bgr: np.ndarray) -> np.ndarray:
    """提取卡片图标区的浅色（高亮低饱和）区域为二值 mask。

    输入可以是 BGR 或灰度。    灰度图视为 V=S=0，天然满足浅色条件，
    使合成测试仍可用中性灰卡片。真实截图用 HSV 的 V/S/H 判断：
    卡片是暖米色，雪地/蓝天虽亮且低饱和但色相偏冷，必须排除。
    """
    if gray_or_bgr.ndim == 2:
        return np.full(gray_or_bgr.shape, 255, dtype=np.uint8)
    hsv = cv2.cvtColor(gray_or_bgr, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm = (h <= _CARD_H_MAX) | (h >= _CARD_H_WRAP_MIN)
    return (
        (v > _CARD_V_MIN) & (s < _CARD_S_MAX) & warm
    ).astype(np.uint8) * 255


def _card_blocks(mask: np.ndarray) -> list[tuple[float, float]]:
    """用连通域找出疑似卡片图标区，返回各块的 (中心 x, 中心 y)。

    形态学闭合先连接被图标/数量条打断的浅色区；再按尺寸与高宽比过滤，
    排除白云、UI 条、面板文字等噪声块。所有阈值均为相对量。
    """
    h, w = mask.shape
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (max(5, int(w * _CLOSE_W_RATIO)), max(5, int(h * _CLOSE_H_RATIO))),
    )
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    n, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    blocks: list[tuple[float, float]] = []
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        if not (_BLK_W_RANGE[0] < bw / w < _BLK_W_RANGE[1]):
            continue
        if not (_BLK_H_RANGE[0] < bh / h < _BLK_H_RANGE[1]):
            continue
        if not (_BLK_ASPECT_RANGE[0] < bh / max(1, bw) < _BLK_ASPECT_RANGE[1]):
            continue
        blocks.append((x + bw / 2, y + bh / 2))
    return blocks


def _period_from_differences(values: list[float], low: int, high: int) -> int:
    """用候选中心两两差分的直方图投票估计网格周期。

    真卡片落在等间距网格上，其间距会聚成尖峰；随机噪声（白云等）的
    差分分散，不会形成峰。因此比投影自相关更抗背景/噪声干扰。
    """
    vals = sorted(values)
    diffs = [
        vals[j] - vals[i]
        for i in range(len(vals))
        for j in range(i + 1, len(vals))
        if low <= vals[j] - vals[i] <= high
    ]
    if not diffs:
        return 0
    hist, edges = np.histogram(diffs, bins=np.arange(low, high + 1, 1))
    hist = cv2.GaussianBlur(hist.astype(np.float32).reshape(-1, 1), (1, 5), 0).ravel()
    return int(edges[int(np.argmax(hist))])


def _grid_phase(values: list[float], period: int) -> int:
    """定网格相位：取让最多候选中心落在同一等间距网格上的相位。

    相位定义在「卡片中心」上（不是缝隙）；调用方需回退半周期才能得到
    落在缝隙的网格线。用网格一致性而非亮度谷，因此不受背景颜色影响。
    """
    tol = max(3, int(period * _GRID_TOL_RATIO))
    best_score, best_phase = -np.inf, 0
    for phase in range(period):
        resid = [min((v - phase) % period, (phase - v) % period) for v in values]
        inside = [r for r in resid if r <= tol]
        score = len(inside) - sum(inside) / tol
        if score > best_score:
            best_score, best_phase = score, phase
    return best_phase


def _card_grid_lines(image: np.ndarray) -> tuple[list[int], list[int], int, int]:
    """从卡片自身结构生成网格线，返回 (xs, ys, x_period, y_period)。

    无法可靠定位时返回空线列表，由调用方降级。网格线落在卡片缝隙
    （相位回退半周期），供 detect_cards 逐单元细化卡片边界。
    """
    h, w = image.shape[:2]
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blocks = _card_blocks(_card_color_mask(image))
    if len(blocks) < 4:
        return [], [], 0, 0
    xs = [b[0] for b in blocks]
    ys = [b[1] for b in blocks]
    px = _period_from_differences(
        xs, int(w * _COL_PERIOD_RANGE[0]), int(w * _COL_PERIOD_RANGE[1])
    )
    py = _period_from_differences(
        ys, int(h * _ROW_PERIOD_RANGE[0]), int(h * _ROW_PERIOD_RANGE[1])
    )
    # 单行/单列局部截图没有同行（同列）中心差，无法各自求周期；
    # 背包卡片网格横纵间距一致，用另一轴周期补齐。
    if px < 4 and py >= 4:
        px = py
    if py < 4 and px >= 4:
        py = px
    if px < 4 or py < 4:
        return [], [], px, py
    phx, phy = _grid_phase(xs, px), _grid_phase(ys, py)
    xs_lines = list(range(phx - px // 2, w, px))
    ys_lines = list(range(phy - py // 2, h, py))
    return xs_lines, ys_lines, px, py


def _smooth(profile: np.ndarray, length: int) -> np.ndarray:
    """按图像尺寸比例确定平滑窗口，避免固定像素参数。"""
    k = max(3, int(length * _SMOOTH_RATIO))
    if k % 2 == 0:
        k += 1
    return cv2.GaussianBlur(profile.astype(np.float32), (k, 1), 0).ravel()


def _deharmonic(best: int, acf: np.ndarray, lo: int) -> tuple[int, float]:
    """若全局最大峰落在倍频，降到存在接近峰的最小子周期。

    acf[lag - lo] 为 lag 处的自相关值。缩放后插值会让基频分数略低于
    倍频（2P），直接取全局最大会误判为 2P。
    """
    best_score = float(acf[best - lo])
    for div in (2, 3, 4):
        sub = best / div
        if sub < lo:
            continue
        si = int(round(sub)) - lo
        window = acf[max(0, si - 2) : min(acf.size, si + 3)]
        if window.size and float(window.max()) >= best_score * _HARMONIC_RATIO:
            best = int(round(sub))
            best_score = float(window.max())
    return best, best_score


def _dominant_period(profile: np.ndarray) -> tuple[int, float]:
    """用自相关估计主导周期，并对倍频降阶，返回 (周期, score)。"""
    n = len(profile)
    v = profile.astype(np.float64) - profile.mean()
    lo = max(4, int(n * _MIN_LAG_RATIO))
    hi = min(max(lo + 1, int(n * _MAX_LAG_RATIO)), n - 1)
    acf = np.array([float(np.dot(v[: n - lag], v[lag:]) / (n - lag)) for lag in range(lo, hi)])
    if acf.size == 0:
        return lo, 0.0
    best = int(np.argmax(acf)) + lo
    return _deharmonic(best, acf, lo)


def _phase_from_valley(
    brightness: np.ndarray, period: int, tol: float = 2.0
) -> int:
    """用亮度投影的"谷"确定网格相位。

    卡片底是浅色、卡片之间的缝隙是深色，因此缝隙落在亮度投影的低谷。
    Canny 边缘投票会被卡片内部图标的强边缘带偏（真实帧上相位差约半格），
    亮度谷则稳定对应卡片边界。低谷常是一段平局，取该段加权中心以避免
    平滑窗口造成的整体偏移。
    """
    sm = _smooth(brightness, len(brightness))
    n = len(sm)
    scores = []
    for phase in range(period):
        idx = np.arange(phase, n, period)
        if idx.size < 3:
            continue
        scores.append(float(np.median(sm[idx])))
    if not scores:
        return 0
    scores_arr = np.array(scores)
    low = float(scores_arr.min())
    candidates = [p for p, s in enumerate(scores) if s <= low + tol]
    if not candidates:
        return int(np.argmin(scores_arr))

    # 环形归并连续相位段
    ordered = sorted(candidates)
    groups: list[list[int]] = []
    current = [ordered[0]]
    for p in ordered[1:]:
        if p - current[-1] <= 2:
            current.append(p)
        else:
            groups.append(current)
            current = [p]
    groups.append(current)
    if len(groups) > 1 and groups[0][0] == 0 and groups[-1][-1] == period - 1:
        groups = [groups[-1] + groups[0]] + groups[1:-1]

    best_group = min(groups, key=lambda g: min(scores[p] for p in g))
    weights = np.array([1.0 / (scores[p] - low + 0.5) for p in best_group])
    return int(round(np.average(best_group, weights=weights))) % period


def _lines_from_profiles(
    edge_profile: np.ndarray, brightness_profile: np.ndarray
) -> tuple[list[int], int, float]:
    """用边缘投影估周期、亮度谷定相位生成网格线。

    网格线应落在卡片之间的缝隙（亮度谷）。亮度谷本身由图像内容决定，
    随平移/缩放一起变化，因此不需要再吸附到 Canny 边缘——后者会把线
    拉到卡片内部图标的强边缘上，反而造成半格错位。
    """
    smoothed_edges = _smooth(edge_profile, len(edge_profile))
    period, score = _dominant_period(smoothed_edges)
    phase = _phase_from_valley(brightness_profile, period)
    return list(range(phase, len(edge_profile), period)), period, score


def detect_grid_lines(image: np.ndarray) -> GridInfo:
    """检测图像中的主导网格线。输入为 BGR 或灰度 numpy 数组。

    网格地基是卡片自身的浅色结构，而非背景亮度：背景可能是任意地图/
    画面的任意颜色，亮度谷会把相位拉到图标栏或背景纹理上。先用卡片
    连通域的差分投票定周期、网格一致性定相位；卡片块不足时降级到旧
    的边缘自相关 + 亮度谷方法。
    """
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    xs, ys, px, py = _card_grid_lines(image)
    if xs and ys and px >= 4 and py >= 4:
        return GridInfo(xs, ys, px, py, 1.0, 1.0)
    # 降级：卡片色结构不可辨时，仍用投影法给出可用网格。已知限制：
    # 整幅画面为纯净浅色、浅卡片与背景同色时此路径相位可能受背景影响；
    # 真实背包界面必有深色 UI 面板，浅背景不会铺满全屏，主路径通常生效。
    edges = cv2.Canny(gray, 50, 150)
    brightness_x = gray.mean(axis=0).astype(np.float64)
    brightness_y = gray.mean(axis=1).astype(np.float64)
    fx, x_period, x_score = _lines_from_profiles(edges.sum(axis=0), brightness_x)
    fy, y_period, y_score = _lines_from_profiles(edges.sum(axis=1), brightness_y)
    return GridInfo(fx, fy, x_period, y_period, x_score, y_score)


def _outer_strong_edge(profile: np.ndarray, start: int, end: int, first: bool) -> int:
    """在区间内取最外侧的显著边缘，避免把内部纹理当成卡片边界。"""
    start = max(0, min(start, len(profile) - 1))
    end = max(start + 1, min(end, len(profile)))
    segment = profile[start:end]
    threshold = max(float(np.median(segment)) * 2.0, float(segment.max()) * 0.4)
    hits = np.where(segment >= threshold)[0] + start
    if len(hits) == 0:
        return start + int(np.argmax(segment))
    return int(hits[0] if first else hits[-1])


def _refine_bbox(cell_edges: np.ndarray) -> tuple[tuple[int, int, int, int], float] | None:
    """在单个网格单元内细化卡片边界，返回 (bbox, 置信度)。"""
    h, w = cell_edges.shape
    if h < 8 or w < 8:
        return None
    vp = cell_edges.sum(axis=0).astype(np.float32)
    hp = cell_edges.sum(axis=1).astype(np.float32)
    zone_x = max(1, int(w * _EDGE_ZONE_RATIO))
    zone_y = max(1, int(h * _EDGE_ZONE_RATIO))
    margin_x = max(1, int(w * 0.02))
    margin_y = max(1, int(h * 0.02))
    left = _outer_strong_edge(vp, margin_x, zone_x, first=True)
    right = _outer_strong_edge(vp, w - zone_x, w - margin_x, first=False)
    top = _outer_strong_edge(hp, margin_y, zone_y, first=True)
    bottom = _outer_strong_edge(hp, h - zone_y, h - margin_y, first=False)
    if right - left < 4 or bottom - top < 4:
        return None
    # left/right/top/bottom 本身就是边缘像素位置，强度应取该位置；
    # 取 -1 会拿到边缘内侧的弱值，错误压低置信度。
    strengths = [vp[left], vp[right], hp[top], hp[bottom]]
    baseline = float(np.median(np.concatenate([vp, hp]))) + 1e-6
    confidence = float(min(strengths) / baseline)
    return (left, top, right, bottom), confidence


def _snap_bbox_to_frame_border(
    bbox: tuple[int, int, int, int],
    cell: tuple[int, int, int, int],
    card_mask: np.ndarray | None,
) -> tuple[int, int, int, int]:
    """卡片紧贴图像边界但边缘细化因无 Canny 边框而内缩时，把边吸附回边界。

    只检查图像边界一侧，且要求边界到细化边之间的条带里卡片浅色占比达到
    阈值（排除把背景间隙吸进框里）。card_mask 为 None（灰度图）时不处理。
    """
    if card_mask is None:
        return bbox
    x1, y1, x2, y2 = bbox
    ax0, ay0, ax1, ay1 = cell
    height, width = card_mask.shape[:2]

    def _card_fraction(patch: np.ndarray) -> float:
        return float((patch > 0).mean()) if patch.size else 0.0

    if (
        ax0 <= 0
        and 0 < x1 <= (x2 - x1) * _SNAP_STRIP_MAX_RATIO
        and _card_fraction(card_mask[y1:y2, 0:x1]) >= _SNAP_STRIP_MASK_RATIO
    ):
        x1 = 0
    if (
        ax1 >= width
        and x2 < width
        and 0 < width - x2 <= (x2 - x1) * _SNAP_STRIP_MAX_RATIO
        and _card_fraction(card_mask[y1:y2, x2:width]) >= _SNAP_STRIP_MASK_RATIO
    ):
        x2 = width
    if (
        ay0 <= 0
        and 0 < y1 <= (y2 - y1) * _SNAP_STRIP_MAX_RATIO
        and _card_fraction(card_mask[0:y1, x1:x2]) >= _SNAP_STRIP_MASK_RATIO
    ):
        y1 = 0
    if (
        ay1 >= height
        and y2 < height
        and 0 < height - y2 <= (y2 - y1) * _SNAP_STRIP_MAX_RATIO
        and _card_fraction(card_mask[y2:height, x1:x2]) >= _SNAP_STRIP_MASK_RATIO
    ):
        y2 = height
    return (x1, y1, x2, y2)


def _extend_to_quantity_band(
    gray: np.ndarray, bbox: tuple[int, int, int, int], cell_bottom: int
) -> tuple[int, int, int, int]:
    """把卡片底边扩展到黑底数量条的底部。

    真实卡片 = 图标区 + 底部深色数量条。边缘细化只找到图标底边，
    数量条是深色、其底缘在 Canny 中不明显，容易漏掉；若 bbox 下方直到
    cell 底边之间存在高占比深色行，就把它纳入卡片。
    深色占比阈值是相对量，不含任何固定像素位置或尺寸。
    """
    x1, y1, x2, y2 = bbox
    limit = min(cell_bottom, gray.shape[0])
    if y2 >= limit or x2 <= x1:
        return bbox
    # 数量条紧贴卡片底，必然延伸到 cell 底边附近；只在该条件成立时扩展，
    # 避免把卡片图标内部的深色线条误当成数量条。
    near_bottom_start = y2 + max(1, int((limit - y2) * 0.4))
    last_dark = y2
    for y in range(y2, limit):
        row = gray[y, x1:x2]
        if row.size == 0:
            continue
        dark_ratio = float((row < _BAR_DARK_MAX).mean())
        # 数量条是黑底白字：深色占比高但被白色文字打断（<0.98）；数字横笔
        # 所在行占比可降到约 0.20。纯背景铺满整行（≈1.0）或已离开数量条
        # 的亮行（≈0.0）都不满足，据此排除背景被误当成数量条。
        if _BAR_ROW_MIN_RATIO <= dark_ratio < _BAR_ROW_MAX_RATIO:
            last_dark = y + 1
    if last_dark < near_bottom_start:
        return bbox
    return (x1, y1, x2, max(y2, last_dark))


def flag_truncated_cards(candidates: list[CardCandidate]) -> list[CardCandidate]:
    """按同帧完整卡尺寸基准，标记疑似被遮挡/截断的检测框。

    不修改识别状态：残缺观察仍然可以识别身份和数量，但跨帧关联会优先
    采用未被标记的观察。这样既能消解冲突，也不会在没有完整帧证据时
    凭空改写或丢弃读数。
    """
    sizes = [
        (c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1])
        for c in candidates
        if c.complete
    ]
    if not sizes:
        return candidates
    median_w = float(np.median([size[0] for size in sizes]))
    median_h = float(np.median([size[1] for size in sizes]))
    if median_w <= 0 or median_h <= 0:
        return candidates

    result: list[CardCandidate] = []
    for card in candidates:
        width = card.bbox[2] - card.bbox[0]
        height = card.bbox[3] - card.bbox[1]
        if card.complete and (
            width < median_w * _TRUNCATED_SIZE_RATIO
            or height < median_h * _TRUNCATED_SIZE_RATIO
        ):
            reason = "卡片尺寸明显小于同帧基准，疑似残缺/遮挡"
            result.append(
                CardCandidate(
                    bbox=card.bbox,
                    row=card.row,
                    col=card.col,
                    confidence=card.confidence,
                    status=card.status,
                    complete=card.complete,
                    failure_reason=(
                        f"{reason}；{card.failure_reason}"
                        if card.failure_reason
                        else reason
                    ),
                    truncated=True,
                )
            )
        else:
            result.append(card)
    return result


def _normalize_card_columns(
    raw: list[tuple[int, int, tuple[int, int, int, int], float, float, bool]],
) -> list[tuple[int, int, tuple[int, int, int, int], float, float, bool]]:
    """用同帧整列共识纠正单格左右边界细化偏差。

    同一帧同一列的卡片左右边界必然一致，且全帧卡片等宽。但 `_refine_bbox`
    逐格独立挑最外侧强边缘：图标强边缘会抢占真实边界，使个别格子的裁剪框
    明显缩窄（真实帧宽度 114~159，正常 171），裁掉图标或数量数字的一部分，
    造成身份匹配分骤降甚至被判非采集物、数量末位被切而读错。
    这里按整列中位数回填左右边界，只修正位置估计，不改任何识别阈值；
    宽度基准取同帧卡片自身宽度分布，不含固定坐标或固定像素尺寸。
    """
    widths = sorted(c[2][2] - c[2][0] for c in raw)
    if not widths:
        return raw
    # 宽度基准取偏宽一侧的中位数：误缩进的窄框只会落在少数格子上，不拉低基准。
    pivot = widths[int(len(widths) * 0.6)]
    wide = [width for width in widths if width >= pivot]
    card_width = int(round(float(np.median(wide))))
    if card_width < 8:
        return raw
    samples: dict[int, list[float]] = {}
    for _, col, bbox, _, _, _ in raw:
        values = samples.setdefault(col, [])
        values.append(float(bbox[0]))
        # 右边界减去基准宽度，同样是对左边界的一次独立估计。
        values.append(float(bbox[2] - card_width))
    left_by_col = {
        col: int(round(float(np.median(values)))) for col, values in samples.items()
    }
    result = []
    for row, col, bbox, confidence, texture, complete in raw:
        left = left_by_col[col]
        right = left + card_width
        result.append(
            (row, col, (left, bbox[1], right, bbox[3]), confidence, texture, complete)
        )
    return result


def detect_cards(
    image: np.ndarray,
    grid: GridInfo | None = None,
    region: BackpackRegion | None = None,
) -> list[CardCandidate]:
    """检测所有网格单元中的卡片候选。"""
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    grid = grid or detect_grid_lines(image)
    edges = cv2.Canny(gray, 50, 150)
    card_mask = _card_color_mask(image) if image.ndim == 3 else None

    # 补上图像边界，使被截断的首末行/列也能作为残缺候选出现
    xs = [0] + [x for x in grid.x_lines if 0 < x < w] + [w]
    ys = [0] + [y for y in grid.y_lines if 0 < y < h] + [h]

    raw: list[tuple[int, int, tuple[int, int, int, int], float, float, bool]] = []

    for row, (y0, y1) in enumerate(zip(ys, ys[1:])):
        for col, (x0, x1) in enumerate(zip(xs, xs[1:])):
            if x0 >= w or y0 >= h or x1 <= 0 or y1 <= 0:
                continue
            ax0, ay0 = max(0, x0), max(0, y0)
            ax1, ay1 = min(w, x1), min(h, y1)
            if ax1 - ax0 < 8 or ay1 - ay0 < 8:
                continue
            cell_edges = edges[ay0:ay1, ax0:ax1]
            refined = _refine_bbox(cell_edges)
            if refined is None:
                continue
            (lx, ly, rx, ry), confidence = refined
            bbox = (ax0 + lx, ay0 + ly, ax0 + rx, ay0 + ry)
            bbox = _extend_to_quantity_band(gray, bbox, ay1)
            bbox = _snap_bbox_to_frame_border(bbox, (ax0, ay0, ax1, ay1), card_mask)
            texture = float(cell_edges[ly:ry, lx:rx].mean())
            if region is not None:
                cx = (bbox[0] + bbox[2]) / 2
                cy = (bbox[1] + bbox[3]) / 2
                rx1, ry1, rx2, ry2 = region.bbox
                if not (rx1 <= cx <= rx2 and ry1 <= cy <= ry2):
                    continue
            # 是否被图像边界裁掉：先按检测框是否贴图像边标记，后面再结合
            # 同帧尺寸判断是"紧贴边界但完整的边缘卡"还是"真被裁掉的残卡"。
            # 局部截图会把材料网格裁到贴边（甚至网格线外推到图像外），
            # 但边缘那张卡本身尺寸正常，不应按 grid cell 越界一律判残缺。
            touches_border = (
                bbox[0] <= 0
                or bbox[1] <= 0
                or bbox[2] >= w - 1
                or bbox[3] >= h - 1
            )
            raw.append((row, col, bbox, confidence, texture, not touches_border))

    if not raw:
        return []

    raw = _normalize_card_columns(raw)
    widths = sorted(entry[2][2] - entry[2][0] for entry in raw)
    heights = sorted(entry[2][3] - entry[2][1] for entry in raw)
    median_w = widths[len(widths) // 2]
    median_h = heights[len(heights) // 2]
    adjusted: list[tuple[int, int, tuple[int, int, int, int], float, float, bool]] = []
    for row, col, bbox, confidence, texture, inside in raw:
        complete = inside
        if not inside:
            width = bbox[2] - bbox[0]
            height = bbox[3] - bbox[1]
            x1, y1, x2, y2 = bbox
            # 贴边但尺寸与同帧其它卡一致：是完整卡紧贴截图边界，不是残卡。
            # 高度按宽度（卡片近方形，宽度不受行间 gap 估计差异影响）校验，
            # 避免某些行框把上一行数量条尾巴算进来后抬高全帧高度中位数，
            # 把紧贴边界的完整首行误判为残缺。
            if (
                x1 >= 0
                and y1 >= 0
                and x2 <= w
                and y2 <= h
                and width >= median_w * _TRUNCATED_SIZE_RATIO
                and height >= width * 0.60
            ):
                complete = True
        adjusted.append((row, col, bbox, confidence, texture, complete))
    raw = adjusted
    median_texture = float(np.median([r[4] for r in raw])) + 1e-6
    candidates: list[CardCandidate] = []
    for row, col, bbox, confidence, texture, complete in raw:
        if texture < median_texture * _TEXTURE_EMPTY_RATIO:
            candidates.append(
                CardCandidate(bbox, row, col, confidence, STATUS_EMPTY, complete, "单元纹理过弱")
            )
        elif not complete or confidence < _CONFIDENCE_REVIEW:
            reason = "卡片残缺或边界置信度不足"
            candidates.append(
                CardCandidate(bbox, row, col, confidence, STATUS_NEEDS_REVIEW, complete, reason)
            )
        elif texture < median_texture * _TEXTURE_REVIEW_RATIO:
            candidates.append(
                CardCandidate(bbox, row, col, confidence, STATUS_NEEDS_REVIEW, complete, "单元纹理偏弱")
            )
        else:
            candidates.append(CardCandidate(bbox, row, col, confidence, STATUS_OK, complete))
    return flag_truncated_cards(candidates)


def _longest_run(indices: list[int]) -> tuple[int, int]:
    """在已排序的索引中找最长连续段。"""
    if not indices:
        return (0, 0)
    best_start = prev_start = indices[0]
    best_end = prev_end = indices[0]
    for idx in indices[1:]:
        if idx == prev_end + 1:
            prev_end = idx
        else:
            prev_start = prev_end = idx
        if prev_end - prev_start > best_end - best_start:
            best_start, best_end = prev_start, prev_end
    return best_start, best_end


def _longest_run_with_gaps(indices: list[int], max_gap: int = 1) -> tuple[int, int]:
    """找最长近似连续段，允许少量列因个别锚点不足而出现空洞。

    不降低列密度阈值就能跨过单列凹陷，避免把右侧面板重新纳入区域。
    """
    if not indices:
        return (0, 0)
    best_start = prev_start = indices[0]
    best_end = prev_end = indices[0]
    for idx in indices[1:]:
        if idx - prev_end <= max_gap + 1:
            prev_end = idx
        else:
            prev_start = prev_end = idx
        if prev_end - prev_start > best_end - best_start:
            best_start, best_end = prev_start, prev_end
    return best_start, best_end


def detect_backpack_region(image: np.ndarray) -> BackpackRegion | None:
    """依据非空候选在网格行列上的密度推断背包区域。"""
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    grid = detect_grid_lines(image)
    candidates = detect_cards(image, grid)
    useful = [c for c in candidates if c.status in (STATUS_OK, STATUS_NEEDS_REVIEW)]
    if not useful:
        return None

    # 详情面板里的文字/图标会被全局网格切成大量"伪卡片"：它们缺少背包卡片
    # 的浅色底，候选框内亮度明显偏低，但列密度可与背包区相当。若按全部候选
    # 统计列密度，面板会被当成背包的一部分（实测 frame_002 区域右边界被拉到
    # 图像边缘）。因此列方向只用相对较亮的候选锚定；行方向仍用全部候选。
    luminance: list[float] = []
    aspects: list[float] = []
    for candidate in useful:
        x1, y1, x2, y2 = candidate.bbox
        patch = gray[max(0, y1) : min(h, y2), max(0, x1) : min(w, x2)]
        luminance.append(float(np.median(patch)) if patch.size else 0.0)
        card_w, card_h = x2 - x1, y2 - y1
        aspects.append(card_h / max(1, card_w))
    bright_ref = float(np.percentile(luminance, _REGION_LUMINANCE_PERCENTILE)) + 1e-6
    anchors = [
        c
        for c, lum, aspect in zip(useful, luminance, aspects)
        if lum >= bright_ref * _REGION_LUMINANCE_RATIO
        and aspect >= _REGION_CARD_MIN_ASPECT
    ]
    if not anchors:
        return None

    # 行、列都只用锚定候选统计密度。行方向若用全部候选，顶部 UI 标题栏
    # 的 needs_review/empty 伪候选密度会达标，把 UI 行纳入背包区域。
    col_counts: dict[int, int] = {}
    row_counts: dict[int, int] = {}
    for candidate in anchors:
        col_counts[candidate.col] = col_counts.get(candidate.col, 0) + 1
        row_counts[candidate.row] = row_counts.get(candidate.row, 0) + 1

    col_threshold = max(col_counts.values()) * _REGION_DENSITY_RATIO
    row_threshold = max(row_counts.values()) * _REGION_ROW_DENSITY_RATIO
    cols = sorted(k for k, v in col_counts.items() if v >= col_threshold)
    rows = sorted(k for k, v in row_counts.items() if v >= row_threshold)
    if not cols or not rows:
        return None

    core_col_start, core_col_end = _longest_run_with_gaps(cols)
    row_start, row_end = _longest_run(rows)
    # 核心列两侧只接纳锚点数达到峰值一半的相邻材料列；图标栏和详情面板
    # 几乎没有锚点，因此不会像旧做法那样被无条件扩进 region。
    edge_threshold = max(col_counts.values()) * _REGION_EDGE_RATIO
    col_start, col_end = core_col_start, core_col_end
    while col_counts.get(col_start - 1, 0) >= edge_threshold:
        col_start -= 1
    while col_counts.get(col_end + 1, 0) >= edge_threshold:
        col_end += 1
    selected = [c for c in useful if col_start <= c.col <= col_end and row_start <= c.row <= row_end]
    if not selected:
        return None

    # 区域坐标取入选候选真实 bbox 的并集，避免依赖网格线索引到坐标的映射；
    # 这样相位变化只改变索引编号，不改变区域的实际像素位置。
    x1 = min(c.bbox[0] for c in selected)
    y1 = min(c.bbox[1] for c in selected)
    x2 = max(c.bbox[2] for c in selected)
    y2 = max(c.bbox[3] for c in selected)
    confidence = len(selected) / max(1, (col_end - col_start + 1) * (row_end - row_start + 1))
    return BackpackRegion((x1, y1, x2, y2), (col_start, col_end), (row_start, row_end), confidence)
