# 阶段 4 验证脚本（非业务链路）：从项目根目录运行
#   python experiments/verify_stage4.py                          # 默认 data/frames 两帧
#   python experiments/verify_stage4.py --frames-dir data/tasks/<id>/before
# 作用：在真实截图上跑完整链路
#   卡片检测 -> 身份识别 -> 数量识别 -> 跨帧关联 -> 库存快照 -> 存储往返。
# 真实帧无人工标注，只能证明：偏移由数据得出、重叠格不重复计数、
# 失败状态保留、JSON 往返一致；不能证明绝对准确率。

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from inventory import manifest as round_manifest
from inventory.pipeline import analyze_round
from modules import storage

DEFAULT_FRAMES = ("data/frames/frame_001.png", "data/frames/frame_002.png")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="阶段4 全链路验证")
    parser.add_argument(
        "--frames-dir",
        default=None,
        help="轮次目录（如 data/tasks/<id>/before）；不传则用默认两帧",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="写入快照的任务 ID（默认 verify-stage4）",
    )
    parser.add_argument(
        "--phase",
        default="before",
        choices=["before", "after"],
        help="快照阶段标记",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.frames_dir:
        frame_paths = round_manifest.scan_frames(args.frames_dir)
        if not frame_paths:
            print(f"[verify] 目录无截图：{args.frames_dir}")
            return
    else:
        frame_paths = list(DEFAULT_FRAMES)

    task_id = args.task_id or "verify-stage4"
    result = analyze_round(frame_paths, task_id, args.phase)
    snapshot = result.snapshot
    print(f"=== 帧数：{result.frame_count}，各帧有效卡片：{result.frame_counts}")

    offsets = result.offsets
    print(f"=== 帧间行偏移（相对第 1 帧）：{offsets}")
    print(f"=== 关联后堆叠格：{result.stack_count}（原始观察 {result.raw_observation_count}）")
    print(f"=== 跨帧重叠堆叠格：{result.overlap_count}（这些格只计一次）")

    print(f"=== 快照完整性：{snapshot.completeness}")
    print(
        f"=== 材料种类：{len(snapshot.materials)}，"
        f"堆叠格总数：{sum(m.stack_count for m in snapshot.materials.values())}"
    )
    if snapshot.failure_reason:
        print(f"=== 未解析项：{snapshot.failure_reason}")

    # 校验：两帧以上时应有数据驱动的偏移与重叠格；单帧只做识别链路校验。
    if result.frame_count > 1:
        assert offsets[1] is not None, "两帧应有可关联证据"
        assert result.overlap_count > 0, "应存在跨帧重叠格"
        assert result.stack_count < result.raw_observation_count, "跨帧关联应减少格数"

    out = Path("data/debug")
    out.mkdir(exist_ok=True)
    path = str(out / f"stage4_snapshot_{task_id}_{args.phase}.json")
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
