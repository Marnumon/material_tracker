# 阶段 4 验证脚本（非业务链路）：从项目根目录运行
#   python experiments/verify_stage4.py
# 作用：在两张真实截图上跑完整链路
#   卡片检测 -> 身份识别 -> 数量识别 -> 跨帧关联 -> 库存快照 -> 存储往返。
# 真实帧无人工标注，只能证明：偏移由数据得出、重叠格不重复计数、
# 失败状态保留、JSON 往返一致；不能证明绝对准确率。

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

from inventory import CellObservation, FrameCells, associate, build_snapshot
from models.schema import STATUS_OK
from modules import storage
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


def frame_from_image(
    path: str, identity: IdentityRecognizer, quantity: QuantityRecognizer
) -> FrameCells:
    image = read_image(path)
    grid = detect_grid_lines(image)
    region = detect_backpack_region(image)
    cards = [c for c in detect_cards(image, grid, region) if c.status == CARD_OK]
    cells = []
    for card in cards:
        x1, y1, x2, y2 = card.bbox
        crop = image[y1:y2, x1:x2]
        ident = identity.recognize(crop)
        qty = quantity.recognize(crop)
        cells.append(
            CellObservation(
                row=card.row,
                col=card.col,
                identity=ident,
                quantity=qty,
                observation_id=f"{Path(path).stem}-r{card.row}c{card.col}",
                screenshot_path=path,
                status=STATUS_OK,
            )
        )
    return FrameCells(frame_id=Path(path).stem, cells=cells)


def main() -> None:
    identity = IdentityRecognizer("templates")
    quantity = QuantityRecognizer()
    frames = [frame_from_image(path, identity, quantity) for path in FRAMES]
    for frame in frames:
        print(f"=== {frame.frame_id}: {len(frame.cells)} 张有效卡片")

    stacks, offsets = associate(frames)
    print(f"=== 帧间行偏移（相对 {frames[0].frame_id}）：{offsets}")
    print(f"=== 关联后堆叠格：{len(stacks)}（两帧原始观察 {sum(len(f.cells) for f in frames)}）")

    # 统计重叠格：有多个来源帧的堆叠格就是跨帧去重的结果。
    overlap = [s for s in stacks if len(s.source_frames) > 1]
    print(f"=== 跨帧重叠堆叠格：{len(overlap)}（这些格只计一次）")
    for stack in overlap:
        print(
            f"  ({stack.row},{stack.col}) {stack.identity.material_id}/{stack.quantity.quantity} "
            f"来源={stack.source_frames} 关联={stack.link_status}"
        )

    snapshot = build_snapshot("verify-stage4", "before", stacks)
    print(f"=== 快照完整性：{snapshot.completeness}")
    print(f"=== 材料种类：{len(snapshot.materials)}，堆叠格总数：{sum(m.stack_count for m in snapshot.materials.values())}")
    if snapshot.failure_reason:
        print(f"=== 未解析项：{snapshot.failure_reason}")

    # 校验：数据驱动的偏移应与 verify_stage3 观察到的一致（不写死，仅打印核对）。
    assert offsets[1] is not None, "两帧应有可关联证据"
    assert len(overlap) > 0, "应存在跨帧重叠格"
    # 重叠格数量不应超过参考帧观察数（去重生效）。
    assert len(stacks) < sum(len(f.cells) for f in frames), "跨帧关联应减少格数"

    out = Path("data/debug")
    out.mkdir(exist_ok=True)
    path = str(out / "stage4_snapshot.json")
    assert storage.save_snapshot(snapshot, path)
    loaded = storage.load_snapshot(path)
    assert storage.check_schema(loaded)
    assert loaded["payload"]["materials"] == {
        name: {
            "material_id": name,
            "quantity": total.quantity,
            "stack_count": total.stack_count,
        }
        for name, total in snapshot.materials.items()
    }
    print(f"=== JSON 往返一致，已保存：{path}")


if __name__ == "__main__":
    main()
