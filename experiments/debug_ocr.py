"""OCR 探路调试脚本。

用途：
- 加载 data/frames/ 下所有 frame_*.png
- 用 RapidOCR 识别，打印每个文本块的 文本/置信度/包围盒
- 对第一帧画框可视化，保存 data/debug_ocr_vis.png

注意：本脚本只做调试，不修改 modules/ocr_engine.py 的业务逻辑。

实验脚本（非业务链路）：请从项目根目录运行 python experiments/debug_ocr.py
局限：整图 OCR 仅打印文本块，实测黑底数量条识别为空；不承担材料身份判断。
"""

import glob
import os

FRAMES_DIR = os.path.join("data", "frames")
VIS_PATH = os.path.join("data", "debug_ocr_vis.png")


def load_frames() -> list[str]:
    """返回 data/frames/ 下所有帧路径（按文件名排序）。"""
    paths: list[str] = []
    for ext in ("png", "jpg", "jpeg", "bmp"):
        paths.extend(glob.glob(os.path.join(FRAMES_DIR, f"frame_*.{ext}")))
    paths.sort()
    return paths


def _box_to_ltrb(box) -> tuple[float, float, float, float]:
    """四点包围盒 -> (左上x, 左上y, 右下x, 右下y)。"""
    xs = [float(pt[0]) for pt in box]
    ys = [float(pt[1]) for pt in box]
    return min(xs), min(ys), max(xs), max(ys)


def parse_result(result) -> list[tuple[str, float, float, float, float, float]]:
    """统一解析 RapidOCR 新旧版本返回。

    Returns:
        [(text, score, x1, y1, x2, y2), ...]
    """
    items: list[tuple[str, float, float, float, float, float]] = []

    # 新版：RapidOCROutput 对象，带 txts / scores / boxes
    if hasattr(result, "txts") and hasattr(result, "boxes"):
        txts = result.txts if result.txts is not None else []
        scores = result.scores if getattr(result, "scores", None) is not None else []
        boxes = result.boxes
        if boxes is None:
            return items
        for i, text in enumerate(txts):
            score = float(scores[i]) if i < len(scores) else 0.0
            x1, y1, x2, y2 = _box_to_ltrb(boxes[i])
            items.append((str(text), score, x1, y1, x2, y2))
        return items

    # 旧版：(res_list, elapse)，res_list 每项是 [box, text, score]
    res_list = None
    if isinstance(result, tuple) and len(result) >= 1:
        res_list = result[0]
    elif isinstance(result, list):
        res_list = result

    if res_list:
        for entry in res_list:
            if not entry or len(entry) < 3:
                continue
            box, text, score = entry[0], entry[1], entry[2]
            x1, y1, x2, y2 = _box_to_ltrb(box)
            items.append((str(text), float(score), x1, y1, x2, y2))
    return items


def save_image_cn(path: str, img) -> bool:
    """cv2.imwrite 的中文路径兼容版。"""
    import cv2

    ext = os.path.splitext(path)[1].lstrip(".") or "png"
    ok, buf = cv2.imencode("." + ext, img)
    if not ok:
        return False
    buf.tofile(path)
    return True


def main() -> None:
    import cv2

    try:
        import rapidocr

        version = getattr(rapidocr, "__version__", "unknown")
    except Exception as exc:
        print(f"[debug] 无法导入 rapidocr：{exc}")
        return
    print(f"[debug] RapidOCR 版本：{version}")

    from rapidocr import RapidOCR

    engine = RapidOCR()

    frames = load_frames()
    if not frames:
        print(f"[debug] {FRAMES_DIR}/ 下没有 frame_*.png，请先跑阶段1.5 手动截图")
        return
    print(f"[debug] 共找到 {len(frames)} 帧")
    print()

    vis_done = False
    for path in frames:
        img = cv2.imread(path)
        if img is None:
            print(f"[debug] 无法读取 {path}，跳过")
            continue

        result = engine(img)
        items = parse_result(result)

        print(f"===== {os.path.basename(path)}  识别到 {len(items)} 个文本块 =====")
        for i, (text, score, x1, y1, x2, y2) in enumerate(items):
            print(
                f"  #{i:02d}  text={text!r:<28} score={score:.4f}  "
                f"box=({int(x1):4d},{int(y1):4d})-({int(x2):4d},{int(y2):4d})"
            )
        print()

        # 只对第一帧做可视化
        if not vis_done:
            vis = img.copy()
            for i, (text, score, x1, y1, x2, y2) in enumerate(items):
                cv2.rectangle(
                    vis, (int(x1), int(y1)), (int(x2), int(y2)), (0, 0, 255), 2
                )
                # 中文用 cv2.putText 会乱码，用编号代替
                cv2.putText(
                    vis,
                    f"#{i}",
                    (int(x1), max(int(y1) - 4, 12)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (0, 255, 0),
                    1,
                    cv2.LINE_AA,
                )
            os.makedirs(os.path.dirname(VIS_PATH) or ".", exist_ok=True)
            if save_image_cn(VIS_PATH, vis):
                print(f"[debug] 可视化已保存：{VIS_PATH}（框上编号对应控制台 #序号）")
            else:
                print(f"[debug] 可视化保存失败：{VIS_PATH}")
            vis_done = True


if __name__ == "__main__":
    main()