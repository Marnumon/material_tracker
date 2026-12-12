
# -*- coding: utf-8 -*-
"""
洛克王国：世界 - 背包材料模板提取器 V1.1

适用范围：
当前这张固定布局的背包截图。

特点：
1. 固定六列网格定位
2. 跳过顶部不完整的一行
3. 保留品质角标
4. 完全排除底部数量黑条
5. 生成模板总览图和调试图
6. 支持中文路径

实验脚本（非业务链路）：请从项目根目录运行 python experiments/extract_templates.py
局限：依赖固定网格坐标与固定参考分辨率，仅适用于采集当时的布局；不可作为通用卡片检测方案。
"""

import os
import cv2
import numpy as np


# ============================================================
# 1. 基础配置
# ============================================================

INPUT_IMAGE = "data/frames/frame_001.png"

OUTPUT_DIR = "data/extracted_templates"

OVERVIEW_PATH = "data/templates_overview.png"

DEBUG_PATH = "data/templates_debug.png"


# ============================================================
# 2. 网格坐标配置
# 以 1536x960 为参考分辨率
# ============================================================

REFERENCE_WIDTH = 1536
REFERENCE_HEIGHT = 960

# 六列卡片的 X 坐标
COLUMN_X = [
    200,
    319,
    438,
    557,
    676,
    795
]

# 六行完整卡片的 Y 坐标
# 第一行顶部残缺卡片不提取
ROW_Y = [
    168,
    287,
    406,
    525,
    644,
    763
]

# 卡片裁剪宽度
CARD_WIDTH = 101

# 卡片裁剪高度
# 黑色数量条从卡片顶部约 80px 处开始
CARD_HEIGHT = 79

# 左右边界微调
# 不建议随意增加左侧裁剪量，否则可能切掉品质角标
LEFT_INSET = 0
RIGHT_INSET = 0

# 顶部微调
TOP_INSET = 0

# 底部安全收缩
# 如果出现黑边，适当增加
BOTTOM_INSET = 0


# ============================================================
# 3. 总览图配置
# ============================================================

OVERVIEW_COLUMNS = 6

THUMB_WIDTH = 150
THUMB_HEIGHT = 118

LABEL_HEIGHT = 30

GAP = 12


# ============================================================
# 4. 图片读取和保存
# ============================================================

def read_image(path):

    if not os.path.exists(path):
        raise FileNotFoundError(
            f"找不到输入图片：{path}"
        )

    data = np.fromfile(
        path,
        dtype=np.uint8
    )

    image = cv2.imdecode(
        data,
        cv2.IMREAD_COLOR
    )

    if image is None:
        raise RuntimeError("图片读取失败")

    return image


def save_image(path, image):

    os.makedirs(
        os.path.dirname(path) or ".",
        exist_ok=True
    )

    ext = os.path.splitext(path)[1]

    success, encoded = cv2.imencode(
        ext,
        image
    )

    if not success:
        raise RuntimeError(
            f"图片保存失败：{path}"
        )

    encoded.tofile(path)


# ============================================================
# 5. 生成缩放后的网格坐标
# ============================================================

def get_scaled_coordinates(image):

    h, w = image.shape[:2]

    sx = w / REFERENCE_WIDTH
    sy = h / REFERENCE_HEIGHT

    columns = [
        round(x * sx)
        for x in COLUMN_X
    ]

    rows = [
        round(y * sy)
        for y in ROW_Y
    ]

    card_width = round(
        CARD_WIDTH * sx
    )

    card_height = round(
        CARD_HEIGHT * sy
    )

    return (
        columns,
        rows,
        card_width,
        card_height,
        sx,
        sy
    )


# ============================================================
# 6. 提取所有材料卡片
# ============================================================

def extract_templates(image):

    h, w = image.shape[:2]

    (
        columns,
        rows,
        card_width,
        card_height,
        sx,
        sy
    ) = get_scaled_coordinates(image)

    templates = []

    debug = image.copy()

    index = 1

    for row_index, y in enumerate(rows):

        for col_index, x in enumerate(columns):

            # 计算实际裁剪边界
            x1 = x + round(LEFT_INSET * sx)
            y1 = y + round(TOP_INSET * sy)

            x2 = (
                x
                + card_width
                - round(RIGHT_INSET * sx)
            )

            y2 = (
                y
                + card_height
                - round(BOTTOM_INSET * sy)
            )

            # 边界检查
            if (
                x1 < 0
                or y1 < 0
                or x2 > w
                or y2 > h
            ):
                print(
                    f"[跳过] 第 {row_index + 1} 行 "
                    f"第 {col_index + 1} 列：超出图片边界"
                )
                continue

            crop = image[
                y1:y2,
                x1:x2
            ].copy()

            if crop.size == 0:
                continue

            templates.append({
                "index": index,
                "image": crop,
                "x": x1,
                "y": y1,
                "w": x2 - x1,
                "h": y2 - y1
            })

            # 绘制实际裁剪框
            cv2.rectangle(
                debug,
                (x1, y1),
                (x2 - 1, y2 - 1),
                (0, 255, 0),
                2
            )

            # 编号
            cv2.putText(
                debug,
                str(index),
                (x1 + 3, y1 + 18),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 0, 255),
                2
            )

            print(
                f"[提取] {index}.png "
                f"位置=({x1},{y1}) "
                f"尺寸={crop.shape[1]}x{crop.shape[0]}"
            )

            index += 1

    return templates, debug


# ============================================================
# 7. 保存模板
# ============================================================

def save_templates(templates):

    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True
    )

    # 清理之前生成的 PNG 模板
    for filename in os.listdir(OUTPUT_DIR):

        if filename.lower().endswith(".png"):

            os.remove(
                os.path.join(
                    OUTPUT_DIR,
                    filename
                )
            )

    for item in templates:

        path = os.path.join(
            OUTPUT_DIR,
            f"{item['index']}.png"
        )

        save_image(
            path,
            item["image"]
        )

    print(
        f"\n[完成] 共保存 {len(templates)} 张模板"
    )


# ============================================================
# 8. 生成总览图
# ============================================================

def generate_overview(templates):

    if not templates:
        return

    total = len(templates)

    rows = (
        total + OVERVIEW_COLUMNS - 1
    ) // OVERVIEW_COLUMNS

    cell_height = (
        THUMB_HEIGHT + LABEL_HEIGHT
    )

    canvas_width = (
        OVERVIEW_COLUMNS * THUMB_WIDTH
        + (OVERVIEW_COLUMNS + 1) * GAP
    )

    canvas_height = (
        rows * cell_height
        + (rows + 1) * GAP
    )

    canvas = np.full(
        (canvas_height, canvas_width, 3),
        238,
        dtype=np.uint8
    )

    for i, item in enumerate(templates):

        row, col = divmod(
            i,
            OVERVIEW_COLUMNS
        )

        x = GAP + col * (
            THUMB_WIDTH + GAP
        )

        y = GAP + row * (
            cell_height + GAP
        )

        crop = item["image"]

        ch, cw = crop.shape[:2]

        scale = min(
            THUMB_WIDTH / cw,
            THUMB_HEIGHT / ch
        )

        new_w = int(cw * scale)
        new_h = int(ch * scale)

        thumb = cv2.resize(
            crop,
            (new_w, new_h),
            interpolation=cv2.INTER_AREA
        )

        offset_x = (
            x + (THUMB_WIDTH - new_w) // 2
        )

        offset_y = (
            y + (THUMB_HEIGHT - new_h) // 2
        )

        canvas[
            offset_y:offset_y + new_h,
            offset_x:offset_x + new_w
        ] = thumb

        # 编号
        label = str(item["index"])

        text_size = cv2.getTextSize(
            label,
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            2
        )[0]

        text_x = (
            x + (THUMB_WIDTH - text_size[0]) // 2
        )

        text_y = y + THUMB_HEIGHT + 22

        cv2.putText(
            canvas,
            label,
            (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (30, 30, 30),
            2,
            cv2.LINE_AA
        )

    save_image(
        OVERVIEW_PATH,
        canvas
    )


# ============================================================
# 9. 主程序
# ============================================================

def main():

    print("=" * 50)
    print("洛克王国：世界 - 材料模板提取器 V1.1")
    print("=" * 50)

    image = read_image(
        INPUT_IMAGE
    )

    print(
        f"[信息] 图片尺寸："
        f"{image.shape[1]}x{image.shape[0]}"
    )

    templates, debug = extract_templates(
        image
    )

    save_templates(
        templates
    )

    generate_overview(
        templates
    )

    save_image(
        DEBUG_PATH,
        debug
    )

    print("\n========== 全部完成 ==========")

    print(f"模板数量：{len(templates)}")

    print(f"模板目录：{OUTPUT_DIR}")

    print(f"总览图：{OVERVIEW_PATH}")

    print(f"调试图：{DEBUG_PATH}")


if __name__ == "__main__":
    main()
