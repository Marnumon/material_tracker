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


def _best_phase(profile: np.ndarray, period: int) -> int:
    """用相位投票的中位数选相位。

    求和会被单条超强边界线（如窗口 padding 造成的人造边）主导，
    改用中位数：它只反映大多数网格线共有的相位，对个别离群峰鲁棒。
    """
    n = len(profile)
    best_phase = 0
    best_value = -np.inf
    for phase in range(period):
        idx = np.arange(phase, n, period)
        if idx.size < 3:
            continue
        value = float(np.median(profile[idx]))
        if value > best_value:
            best_value = value
            best_phase = phase
    return best_phase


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


def _snap_lines(profile: np.ndarray, lines: list[int], period: int) -> list[int]:
    """把每条网格线吸附到邻域内的真实边缘峰。

    相位只决定线的粗略位置；吸附让线落在真实卡片边界上，
    从而与图像起点无关，平移/缩放后线仍对应同样的物理边界。
    """
    window = max(2, period // 8)
    snapped: list[int] = []
    for line in lines:
        lo = max(1, line - window)
        hi = min(len(profile) - 1, line + window + 1)
        if lo >= hi:
            snapped.append(line)
            continue
        segment = profile[lo:hi]
        snapped.append(lo + int(np.argmax(segment)))
    return sorted(set(snapped))


def _lines_from_profile(profile: np.ndarray) -> tuple[list[int], int, float]:
    smoothed = _smooth(profile, len(profile))
    period, score = _dominant_period(smoothed)
    phase = _best_phase(smoothed, period)
    lines = list(range(phase, len(profile), period))
    lines = _snap_lines(smoothed, lines, period)
    return lines, period, score


def detect_grid_lines(image: np.ndarray) -> GridInfo:
    """检测图像中的主导网格线。输入为 BGR 或灰度 numpy 数组。"""
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    # 周期由边缘投影估计（自相关稳健），相位由亮度投影的谷确定：
    # 卡片底浅、缝隙深，谷稳定落在卡片边界；边缘投票会被图标边缘带偏。
    brightness_x = gray.mean(axis=0).astype(np.float64)
    brightness_y = gray.mean(axis=1).astype(np.float64)
    xs, x_period, x_score = _lines_from_profiles(edges.sum(axis=0), brightness_x)
    ys, y_period, y_score = _lines_from_profiles(edges.sum(axis=1), brightness_y)
    return GridInfo(xs, ys, x_period, y_period, x_score, y_score)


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
        dark_ratio = float((row < 70).mean())
        # 数量条是黑底白字：深色占比高但被白色文字打断（<0.98）。
        # 纯背景铺满整行（≈1.0），据此排除背景被误当成数量条。
        if 0.40 <= dark_ratio < 0.98:
            last_dark = y + 1
    if last_dark < near_bottom_start:
        return bbox
    return (x1, y1, x2, max(y2, last_dark))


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
            texture = float(cell_edges[ly:ry, lx:rx].mean())
            complete = (
                x0 > 0
                and y0 > 0
                and x1 < w
                and y1 < h
                and bbox[0] > 0
                and bbox[1] > 0
                and bbox[2] < w - 1
                and bbox[3] < h - 1
            )
            if region is not None:
                cx = (bbox[0] + bbox[2]) / 2
                cy = (bbox[1] + bbox[3]) / 2
                rx1, ry1, rx2, ry2 = region.bbox
                if not (rx1 <= cx <= rx2 and ry1 <= cy <= ry2):
                    continue
            raw.append((row, col, bbox, confidence, texture, complete))

    if not raw:
        return []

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
    return candidates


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

    core_col_start, core_col_end = _longest_run(cols)
    row_start, row_end = _longest_run(rows)
    # 不再无条件向两侧扩列：旧做法会把紧贴材料列的左侧图标栏、
    # 右侧空白栏（亮度低、形状不达标）一并纳入 region。
    col_start, col_end = core_col_start, core_col_end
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
