# 背景无关卡片网格检测原型（非业务链路）
#   python experiments/prototype_bg_invariant.py
#
# 目标：验证「用卡片自身颜色结构定位网格」能否替代当前依赖背景亮度的相位估计。
# 当前算法用背景亮度谷定网格相位：亮背景（蓝天/雪地/沙地）会把相位拉到
# 左侧图标栏或背景纹理上，导致卡片被切歪。本原型完全不使用背景亮度。
#
# 核心思路（全部为相对量，无截图坐标常量）：
# 1. 卡片图标区是浅米色（高亮度 V + 低饱和 S），在任意背景色下都稳定；
#    白云/亮背景同色会混入，但它是随机分布，不落在规则网格上。
# 2. 连通域提取候选块，按尺寸/形状过滤。
# 3. 对块中心两两差分做直方图投票 → 网格周期（真卡片的间距成尖峰，噪声不聚集）。
# 4. 以「最多块中心落在同一等间距网格上」定相位 → 对噪声鲁棒。
# 5. 只保留中心落在网格上的块 → 剔除白云等非卡片噪声。
#
# 本脚本只做只读验证：打印三张不同背景截图检测到的周期/相位/列线，
# 不写任何文件，不改动 recognition/ 下的代码。

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

# 卡片图标区颜色：HSV 高亮度 + 低饱和（浅米色）。相对图像固有色彩空间，非坐标。
_CARD_V_MIN = 185
_CARD_S_MAX = 75
# 形态学闭合核：按图像尺寸比例，连接被图标打断的卡片区。
_CLOSE_W_RATIO = 1 / 300
_CLOSE_H_RATIO = 1 / 200
# 候选块尺寸/形状：相对图像宽高的比例区间。
_BLK_W_MIN, _BLK_W_MAX = 0.03, 0.12
_BLK_H_MIN, _BLK_H_MAX = 0.02, 0.15
_BLK_ASPECT_MIN, _BLK_ASPECT_MAX = 0.4, 1.2
# 周期搜索范围：行列间距占图像尺寸的比例区间。
_COL_PERIOD_RANGE = (0.05, 0.15)
_ROW_PERIOD_RANGE = (0.08, 0.20)
# 网格一致性容差：块中心距网格线多少算「落在网格上」，按周期比例。
_GRID_TOL_RATIO = 0.065

CASES = [
    ("亮背景 BEFORE", "data/tasks/20261212_165304/before/frame_001.png"),
    ("暗背景 AFTER", "data/tasks/20261212_165304/after/frame_001.png"),
    ("样本帧", "data/tasks/sample_initial/before/frame_001.png"),
]


def read_image(path: str) -> np.ndarray:
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def _card_mask(image: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    return ((v > _CARD_V_MIN) & (s < _CARD_S_MAX)).astype(np.uint8) * 255


def _blocks(mask: np.ndarray) -> list[tuple[float, float, tuple[int, int, int, int]]]:
    h, w = mask.shape
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(5, int(w * _CLOSE_W_RATIO)), max(5, int(h * _CLOSE_H_RATIO)))
    )
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    n, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    out: list[tuple[float, float, tuple[int, int, int, int]]] = []
    for i in range(1, n):
        x, y, bw, bh, _ = stats[i]
        if not (w * _BLK_W_MIN < bw < w * _BLK_W_MAX):
            continue
        if not (h * _BLK_H_MIN < bh < h * _BLK_H_MAX):
            continue
        aspect = bh / max(1, bw)
        if not (_BLK_ASPECT_MIN < aspect < _BLK_ASPECT_MAX):
            continue
        out.append((x + bw / 2, y + bh / 2, (int(x), int(y), int(x + bw), int(y + bh))))
    return out


def _period_from_differences(
    values: list[float], low: int, high: int
) -> int:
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
    tol = max(3, int(period * _GRID_TOL_RATIO))
    best_score, best_phase = -np.inf, 0
    for phase in range(period):
        resid = [min((v - phase) % period, (phase - v) % period) for v in values]
        inside = [r for r in resid if r <= tol]
        score = len(inside) - sum(inside) / tol
        if score > best_score:
            best_score, best_phase = score, phase
    return best_phase


def detect_card_grid(image: np.ndarray) -> dict:
    """返回卡片驱动的网格参数：周期、相位、落在网格上的卡片块。"""
    h, w = image.shape[:2]
    blocks = _blocks(_card_mask(image))
    xs = [b[0] for b in blocks]
    ys = [b[1] for b in blocks]
    px = _period_from_differences(xs, int(w * _COL_PERIOD_RANGE[0]), int(w * _COL_PERIOD_RANGE[1]))
    py = int(
        _period_from_differences(ys, int(h * _ROW_PERIOD_RANGE[0]), int(h * _ROW_PERIOD_RANGE[1]))
    )
    if px <= 0 or py <= 0:
        return {"period": (px, py), "phase": (0, 0), "blocks": [], "kept": []}
    phx, phy = _grid_phase(xs, px), _grid_phase(ys, py)
    tol_x, tol_y = max(3, int(px * _GRID_TOL_RATIO)), max(3, int(py * _GRID_TOL_RATIO))
    kept = [
        b
        for b in blocks
        if min((b[0] - phx) % px, (phx - b[0]) % px) <= tol_x
        and min((b[1] - phy) % py, (phy - b[1]) % py) <= tol_y
    ]
    # 原型相位定在「卡片中心」；detect_cards 期望网格线落在卡片缝隙，
    # 故输出网格线时回退半个周期。
    col_lines = list(range(phx - px // 2, w, px))
    row_lines = list(range(phy - py // 2, h, py))
    return {
        "period": (px, py),
        "phase": (phx, phy),
        "blocks": blocks,
        "kept": kept,
        "col_lines": col_lines,
        "row_lines": row_lines,
    }


def main() -> None:
    print("背景无关网格检测原型（只读验证）\n")
    results = {}
    for name, path in CASES:
        image = read_image(path)
        grid = detect_card_grid(image)
        results[name] = grid
        px, py = grid["period"]
        phx, phy = grid["phase"]
        print(f"[{name}]  周期=({px},{py})  相位=({phx},{phy})")
        print(f"  候选块={len(grid['blocks'])}  网格筛选后={len(grid['kept'])}")
        print(f"  列线={grid['col_lines'][:8]}")
        print()
    # 达标断言：周期一致、列线一致（列不随滚动变化）、亮背景筛掉噪声后仍有足量块。
    base = list(results.values())[0]
    same_period = all(r["period"] == base["period"] for r in results.values())
    same_cols = all(r["col_lines"] == base["col_lines"] for r in results.values())
    print(f"三背景周期一致: {same_period}  {[r['period'] for r in results.values()]}")
    print(f"三背景列线一致: {same_cols}")
    passed = same_period and same_cols and all(len(r["kept"]) >= 12 for r in results.values())
    print(f"达标: {'通过' if passed else '未通过'}")


if __name__ == "__main__":
    main()
