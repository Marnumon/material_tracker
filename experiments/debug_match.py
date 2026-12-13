# 实验脚本（非业务链路）：请从项目根目录运行 python experiments/debug_match.py
# 局限：图标模板由 frame_001.png 自身裁剪，高匹配分属于循环验证，不能证明识别可靠性。
# 局限：output_log.txt 显示数量条 OCR 全部失败（原文为空）。本脚本不参与正式识别链路。

import glob
import os
import re
import cv2
import numpy as np

FRAME_PATH = os.path.join("data", "frames", "frame_001.png")
TEMPLATES_DIR = os.path.join("resources", "templates")
VIS_PATH = os.path.join("data", "debug_match_vis.png")
LOG_PATH = "output_log.txt"  # 新增日志文件

SEARCH_X1_RATIO = 0.02
SEARCH_X2_RATIO = 0.66
SEARCH_Y1_RATIO = 0.10
SEARCH_Y2_RATIO = 0.97

SCALES = [1.0]
MATCH_THRESHOLD = 0.88

# 精确的像素偏移裁剪（针对 167x131 的模板高度）
BAND_Y_OFFSET = -5  # 从模板底部往上偏 5 像素开始
BAND_HEIGHT = 38  # 往下切 38 像素（足够包住整个黑底数字条）

# 全局日志文件对象
log_file = None


def log_print(*args, **kwargs):
    """同时打印到控制台并写入文件"""
    msg = " ".join(str(a) for a in args)
    print(msg)
    if log_file:
        log_file.write(msg + "\n")


def imread_unicode(path, flags=cv2.IMREAD_COLOR):
    try:
        data = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(data, flags)
    except Exception:
        return None


def imwrite_unicode(path, img):
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img)
    if ok:
        buf.tofile(path)
    return ok


def load_template(path):
    img = imread_unicode(path, cv2.IMREAD_UNCHANGED)
    if img is None: return None
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        rgb = img[:, :, :3].astype(np.float32)
        white = np.full_like(rgb, 255.0)
        img = (rgb * alpha + white * (1 - alpha)).astype(np.uint8)
    elif img.ndim == 3 and img.shape[2] == 3:
        pass
    else:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    return img


def parse_rapidocr(result):
    if hasattr(result, "txts"):
        return [str(t) for t in (result.txts or [])]
    res_list = result[0] if isinstance(result, tuple) and len(result) > 0 else (
        result if isinstance(result, list) else [])
    return [str(entry[1]) for entry in res_list if entry and len(entry) >= 2]


def extract_number(text):
    m = re.search(r"[xX×*]\s*(\d+)", text)
    if m: return int(m.group(1))
    m = re.search(r"^\s*(\d+)\s*$", text)
    if m: return int(m.group(1))
    return None


def ocr_band(engine, band):
    if band is None or band.size == 0: return None, ""

    # 回归最朴素的处理：转灰度 -> 放大 3 倍 -> 转 3 通道
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    result = engine(img)
    texts = parse_rapidocr(result)

    for t in texts:
        n = extract_number(t)
        if n is not None:
            return n, t
    return None, " / ".join(texts)


def main():
    global log_file
    log_file = open(LOG_PATH, "w", encoding="utf-8")

    frame = imread_unicode(FRAME_PATH)
    if frame is None:
        log_print("无法读取截图")
        return
    h, w = frame.shape[:2]

    sx1, sx2 = int(w * SEARCH_X1_RATIO), int(w * SEARCH_X2_RATIO)
    sy1, sy2 = int(h * SEARCH_Y1_RATIO), int(h * SEARCH_Y2_RATIO)
    search_roi = frame[sy1:sy2, sx1:sx2]
    sh, sw = search_roi.shape[:2]

    vis = frame.copy()
    cv2.rectangle(vis, (sx1, sy1), (sx2, sy2), (0, 255, 255), 3)

    template_paths = []
    for ext in ("png", "jpg", "jpeg"):
        template_paths.extend(glob.glob(os.path.join(TEMPLATES_DIR, f"*.{ext}")))
    template_paths.sort()

    templates = []
    for path in template_paths:
        name = os.path.splitext(os.path.basename(path))[0]
        img = load_template(path)
        if img is not None:
            templates.append((name, img))

    from rapidocr import RapidOCR
    engine = RapidOCR()

    log_print("===== 模板匹配与数量识别 =====")

    used_centers = []
    pairs = []
    ocr_failed = []
    not_in_screen = []

    for name, tpl in templates:
        th, tw = tpl.shape[:2]
        if tw > sw or th > sh: continue

        try:
            res = cv2.matchTemplate(search_roi, tpl, cv2.TM_CCOEFF_NORMED)
        except cv2.error:
            continue

        _, max_val, _, max_loc = cv2.minMaxLoc(res)

        # 过滤不在屏幕内的
        if max_val < MATCH_THRESHOLD:
            not_in_screen.append(name)
            continue

        ax = sx1 + max_loc[0]
        ay = sy1 + max_loc[1]
        center = (ax + tw // 2, ay + th // 2)

        # 位置去重
        is_duplicate = False
        for uc in used_centers:
            if abs(center[0] - uc[0]) < 20 and abs(center[1] - uc[1]) < 20:
                is_duplicate = True
                break
        if is_duplicate:
            continue

        used_centers.append(center)
        cv2.rectangle(vis, (ax, ay), (ax + tw, ay + th), (0, 255, 0), 3)

        # 精确像素定位黑条
        band_x1 = ax
        band_x2 = ax + tw
        band_y1 = max(0, ay + th + BAND_Y_OFFSET)
        band_y2 = min(h, band_y1 + BAND_HEIGHT)

        band = frame[band_y1:band_y2, band_x1:band_x2]
        cv2.rectangle(vis, (band_x1, band_y1), (band_x2, band_y2), (0, 0, 255), 2)

        n, raw = ocr_band(engine, band)
        if n is not None:
            pairs.append((name, n, max_val))
            log_print(f"  {name}: x{n}（匹配分 {max_val:.4f}）")
        else:
            ocr_failed.append((name, max_val, raw))
            log_print(f"  {name}: OCR 失败（匹配分 {max_val:.4f}，原文 {raw!r}）")

    log_print("\n===== 最终配对结果 =====")
    for name, n, _ in pairs:
        log_print(f"  {name} -> {n}")

    log_print("\n===== 未识别：在截图中但 OCR 失败 =====")
    for name, score, raw in ocr_failed:
        log_print(f"  {name} (匹配分 {score:.4f}, 原文 {raw!r})")

    log_print("\n===== 未识别：分数过低，判定为不在截图中 =====")
    for name in not_in_screen:
        log_print(f"  {name}")

    imwrite_unicode(VIS_PATH, vis)
    log_print(f"\n[保存] 可视化已保存：{VIS_PATH}")
    log_print(f"[保存] 日志已保存：{LOG_PATH}")

    log_file.close()


if __name__ == "__main__":
    main()