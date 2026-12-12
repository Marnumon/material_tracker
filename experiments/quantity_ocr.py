
# -*- coding: utf-8 -*-
"""
游戏背包材料数量识别
OpenCV 字符分割 + 字符模板匹配

不依赖 RapidOCR。

实验脚本（非业务链路）：请从项目根目录运行 python experiments/quantity_ocr.py
局限：硬编码样本卡片坐标与已知数量 x40718；字符模板库 data/char_templates/ 尚未建立。
局限：MODE 需手工改为 recognize 才能识别，结果未经过独立样本验证。
"""

import os
import cv2
import numpy as np

from pathlib import Path


# ============================================================
# 1. 参数配置
# ============================================================

IMAGE_PATH = "data/frames/frame_001.png"

DEBUG_DIR = "data/debug"
TEMPLATE_DIR = "data/char_templates"

# collect：建立字符模板库
# recognize：识别材料数量
MODE = "collect"

# 已知数量的样本：
# (卡片左上角x, 卡片左上角y, 卡片宽, 卡片高, 已知数量)
#
# 注意：数量必须包含前面的 x
#
# 后续可以继续添加其他已知材料数量。
SAMPLES = [
    (333, 280, 167, 131, "x40718"),
]

# 正式识别时使用的目标卡片
TARGET = (333, 280, 167, 131)

# 数量条搜索范围
SEARCH_TOP = -42
SEARCH_BOTTOM = 55

# 数量条颜色检测
DARK_THRESHOLD = 100
SATURATION_THRESHOLD = 75
DARK_RATIO_THRESHOLD = 0.30

# 数量条高度限制
MIN_BAND_HEIGHT = 12
MAX_BAND_HEIGHT = 50

# 忽略两侧圆角
PROFILE_X_START = 0.08
PROFILE_X_END = 0.92

# 数量条裁剪
CROP_X_INSET = 2
CROP_TOP_PADDING = 1
CROP_BOTTOM_PADDING = 1

# 字符分割
COLUMN_PIXEL_THRESHOLD = 2
MAX_MERGE_GAP = 1
MIN_CHAR_WIDTH = 2
MIN_CHAR_AREA = 5
CHAR_PADDING = 2

# 字符模板尺寸
CHAR_WIDTH = 32
CHAR_HEIGHT = 48

# 模板匹配最低相似度
MIN_MATCH_SCORE = 0.55

# 最佳与次佳匹配分数差距过小时，标记为不确定
MIN_SCORE_MARGIN = 0.015


# ============================================================
# 2. 图片读写
# ============================================================

def read_image(path):

    data = np.fromfile(
        path,
        dtype=np.uint8
    )

    image = cv2.imdecode(
        data,
        cv2.IMREAD_COLOR
    )

    if image is None:
        raise RuntimeError(f"图片读取失败：{path}")

    return image


def save_image(path, image):

    os.makedirs(
        os.path.dirname(path) or ".",
        exist_ok=True
    )

    success, encoded = cv2.imencode(
        ".png",
        image
    )

    if success:
        encoded.tofile(path)


# ============================================================
# 3. 动态定位数量条
# ============================================================



def find_quantity_band(frame, ax, ay, tw, th):

    image_h, image_w = frame.shape[:2]

    # 根据之前成功的实际定位结果：
    # 卡片坐标：(333, 280, 167, 131)
    # 数量条坐标：(335, 388) - (498, 432)
    #
    # 因此相对于卡片左上角：
    # X: +2 ~ +165
    # Y: +108 ~ +152

    band_x1 = ax + 2
    band_x2 = ax + tw - 2

    band_y1 = ay + 108
    band_y2 = ay + 152

    # 防止越界
    band_x1 = max(0, band_x1)
    band_x2 = min(image_w, band_x2)

    band_y1 = max(0, band_y1)
    band_y2 = min(image_h, band_y2)

    if band_x2 <= band_x1 or band_y2 <= band_y1:
        print("[定位] 数量条坐标异常")
        return None

    print(
        f"[定位] 数量条坐标："
        f"({band_x1},{band_y1}) - "
        f"({band_x2},{band_y2})"
    )

    return (
        band_x1,
        band_y1,
        band_x2,
        band_y2
    )


# ============================================================
# 4. 数量条二值化
# ============================================================

def binarize_band(band):

    gray = cv2.cvtColor(
        band,
        cv2.COLOR_BGR2GRAY
    )

    # 轻微平滑
    gray = cv2.GaussianBlur(
        gray,
        (3, 3),
        0
    )

    # Otsu 二值化
    # 黑底白字，保留白色文字
    _, binary = cv2.threshold(
        gray,
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )

    # 去除边缘圆角区域
    # 只保留文字所在的中间区域
    h, w = binary.shape

    binary = binary[
        2:h-2,
        3:w-3
    ]

    # 去除特别小的噪声连通域
    num_labels, labels, stats, centroids = (
        cv2.connectedComponentsWithStats(
            binary,
            connectivity=8
        )
    )

    cleaned = np.zeros_like(binary)

    for i in range(1, num_labels):

        area = stats[i, cv2.CC_STAT_AREA]

        if area >= MIN_CHAR_AREA:

            cleaned[labels == i] = 255

    return cleaned


# ============================================================
# 5. 字符分割：垂直投影
# ============================================================

def segment_characters(binary):

    h, w = binary.shape

    # 计算每一列的白色像素数量
    projection = np.sum(
        binary > 0,
        axis=0
    )

    # 判断该列是否存在有效字符
    active = (
        projection >= COLUMN_PIXEL_THRESHOLD
    ).astype(np.uint8)

    # 获取连续区间
    groups = []

    start = None

    for i, value in enumerate(active):

        if value and start is None:
            start = i

        elif not value and start is not None:
            groups.append((start, i))
            start = None

    if start is not None:
        groups.append(
            (start, len(active))
        )

    # 合并间距非常小的区间
    merged = []

    for x1, x2 in groups:

        if not merged:
            merged.append([x1, x2])
            continue

        gap = x1 - merged[-1][1]

        if gap <= MAX_MERGE_GAP:
            merged[-1][1] = x2

        else:
            merged.append([x1, x2])

    characters = []

    for x1, x2 in merged:

        width = x2 - x1

        if width < MIN_CHAR_WIDTH:
            continue

        char_roi = binary[:, x1:x2]

        points = cv2.findNonZero(
            char_roi
        )

        if points is None:
            continue

        bx, by, bw, bh = cv2.boundingRect(
            points
        )

        if bw * bh < MIN_CHAR_AREA:
            continue

        # 精确裁剪字符
        char = char_roi[
            by:by+bh,
            bx:bx+bw
        ]

        # 保留少量边距
        char = cv2.copyMakeBorder(
            char,
            CHAR_PADDING,
            CHAR_PADDING,
            CHAR_PADDING,
            CHAR_PADDING,
            cv2.BORDER_CONSTANT,
            value=0
        )

        characters.append(char)

    return characters


# ============================================================
# 6. 字符归一化
# ============================================================

def normalize_character(char):

    h, w = char.shape

    if h == 0 or w == 0:
        return None

    # 保持字符宽高比例
    scale = min(
        (CHAR_WIDTH - 6) / w,
        (CHAR_HEIGHT - 6) / h
    )

    new_w = max(
        1,
        int(w * scale)
    )

    new_h = max(
        1,
        int(h * scale)
    )

    resized = cv2.resize(
        char,
        (new_w, new_h),
        interpolation=cv2.INTER_NEAREST
    )

    # 放到统一画布中央
    canvas = np.zeros(
        (CHAR_HEIGHT, CHAR_WIDTH),
        dtype=np.uint8
    )

    x = (CHAR_WIDTH - new_w) // 2
    y = (CHAR_HEIGHT - new_h) // 2

    canvas[
        y:y+new_h,
        x:x+new_w
    ] = resized

    return canvas


# ============================================================
# 7. 建立字符模板库
# ============================================================

def collect_templates(frame):

    os.makedirs(
        TEMPLATE_DIR,
        exist_ok=True
    )

    total = 0

    for sample_index, sample in enumerate(SAMPLES):

        ax, ay, tw, th, known_text = sample

        print(
            f"\n[字库] 处理样本：{known_text}"
        )

        bbox = find_quantity_band(
            frame,
            ax,
            ay,
            tw,
            th
        )

        if bbox is None:
            print("[字库] 数量条定位失败，跳过")
            continue

        x1, y1, x2, y2 = bbox

        band = frame[y1:y2, x1:x2].copy()

        save_image(
            f"{DEBUG_DIR}/collect_{sample_index+1}_band.png",
            band
        )

        binary = binarize_band(band)

        save_image(
            f"{DEBUG_DIR}/collect_{sample_index+1}_binary.png",
            binary
        )

        characters = segment_characters(
            binary
        )

        # 必须确保字符数量与已知文本一致
        if len(characters) != len(known_text):

            print(
                f"[字库] 字符数量不匹配！"
                f"预期 {len(known_text)}，"
                f"实际 {len(characters)}"
            )

            # 保存分割结果供检查
            show_characters(characters)

            continue

        for char, label in zip(
            characters,
            known_text.lower()
        ):

            normalized = normalize_character(
                char
            )

            if normalized is None:
                continue

            folder = Path(TEMPLATE_DIR) / label

            folder.mkdir(
                parents=True,
                exist_ok=True
            )

            existing = list(
                folder.glob("*.png")
            )

            filename = f"{len(existing)+1}.png"

            save_image(
                str(folder / filename),
                normalized
            )

            total += 1

        print(
            f"[字库] 样本 {sample_index+1} 添加完成"
        )

    print("\n" + "=" * 40)
    print(f"[字库] 共保存 {total} 个字符模板")
    print(f"[字库] 保存位置：{TEMPLATE_DIR}")
    print("=" * 40)


# ============================================================
# 8. 可视化字符分割结果
# ============================================================

def show_characters(characters):

    if not characters:
        print("[分割] 没有检测到字符")
        return

    for i, char in enumerate(characters):

        enlarged = cv2.resize(
            char,
            None,
            fx=5,
            fy=5,
            interpolation=cv2.INTER_NEAREST
        )

        save_image(
            f"{DEBUG_DIR}/segment_{i+1}.png",
            enlarged
        )

    print(
        f"[分割] 共检测到 {len(characters)} 个字符"
    )


# ============================================================
# 9. 加载字符模板
# ============================================================

def load_templates():

    templates = {}

    root = Path(TEMPLATE_DIR)

    if not root.exists():
        return templates

    for folder in root.iterdir():

        if not folder.is_dir():
            continue

        label = folder.name

        templates[label] = []

        for path in folder.glob("*.png"):

            image = read_image(
                str(path)
            )

            gray = cv2.cvtColor(
                image,
                cv2.COLOR_BGR2GRAY
            )

            templates[label].append(
                gray
            )

    return templates


# ============================================================
# 10. 单字符模板匹配
# ============================================================

def match_character(char, templates):

    normalized = normalize_character(
        char
    )

    if normalized is None:
        return "?", 0.0

    scores = []

    for label, template_list in templates.items():

        for template in template_list:

            # 模板匹配
            result = cv2.matchTemplate(
                normalized,
                template,
                cv2.TM_CCOEFF_NORMED
            )

            score = float(result[0, 0])

            scores.append(
                (label, score)
            )

    if not scores:
        return "?", 0.0

    # 按相似度排序
    scores.sort(
        key=lambda item: item[1],
        reverse=True
    )

    best_label, best_score = scores[0]

    second_score = (
        scores[1][1]
        if len(scores) > 1
        else -1.0
    )

    # 相似度不足
    if best_score < MIN_MATCH_SCORE:
        return "?", best_score

    # 两个候选太接近，拒绝猜测
    if best_score - second_score < MIN_SCORE_MARGIN:
        return "?", best_score

    return best_label, best_score


# ============================================================
# 11. 完整数量识别
# ============================================================

def recognize_quantity(frame, ax, ay, tw, th):

    templates = load_templates()

    if not templates:
        print("[识别] 字符模板库为空")
        return None

    bbox = find_quantity_band(
        frame,
        ax,
        ay,
        tw,
        th
    )

    if bbox is None:
        print("[识别] 数量条定位失败")
        return None

    x1, y1, x2, y2 = bbox

    band = frame[
        y1:y2,
        x1:x2
    ].copy()

    save_image(
        f"{DEBUG_DIR}/recognize_band.png",
        band
    )

    binary = binarize_band(band)

    save_image(
        f"{DEBUG_DIR}/recognize_binary.png",
        binary
    )

    characters = segment_characters(
        binary
    )

    show_characters(characters)

    print(
        f"\n[识别] 分割出 {len(characters)} 个字符"
    )

    result = ""
    all_scores = []

    for i, char in enumerate(characters):

        label, score = match_character(
            char,
            templates
        )

        result += label
        all_scores.append(score)

        print(
            f"[字符 {i+1}] "
            f"识别={label}, "
            f"相似度={score:.3f}"
        )

    print("\n[识别] 原始结果：", result)

    # 检查数量格式
    if not result.startswith("x"):
        print("[识别] 数量前缀 x 识别失败")
        return None

    digits = result[1:]

    if not digits.isdigit():
        print("[识别] 存在未识别字符")
        return None

    quantity = int(digits)

    print(
        f"\n[识别成功] 数量：{quantity}"
    )

    return quantity


# ============================================================
# 12. 主程序
# ============================================================

def main():

    os.makedirs(
        DEBUG_DIR,
        exist_ok=True
    )

    frame = read_image(
        IMAGE_PATH
    )

    h, w = frame.shape[:2]

    print("=" * 45)
    print("游戏背包材料数量识别")
    print("=" * 45)

    print(
        f"[信息] 图片尺寸：{w}x{h}"
    )

    if MODE == "collect":

        # 建立字符模板库
        collect_templates(frame)

    elif MODE == "recognize":

        ax, ay, tw, th = TARGET

        result = recognize_quantity(
            frame,
            ax,
            ay,
            tw,
            th
        )

        print("\n最终结果：", result)

    else:

        raise ValueError(
            "MODE 只能是 collect 或 recognize"
        )


if __name__ == "__main__":
    main()
