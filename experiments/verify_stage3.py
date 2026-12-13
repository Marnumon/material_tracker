# 阶段 3 验证脚本（非业务链路）：从项目根目录运行
#   python experiments/verify_stage3.py
# 作用：在两张真实截图上跑「卡片检测 -> 身份识别 -> 数量识别」，
# 打印逐卡结果和重叠行的跨帧一致性。真实帧没有人工标注，
# 本脚本只能证明可复现和跨帧一致，不能证明绝对准确率。

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

from recognition.card_detector import (
    STATUS_OK as CARD_OK,
    detect_backpack_region,
    detect_cards,
    detect_grid_lines,
)
from recognition.identity import IdentityRecognizer
from recognition.quantity import QuantityRecognizer

FRAMES = ("data/frames/frame_001.png", "data/frames/frame_002.png")


def read_image(path: str) -> np.ndarray:
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def run(path: str, identity: IdentityRecognizer, quantity: QuantityRecognizer):
    image = read_image(path)
    grid = detect_grid_lines(image)
    region = detect_backpack_region(image)
    cards = [c for c in detect_cards(image, grid, region) if c.status == CARD_OK]
    rows = []
    for card in cards:
        x1, y1, x2, y2 = card.bbox
        crop = image[y1:y2, x1:x2]
        ident = identity.recognize(crop)
        qty = quantity.recognize(crop)
        rows.append((card.row, card.col, ident, qty))
    return rows


def main() -> None:
    identity = IdentityRecognizer(os.path.join("resources", "templates"))
    quantity = QuantityRecognizer()
    all_rows = {}
    for path in FRAMES:
        rows = run(path, identity, quantity)
        all_rows[path] = rows
        print(f"=== {path}: {len(rows)} 张有效卡片")
        for row, col, ident, qty in rows:
            name = ident.material_id or "-"
            amount = qty.quantity if qty.quantity is not None else "-"
            print(
                f"  ({row},{col}) 身份={ident.status}/{name}({ident.confidence:.3f}) "
                f"数量={qty.status}/{amount}({qty.raw_text})"
            )
        print(
            "  汇总: 身份 ok="
            f"{sum(1 for r in rows if r[2].status == 'ok')}, "
            f"数量 ok={sum(1 for r in rows if r[3].status == 'ok')}"
        )

    # 两帧有重叠行：frame_001 的 5-6 行对应 frame_002 的 2-3 行。
    first = {(r, c): (i, q) for r, c, i, q in all_rows[FRAMES[0]]}
    second = {(r + 3, c): (i, q) for r, c, i, q in all_rows[FRAMES[1]] if r >= 2}
    keys = sorted(set(first) & set(second))
    print(f"=== 跨帧重叠格数 {len(keys)}")
    comparable = inconsistent = 0
    for key in keys:
        ident1, qty1 = first[key]
        ident2, qty2 = second[key]
        # 只有两侧都成功识别的字段才比较；needs_review/failed 保留状态，
        # 不拿猜测值参与一致性统计。
        checks = []
        if ident1.status == "ok" and ident2.status == "ok":
            checks.append(ident1.material_id == ident2.material_id)
        if qty1.status == "ok" and qty2.status == "ok":
            checks.append(qty1.quantity == qty2.quantity)
        if not checks:
            print(f"  {key}: 两侧存在待复核/失败，跳过比较")
            continue
        comparable += 1
        same = all(checks)
        inconsistent += int(not same)
        print(
            f"  {key}: {ident1.material_id}/{qty1.quantity} vs "
            f"{ident2.material_id}/{qty2.quantity} -> {'一致' if same else '不一致'}"
        )
    print(f"可比较 {comparable}，一致 {comparable - inconsistent}，不一致 {inconsistent}")


if __name__ == "__main__":
    main()
