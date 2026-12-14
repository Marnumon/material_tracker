"""材料统计器桌面入口：任务面板（主页）+ 材料差异看板（详情页）。

主页以任务列表为中心：任务名 / 状态 / 净变化 / 开始时间 / 描述，
可查看、新建、删除任务。状态只有「完成」和「进行中」两态：
完成 = 已提交 BEFORE 与 AFTER 截图 + 已分析 + 材料全部「已确认」（或用户手动确认）；其余皆为进行中。
详情页看展示材料增减：图标 + 显示名 + BEFORE/AFTER + 变化量，
增加用绿色 +N、减少用红色 -N，无法可靠比较的单边材料用橙色标记，
绝不把缺口当成 0。状态列只有「已确认」「待确认」两种，完全由用户显式核对决定，
与识别置信度、数量修改无关：双击数量可改、可删误识别、可补录漏识别，这些只写
corrections.json（原始识别 JSON 与截图一律不动），不会自动确认；选中材料点「确认」、
点「确认全部」、或双击状态列，才会写入 material_confirmations.json。
底部按钮在分析前为「开始分析」，出报告后变「重新分析」，重跑会清空旧修正与旧确认。

业务能力仍由 run.py / main.py / analyze.py / report_editor.py 提供，
本模块只负责任务面板、看板渲染与编辑交互。

用法：
    python desktop.py
    python desktop.py --check    # 只检查环境与当前任务，不打开窗口
"""

from __future__ import annotations

import argparse
import contextlib
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Any, Callable, Iterable

import history
import report_editor
from inventory import (
    corrections,
    display_names,
    excluded_materials,
    inventory_order,
    manifest,
    material_confirmations,
    run_state,
    task,
    task_labels,
    task_meta,
)
from modules import storage

# 任务面板只有两态：完成 / 进行中（内部稳定值 -> 中文标签）。
STATUS_DONE = "done"
STATUS_RUNNING = "running"
STATUS_LABELS = {STATUS_DONE: "完成", STATUS_RUNNING: "进行中"}

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DONE = object()

# 资源统一放在 resources/ 下：结算面板图标优先取 material_icons，
# 缺失时回退到 templates 里的模板图（用户放入同名 webp 即自动覆盖）。
MATERIAL_ICON_DIR = os.path.join("resources", "material_icons")
TEMPLATE_ICON_DIR = os.path.join("resources", "templates")
ICON_EXTS = (".webp", ".png", ".jpg", ".jpeg", ".bmp")
# 图标按正方形等比缩放完整显示，行高略大于图标避免上下被裁切。
ICON_SIZE = 24
ROW_HEIGHT = 32
# 详情页左侧截图区固定宽度；右侧材料列表吸收其余空间。
CAPTURE_COLUMN_WIDTH = 230

# 采集物分两类：这四种 material_id 归为「矿」，其余归为「花」。
# 用稳定的 material_id（而非显示名）判定，改显示名不影响分类。
ORE_MATERIAL_IDS = frozenset({"黑晶琉璃", "黄石榴石", "蓝晶碧玺", "紫莲刚玉"})

# 增加绿、减少红、无法比较橙。用户明确指定增绿减红（与股市惯例相反）。
COLOR_INCREASE = "#1b8f3a"
COLOR_DECREASE = "#c62828"
COLOR_UNMATCHED = "#9a6700"
COLOR_MUTED = "#666666"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="材料统计器桌面看板")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只检查环境与当前任务状态，不打开窗口",
    )
    return parser.parse_args(argv)


def paths_for_task(task_id: str) -> dict[str, str]:
    """返回某任务的分析目录、报告路径与历史页路径。"""
    analysis_dir = os.path.join(task.task_directory(task_id), "analysis")
    return {
        "analysis_dir": analysis_dir,
        "report": os.path.join(analysis_dir, "report.html"),
        "history": os.path.join(PROJECT_ROOT, history.DEFAULT_OUTPUT_DIR, "report.html"),
    }


def material_icon_path(material_id: str, project_root: str | None = None) -> str:
    """解析材料图标：resources/material_icons 优先，其次 resources/templates。

    material_id 只取 basename，避免任何路径片段穿越到图标目录之外。
    两处目录都按 ICON_EXTS 顺序探测，因此支持 webp/png/jpg 等格式；
    用户放入同名 webp 即覆盖模板图作为结算面板图标。
    """
    root = project_root or PROJECT_ROOT
    safe_id = os.path.basename(str(material_id))
    if not safe_id or safe_id in {".", ".."}:
        return ""
    for directory in (MATERIAL_ICON_DIR, TEMPLATE_ICON_DIR):
        for ext in ICON_EXTS:
            candidate = os.path.join(root, directory, safe_id + ext)
            if os.path.isfile(candidate):
                return candidate
    return ""


def _payload(path: str) -> dict[str, Any] | None:
    data = storage.load_json(path)
    if not isinstance(data, dict):
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return default


def _material_quantities(payload: dict[str, Any]) -> dict[str, dict[str, int]]:
    """把快照 payload 转成 {material_id: {quantity, stack_count}}。

    展示层排除名单内的材料（用户认定非采集物）不计入，原始 JSON 不改。
    """
    result: dict[str, dict[str, int]] = {}
    raw = payload.get("materials", {})
    if not isinstance(raw, dict):
        return result
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        material_id = str(value.get("material_id") or key)
        if excluded_materials.is_excluded(material_id):
            continue
        result[material_id] = {
            "quantity": _int(value.get("quantity", 0)),
            "stack_count": _int(value.get("stack_count", 1), 1),
        }
    return result


def _read_analysis(
    analysis_dir: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, dict[str, Any] | None] | None:
    """读取分析结果：优先 report_data.json 的 final，否则回退原始 JSON。"""
    report_payload = _payload(os.path.join(analysis_dir, "report_data.json"))
    if isinstance(report_payload, dict) and isinstance(report_payload.get("final"), dict):
        final = report_payload["final"]
        before, after, comparison = (
            final.get("before"),
            final.get("after"),
            final.get("comparison"),
        )
        if all(isinstance(item, dict) for item in (before, after, comparison)):
            return before, after, comparison, "report_data", report_payload

    before = _payload(os.path.join(analysis_dir, "before_snapshot.json"))
    after = _payload(os.path.join(analysis_dir, "after_snapshot.json"))
    comparison = _payload(os.path.join(analysis_dir, "comparison.json"))
    if all(isinstance(item, dict) for item in (before, after, comparison)):
        return before, after, comparison, "raw", None
    return None


def list_board_tasks(tasks_dir: str | None = None) -> list[dict[str, Any]]:
    """扫描可展示的任务，按 task_id 倒序（最新在前）。"""
    summaries = history.collect_tasks(tasks_dir)
    return sorted(summaries, key=lambda item: str(item.get("task_id", "")), reverse=True)


# ---- 任务面板（主页）数据层 ----
_TASK_TIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})$")


def scan_task_ids(tasks_dir: str | None = None) -> list[str]:
    """扫描 data/tasks 下全部合法任务目录（含未分析的进行中/已停止任务），倒序。"""
    root = tasks_dir or task.TASKS_DIR
    if not os.path.isdir(root):
        return []
    return sorted(
        (
            name
            for name in os.listdir(root)
            if task.is_valid_task_id(name) and os.path.isdir(os.path.join(root, name))
        ),
        reverse=True,
    )


def _display_time(value: Any) -> str:
    """把 ISO 时间戳压成 "MM-DD HH:MM"，空/非法返回空串。"""
    if not isinstance(value, str) or not value:
        return ""
    stamp = value.replace("T", " ")
    # 只保留到分钟："2026-12-13 13:33:12" -> "12-13 13:33"
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", stamp)
    if match:
        _year, month, day, hour, minute = match.groups()
        return f"{month}-{day} {hour}:{minute}"
    return stamp[:16]


def task_start_time(task_id: str, state: dict[str, Any] | None = None) -> str:
    """开始时间：优先状态文件 created_at，否则从 task_id 时间戳解析。"""
    if isinstance(state, dict) and state.get("created_at"):
        return _display_time(state.get("created_at"))
    match = _TASK_TIME_RE.fullmatch(str(task_id))
    if match:
        _year, month, day, hour, minute, _second = match.groups()
        return f"{month}-{day} {hour}:{minute}"
    return ""


NOT_CONFIRMED_LABEL = "待确认"
CONFIRMED_LABEL = "已确认"


def material_status_label(row: dict[str, Any]) -> str:
    """材料状态只有两种：已确认 / 待确认。

    只看用户是否显式确认（row["confirmed"]），与识别置信度、数量修改无关：
    - 显式确认过 → 已确认
    - 其余（含 needs_review、unmatched、改过数量但未确认）→ 待确认
    """
    return CONFIRMED_LABEL if row.get("confirmed") else NOT_CONFIRMED_LABEL


def board_all_confirmed(board: dict[str, Any] | None) -> bool:
    """看板里所有材料都「已确认」才为真；空看板不算完成。"""
    return bool(
        board
        and board.get("rows")
        and all(material_status_label(row) == CONFIRMED_LABEL for row in board["rows"])
    )


def infer_task_status(
    state: dict[str, Any] | None,
    has_before: bool,
    has_after: bool,
    has_report: bool,
    materials_all_confirmed: bool = False,
) -> str:
    """面板只有两态：完成 / 进行中。

    「完成」要求：已提交 BEFORE 截图、已提交 AFTER 截图、已生成分析报告，
    且材料全部「已确认」。历史 confirmed_at 不再参与判定；state 参数仅为
    保持调用签名保留。缺任何一项（含采集/分析中途、失败、有待确认材料）都是「进行中」。
    """
    if has_before and has_after and has_report and materials_all_confirmed:
        return STATUS_DONE
    return STATUS_RUNNING


def _default_has_frames(task_id: str, phase: str) -> bool:
    """默认帧存在性检查：目录下是否有 frame_NNN.png。"""
    try:
        return bool(manifest.scan_frames(task.round_directory(task_id, phase)))
    except OSError:
        return False


def build_task_rows(
    tasks_dir: str | None = None,
    summaries: list[dict[str, Any]] | None = None,
    labels: dict[str, str] | None = None,
    notes: dict[str, str] | None = None,
    state_loader: Callable[[str], dict[str, Any] | None] | None = None,
    has_frames: Callable[[str, str], bool] | None = None,
    board_loader: Callable[[str], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """聚合任务面板行：扫描全部任务，合并状态/汇总/显示名/备注。

    依赖全部可注入，便于纯逻辑测试（不触碰真实目录与截图）。
    """
    root = tasks_dir or task.TASKS_DIR
    summary_map = {
        str(item.get("task_id")): item
        for item in (summaries if summaries is not None else history.collect_tasks(root))
    }
    labels = labels if labels is not None else task_labels.load()
    notes = notes if notes is not None else task_meta.load()
    load_state = state_loader or run_state.load
    check_frames = has_frames or _default_has_frames
    load_board_for = board_loader or load_board

    rows: list[dict[str, Any]] = []
    for task_id in scan_task_ids(root):
        summary = summary_map.get(task_id, {})
        state = load_state(task_id)
        report_path = os.path.join(task.task_directory(task_id), "analysis", "report.html")
        has_report = bool(summary.get("report_path")) or os.path.isfile(report_path)
        has_before = check_frames(task_id, task.PHASE_BEFORE)
        has_after = check_frames(task_id, task.PHASE_AFTER)
        # 材料全部「已确认」即可判完成；有报告但没有看板数据时视为未确认。
        board = load_board_for(task_id) if has_report else None
        status = infer_task_status(
            state, has_before, has_after, has_report, board_all_confirmed(board)
        )
        delta = summary.get("net_delta")
        rows.append(
            {
                "task_id": task_id,
                "name": task_labels.display_label(task_id, summary, labels),
                "status": status,
                "status_label": STATUS_LABELS.get(status, status),
                "net_delta": delta if isinstance(delta, int) and not isinstance(delta, bool) else None,
                "started_at": task_start_time(task_id, state),
                "description": task_meta.get_note(task_id, notes),
                "has_report": has_report,
                # 任何任务都可进入：有报告看看板，无报告进采集区继续完成。
                "can_view": True,
            }
        )
    return rows


def format_net_delta(value: Any) -> str:
    """任务面板净变化：增加 +N、减少 -N、未知显示破折号；数量带点号分组。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return "—"
    if value > 0:
        return "+" + format_count(value)
    if value < 0:
        return "-" + format_count(abs(value))
    return "0"


# ---- 图片查看器辅助（纯函数，便于测试）----
def fit_image_scale(img_size: tuple[int, int], view_size: tuple[int, int], padding: int = 24) -> float:
    """计算「适应窗口」缩放比：完整放入视图，且小图不放大（最大 1.0）。"""
    img_w, img_h = img_size
    view_w, view_h = view_size
    if img_w <= 0 or img_h <= 0 or view_w <= 0 or view_h <= 0:
        return 1.0
    avail_w = max(1, view_w - padding)
    avail_h = max(1, view_h - padding)
    return min(1.0, avail_w / img_w, avail_h / img_h)


def zoom_at_point(
    scale: float,
    offset: tuple[float, float],
    point: tuple[float, float],
    factor: float,
    bounds: tuple[float, float] = (0.1, 8.0),
) -> tuple[float, tuple[float, float]]:
    """以鼠标 point 为锚点缩放：锚点在画面中的位置保持不变。

    scale 为当前缩放比，offset 为图片左上角相对画布的偏移；返回新 scale 与新 offset。
    """
    new_scale = min(bounds[1], max(bounds[0], scale * factor))
    ratio = new_scale / scale
    px, py = point
    ox, oy = offset
    new_offset = (px - (px - ox) * ratio, py - (py - oy) * ratio)
    return new_scale, new_offset


# ---- 采集截图数据层（纯函数，便于测试；不触碰识别证据）----
_CAPTURE_DONE = "__capture_done__"
_FRAME_NAME_RE = re.compile(r"^frame_(\d+)\.png$")


def capture_done_token(phase: str) -> tuple[str, str]:
    """采集子进程结束消息：与 analyze 的普通 DONE 区分开。"""
    return (_CAPTURE_DONE, phase)


def is_capture_done(item: Any) -> str | None:
    """若 item 是采集结束消息则返回 phase，否则返回 None。"""
    if isinstance(item, tuple) and len(item) == 2 and item[0] == _CAPTURE_DONE:
        return str(item[1])
    return None


def has_report(task_id: str) -> bool:
    """任务是否已生成分析报告：决定右侧材料区是否渲染、截图区是否锁定。"""
    return os.path.isfile(paths_for_task(task_id)["report"])


def detail_mode(task_id: str) -> str:
    """按报告判定材料区状态（左侧截图区始终显示，与此无关）。"""
    return "board" if has_report(task_id) else "collect"


def analysis_button_spec(task_id: str, busy: bool = False) -> dict[str, Any]:
    """详情页分析按钮文案/可用性/提示：未出报告为「开始分析」，已出报告为「重新分析」。

    有报告时按钮仍可点，用户无需回到看板或菜单即可用同一批截图重跑分析。
    busy 是后台任务占用标记，与截图是否就绪分开判定。
    """
    before_ready = bool(phase_frames(task_id, task.PHASE_BEFORE))
    after_ready = bool(phase_frames(task_id, task.PHASE_AFTER))
    reanalyze = has_report(task_id)
    if busy:
        hint = "正在分析，请稍候"
    elif not before_ready and not after_ready:
        hint = "请为采集前和采集后各提交至少一张截图"
    elif not (before_ready and after_ready):
        hint = "还需提交另一轮截图后即可开始分析"
    elif reanalyze:
        hint = "已有分析结果；点「重新分析」会覆盖当前结果与此前修正"
    else:
        hint = "两轮截图已就绪，可开始分析"
    return {
        "text": "重新分析" if reanalyze else "开始分析",
        "enabled": before_ready and after_ready and not busy,
        "hint": hint,
    }


def clear_old_corrections(task_id: str) -> bool:
    """重新分析前清空用户修正，使新一轮识别结果直接生效；失败返回 False。

    只写 corrections.json，不碰原始识别 JSON 与截图。
    """
    analysis_dir = paths_for_task(task_id)["analysis_dir"]
    return corrections.save_corrections(task_id, analysis_dir, []) is not None


def create_new_task(now: Any = None) -> str:
    """本地新建一个任务：生成 ID、建两轮目录、初始化「进行中」状态、写为当前任务。

    不启动任何子进程、不等待截图；调用方可直接进入该任务的采集区继续。
    同秒重复创建时自动追加数字后缀，避免覆盖。
    """
    from datetime import datetime

    moment = now if isinstance(now, datetime) else None
    base = task.generate_task_id(moment)
    task_id = base
    suffix = 2
    while os.path.isdir(task.task_directory(task_id)):
        task_id = f"{base}_{suffix}"
        suffix += 1
    for phase in (task.PHASE_BEFORE, task.PHASE_AFTER):
        os.makedirs(task.round_directory(task_id, phase), exist_ok=True)
    run_state.set_status(
        task_id,
        run_state.STATUS_WAITING_BEFORE,
        "新任务已创建，请提交采集前 / 采集后截图",
    )
    task.write_current_task_id(task_id)
    return task_id


def phase_frames(task_id: str, phase: str) -> list[str]:
    """列出某轮已提交的截图帧（按编号排序）。"""
    try:
        return manifest.scan_frames(task.round_directory(task_id, phase))
    except OSError:
        return []


def _next_frame_number(frames: list[str]) -> int:
    """从帧路径列表求最大 frame_NNN 编号。"""
    highest = 0
    for path in frames:
        match = _FRAME_NAME_RE.fullmatch(os.path.basename(path))
        if match:
            highest = max(highest, int(match.group(1)))
    return highest


def import_image_files(task_id: str, phase: str, src_paths: list[str]) -> dict[str, Any]:
    """把用户选择的本地图片导入为采集帧（统一转 PNG、不缩放），只追加不覆盖。

    编号从目录内最大帧号继续；导入成功后重建 manifest。
    """
    result: dict[str, Any] = {"ok": False, "imported": [], "errors": []}
    if not task.is_valid_phase(phase):
        result["errors"].append(f"非法采集阶段：{phase}")
        return result
    directory = task.round_directory(task_id, phase)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        result["errors"].append(f"无法创建目录：{exc}")
        return result

    counter = _next_frame_number(phase_frames(task_id, phase))
    try:
        from PIL import Image
    except ImportError:
        result["errors"].append("缺少 Pillow，无法导入图片")
        return result

    for src in src_paths:
        if not isinstance(src, str) or not os.path.isfile(src):
            result["errors"].append(f"文件不存在：{src}")
            continue
        counter += 1
        dst = os.path.join(directory, f"frame_{counter:03d}.png")
        try:
            with Image.open(src) as img:
                img.convert("RGB").save(dst, "PNG")
        except Exception as exc:
            counter -= 1
            result["errors"].append(f"导入失败 {os.path.basename(src)}：{exc}")
            continue
        result["imported"].append(dst)

    if not result["imported"]:
        return result
    if not manifest.write_manifest(task_id, phase, directory):
        result["errors"].append("截图已导入，但 manifest 写入失败")
        return result
    result["ok"] = True
    return result


def remove_phase_frame(task_id: str, phase: str, frame_path: str) -> bool:
    """删除单个采集帧并重建 manifest；只允许删该 phase 目录内的 frame_NNN.png。"""
    if not task.is_valid_phase(phase):
        return False
    directory = os.path.abspath(task.round_directory(task_id, phase))
    target = os.path.abspath(frame_path)
    if os.path.dirname(target) != directory:
        return False
    if not _FRAME_NAME_RE.fullmatch(os.path.basename(target)):
        return False
    if not os.path.isfile(target):
        return False
    try:
        os.remove(target)
    except OSError as exc:
        print(f"[desktop] 删除截图失败：{exc}")
        return False
    manifest.write_manifest(task_id, phase, directory)
    return True


def load_board(
    task_id: str,
    analysis_dir: str | None = None,
    names: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """构造看板数据：差异行 + 摘要 + 可编辑快照。缺分析结果返回 None。"""
    directory = analysis_dir or paths_for_task(task_id)["analysis_dir"]
    loaded = _read_analysis(directory)
    if loaded is None:
        return None
    before, after, comparison, source, report_payload = loaded

    before_mats = _material_quantities(before)
    after_mats = _material_quantities(after)
    names = names if names is not None else display_names.load()

    applied = [] if not report_payload else report_payload.get("corrections", {}).get("applied", [])
    if not isinstance(applied, list):
        applied = []
    corrected_ids = {str(item.get("material_id", "")) for item in applied if isinstance(item, dict)}
    confirmed_ids = material_confirmations.load_confirmations(directory)

    rows: list[dict[str, Any]] = []
    for item in comparison.get("net", []) or []:
        if not isinstance(item, dict):
            continue
        material_id = str(item.get("material_id", ""))
        if not material_id or excluded_materials.is_excluded(material_id):
            continue
        before_qty = before_mats.get(material_id, {}).get("quantity")
        after_qty = after_mats.get(material_id, {}).get("quantity")
        delta = _int(item.get("delta", 0))
        rows.append(
            {
                "material_id": material_id,
                "display": display_names.display_name(material_id, names),
                "before": before_qty,
                "after": after_qty,
                "delta": delta,
                "kind": "changed",
                "status": str(item.get("status", "ok")),
                "reason": str(item.get("reason", "")),
                "source": "user" if material_id in corrected_ids else "machine",
                "confirmed": material_id in confirmed_ids,
                "icon": material_icon_path(material_id),
            }
        )
    for item in comparison.get("unmatched", []) or []:
        if not isinstance(item, dict):
            continue
        material_id = str(item.get("material_id", ""))
        if not material_id or excluded_materials.is_excluded(material_id):
            continue
        quantity = _int(item.get("quantity", 0))
        present_in = str(item.get("present_in", ""))
        rows.append(
            {
                "material_id": material_id,
                "display": display_names.display_name(material_id, names),
                "before": quantity if present_in == "before" else None,
                "after": quantity if present_in == "after" else None,
                "delta": None,
                "kind": "unmatched",
                "status": "needs_review",
                "reason": str(item.get("reason", "")),
                "source": "user" if material_id in corrected_ids else "machine",
                "confirmed": material_id in confirmed_ids,
                "icon": material_icon_path(material_id),
            }
        )

    # 按游戏背包默认顺序排列，方便用户对照背包逐项核对；不用变化量排序。
    inventory_order.sort_rows(rows)
    return {
        "task_id": task_id,
        "source": source,
        "rows": rows,
        "changed_count": sum(1 for row in rows if row["kind"] == "changed"),
        "unmatched_count": sum(1 for row in rows if row["kind"] == "unmatched"),
        "review_count": sum(1 for row in rows if row["status"] == "needs_review"),
        "corrected_count": len(corrected_ids),
        "desired_before": before_mats,
        "desired_after": after_mats,
    }


def format_count(value: int) -> str:
    """把整数按三位加点号分组，便于读取位数：1000000 -> 1.000.000。

    仅用于展示；编辑与计算始终用纯整数，分隔符只是渲染结果。
    """
    sign = "-" if value < 0 else ""
    digits = str(abs(value))
    parts = []
    while digits:
        parts.append(digits[-3:])
        digits = digits[:-3]
    return sign + ".".join(reversed(parts))


def format_delta(row: dict[str, Any]) -> str:
    """变化量文本：增加 +N，减少 -N，无法比较显示破折号；数量按千分位点号分组。"""
    if row.get("kind") == "unmatched" or row.get("delta") is None:
        return "—"
    delta = _int(row.get("delta", 0))
    if delta > 0:
        return "+" + format_count(delta)
    if delta < 0:
        return "-" + format_count(abs(delta))
    return "0"


def category_net_totals(rows: list[dict[str, Any]]) -> dict[str, int]:
    """按矿/花两类汇总「本次净变化量」（delta 之和）。

    口径（用户确认）：
    - 只统计有可靠 delta 的 changed 行；unmatched 无 delta（缺失侧不可信），
      一律不参与，绝不把缺口当 0 或臆造数量。
    - delta 非整数的行跳过。
    - 矿：material_id 在 ORE_MATERIAL_IDS 内；其余全部计入花。
    返回 {"ore": int, "flower": int}，均为净变化（可为负）。
    """
    totals = {"ore": 0, "flower": 0}
    for row in rows:
        if row.get("kind") != "changed":
            continue
        delta = row.get("delta")
        if not isinstance(delta, int) or isinstance(delta, bool):
            continue
        key = "ore" if str(row.get("material_id", "")) in ORE_MATERIAL_IDS else "flower"
        totals[key] += delta
    return totals


def format_category_summary(totals: dict[str, int]) -> str:
    """生成「矿 X - 花 Y」文本，数量用 format_count 千分位格式，含正负号。"""
    def signed(value: int) -> str:
        if value > 0:
            return "+" + format_count(value)
        if value < 0:
            return "-" + format_count(abs(value))
        return "0"

    return f"矿 {signed(_int(totals.get('ore', 0)))} - 花 {signed(_int(totals.get('flower', 0)))}"


def row_color(row: dict[str, Any]) -> str:
    """按用户约定：增加绿、减少红、无法比较橙。"""
    if row.get("kind") == "unmatched" or row.get("delta") is None:
        return COLOR_UNMATCHED
    delta = _int(row.get("delta", 0))
    return COLOR_INCREASE if delta > 0 else COLOR_DECREASE


def apply_inline_quantity(row: dict[str, Any], column: str, value: int) -> dict[str, Any]:
    """双击编辑 before/after 后生成新行；变化量一律由程序重算，不让用户填。

    只允许改 'before'/'after'，value 必须是非负整数。
    两侧都有值 -> kind=changed、delta=after-before、标记为用户修正；
    仅一侧有值 -> kind=unmatched、delta=None（缺口不当 0）。
    """
    if column not in ("before", "after"):
        raise ValueError(f"不允许编辑的列：{column!r}")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"数量必须是非负整数：{value!r}")
    updated = dict(row)
    updated[column] = value
    before = updated.get("before")
    after = updated.get("after")
    if before is not None and after is not None:
        updated["delta"] = after - before
        updated["kind"] = "changed"
    else:
        updated["delta"] = None
        updated["kind"] = "unmatched"
        updated["status"] = "needs_review"
    updated["source"] = "user"
    return updated


def save_board_edits(
    task_id: str,
    desired_before: dict[str, dict[str, int]],
    desired_after: dict[str, dict[str, int]],
    note: str = "桌面看板修正",
) -> dict[str, Any]:
    """保存看板编辑：复用编辑页的求差逻辑，只写修正和派生产物。"""
    analysis_dir = paths_for_task(task_id)["analysis_dir"]
    return report_editor.save_edited_report(
        task_id, analysis_dir, desired_before, desired_after, note
    )


def save_material_confirmations(
    task_id: str,
    material_ids: Iterable[str],
    analysis_dir: str | None = None,
) -> bool:
    """保存用户显式确认的材料集合；只写确认记录，不动识别证据与修正。"""
    directory = analysis_dir or paths_for_task(task_id)["analysis_dir"]
    return material_confirmations.save_confirmations(task_id, directory, material_ids)


def clear_material_confirmations(task_id: str, analysis_dir: str | None = None) -> bool:
    """清空任务确认记录（重新分析时调用）。"""
    directory = analysis_dir or paths_for_task(task_id)["analysis_dir"]
    return material_confirmations.clear_confirmations(directory)


def status_text(task_id: str | None = None) -> str:
    """生成可显示的任务状态摘要；没有任务时给出明确提示。"""
    current = task_id or task.read_current_task_id()
    if not current:
        return "当前没有任务；请先从「任务」菜单开始采集或一键流程。"

    lines = [f"任务：{current}"]
    state = run_state.load(current)
    if state is None:
        lines.append("状态：无状态文件（会根据截图与 manifest 推断）")
    else:
        lines.append(f"状态：{state.get('status', 'unknown')}")
        lines.append(f"说明：{state.get('message', '')}")
        lines.append(f"更新：{state.get('updated_at', '')}")

    task_dir = task.task_directory(current)
    for phase in (task.PHASE_BEFORE, task.PHASE_AFTER):
        manifest_path = os.path.join(task_dir, phase, manifest.MANIFEST_NAME)
        lines.append(f"{phase.upper()} manifest：{'有' if os.path.isfile(manifest_path) else '无'}")

    paths = paths_for_task(current)
    lines.append(f"报告：{'有' if os.path.isfile(paths['report']) else '无'}")
    return "\n".join(lines)


def open_in_browser(path: str) -> bool:
    """用系统浏览器打开本地 HTML；文件不存在时返回 False。"""
    target = os.path.abspath(path)
    if not os.path.isfile(target):
        return False
    webbrowser.open(Path(target).as_uri())
    return True


class QueueWriter:
    """把 print 输出转发到线程安全队列。"""

    def __init__(self, output: "queue.Queue[Any]") -> None:
        self.output = output

    def write(self, text: str) -> None:
        if text:
            self.output.put(text)

    def flush(self) -> None:
        return None


def execute(
    label: str,
    func: Callable[..., Any],
    args: tuple[Any, ...] = (),
    output: "queue.Queue[Any] | None" = None,
) -> Any:
    """在调用线程执行一个业务入口，并把输出与结束信号写入队列。"""
    target = output if output is not None else queue.Queue()
    target.put(f"\n>>> {label}\n")
    try:
        with contextlib.redirect_stdout(QueueWriter(target)), contextlib.redirect_stderr(
            QueueWriter(target)
        ):
            result = func(*args)
        target.put(f"<<< {label} 完成（结果：{result}）\n")
        return result
    except Exception:
        target.put(f"<<< {label} 失败：\n{traceback.format_exc()}\n")
        return None
    finally:
        target.put(DONE)


# ---- 子进程管理（stop 需要能立即终止正在采集的进程）----
def build_command(kind: str, task_id: str | None = None) -> list[str]:
    """根据动作生成子进程 argv。kind: new/capture_before/capture_after/analyze。"""
    py = sys.executable
    root = PROJECT_ROOT
    if kind in ("new", "run"):
        return [py, os.path.join(root, "run.py"), "--restart"]
    if kind == "capture_before":
        args = [py, os.path.join(root, "main.py"), "--phase", "before"]
        if task_id:
            args += ["--task-id", task_id]
        return args
    if kind == "capture_after":
        args = [py, os.path.join(root, "main.py"), "--phase", "after"]
        if task_id:
            args += ["--task-id", task_id]
        return args
    if kind == "analyze":
        if not task_id:
            raise ValueError("分析需要 task_id")
        return [py, os.path.join(root, "analyze.py"), "--task-id", task_id]
    raise ValueError(f"未知动作：{kind!r}")


def start_process(kind: str, task_id: str | None = None) -> subprocess.Popen:
    """启动长任务子进程：无缓冲输出、stderr 合并进 stdout，独立进程组便于整组终止。"""
    cmd = build_command(kind, task_id)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs: dict[str, Any] = {
        "cwd": PROJECT_ROOT,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def pump_process(
    proc: subprocess.Popen,
    label: str,
    output: "queue.Queue[Any]",
    done_token: Any = DONE,
) -> None:
    """后台读子进程输出进队列，结束时写完成标记与 done_token。"""
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            output.put(line)
    except (OSError, ValueError):
        pass
    finally:
        output.put(f"<<< {label} 结束（退出码 {proc.returncode}）\n")
        output.put(done_token)


class ImageViewer:
    """独立居中的图片查看窗口：滚轮以鼠标为锚点缩放，左键拖拽平移。

    - 打开时在屏幕正中央，尺寸自适应图片但不超过屏幕 90%。
    - 滚轮缩放（Windows/Mac 的 MouseWheel，Linux 的 Button-4/5）。
    - 按住左键拖动图片平移；工具栏提供「适应窗口 / 1:1」。
    - 图片用 Canvas 承载，缩略图点击时由 DesktopApp 打开本窗口。
    """

    def __init__(self, parent: Any, path: str, title: str = "") -> None:
        import tkinter as tk

        self.tk = tk
        self.path = path
        self._image = self._load_image(path)  # PIL Image 对象
        self._photo: Any = None
        self.scale = 1.0
        self.offset: tuple[float, float] = (0.0, 0.0)
        self._drag_start: tuple[float, float] | None = None

        self.win = tk.Toplevel(parent)
        self.win.title(title or os.path.basename(path))
        self._center_window()

        # 工具栏
        bar = tk.Frame(self.win)
        bar.pack(side="top", fill="x")
        tk.Button(bar, text="适应窗口", command=self.fit_window).pack(side="left", padx=(8, 4), pady=6)
        tk.Button(bar, text="1:1", command=self.actual_size).pack(side="left", padx=4, pady=6)

        # 画布承载图片
        self.canvas = tk.Canvas(self.win, bg="#2b2b2b", highlightthickness=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self._canvas_item = self.canvas.create_image(0, 0, anchor="nw")

        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", self._on_wheel_linux)
        self.canvas.bind("<Button-5>", self._on_wheel_linux)
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.win.bind("<Escape>", lambda _e: self.win.destroy())

        # 窗口首次真实渲染后画布尺寸才准确，延迟一帧再做初始适配。
        self.win.after(50, self.fit_window)

    def _load_image(self, path: str) -> Any:
        from PIL import Image

        self._resample = getattr(Image, "LANCZOS", 3)
        return Image.open(path).convert("RGBA")

    # 查看窗口尽量小，避免遮挡后面的材料列表；图片再大也靠滚轮缩放查看细节。
    MAX_VIEWER_SIZE = (720, 540)
    MIN_VIEWER_SIZE = (360, 280)

    def _center_window(self) -> None:
        """屏幕正中打开，窗口取图片与屏幕的较小值，并有绝对尺寸上限。"""
        img_w, img_h = self._image.size
        screen_w = self.win.winfo_screenwidth()
        screen_h = self.win.winfo_screenheight()
        max_w, max_h = self.MAX_VIEWER_SIZE
        min_w, min_h = self.MIN_VIEWER_SIZE
        win_w = min(img_w + 40, max_w, int(screen_w * 0.5))
        win_h = min(img_h + 60, max_h, int(screen_h * 0.5))
        win_w, win_h = max(win_w, min_w), max(win_h, min_h)
        self._win_size = (win_w, win_h)
        x = (screen_w - win_w) // 2
        y = (screen_h - win_h) // 2
        self.win.geometry(f"{win_w}x{win_h}+{x}+{y}")

    def _canvas_size(self) -> tuple[int, int]:
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if width <= 1 or height <= 1:
            # 窗口尚未渲染时 canvas 尺寸为 1，退回窗口尺寸（扣工具栏）兜底。
            width, height = self._win_size[0], max(1, self._win_size[1] - 40)
        return (width, height)

    def _render(self) -> None:
        from PIL import ImageTk

        width = max(1, int(self._image.width * self.scale))
        height = max(1, int(self._image.height * self.scale))
        resized = self._image.resize((width, height), self._resample)
        self._photo = ImageTk.PhotoImage(resized)
        self.canvas.itemconfig(self._canvas_item, image=self._photo)
        self.canvas.coords(self._canvas_item, self.offset[0], self.offset[1])

    def fit_window(self) -> None:
        """缩放并居中，使整张图片落在当前窗口内（小图不放大）。"""
        self.scale = fit_image_scale(self._image.size, self._canvas_size())
        cw, ch = self._canvas_size()
        self.offset = (
            (cw - self._image.width * self.scale) / 2,
            (ch - self._image.height * self.scale) / 2,
        )
        self._render()

    def actual_size(self) -> None:
        self.scale = 1.0
        cw, ch = self._canvas_size()
        self.offset = (
            (cw - self._image.width) / 2,
            (ch - self._image.height) / 2,
        )
        self._render()

    def _zoom_center(self, factor: float) -> None:
        """以画布正中央为锚点缩放：图片中心不移动，避免鼠标位置缩放导致图片乱跑。"""
        cw, ch = self._canvas_size()
        self.scale, self.offset = zoom_at_point(
            self.scale, self.offset, (cw / 2, ch / 2), factor
        )
        self._render()

    def _on_wheel(self, event: Any) -> None:
        self._zoom_center(1.1 if event.delta > 0 else 1 / 1.1)

    def _on_wheel_linux(self, event: Any) -> None:
        self._zoom_center(1.1 if getattr(event, "num", 4) == 4 else 1 / 1.1)

    def _on_drag_start(self, event: Any) -> None:
        self._drag_start = (float(event.x), float(event.y))

    def _on_drag_move(self, event: Any) -> None:
        if self._drag_start is None:
            return
        dx = float(event.x) - self._drag_start[0]
        dy = float(event.y) - self._drag_start[1]
        self.offset = (self.offset[0] + dx, self.offset[1] + dy)
        self._drag_start = (float(event.x), float(event.y))
        self.canvas.coords(self._canvas_item, self.offset[0], self.offset[1])

    def _on_drag_end(self, _event: Any) -> None:
        self._drag_start = None


class DesktopApp:
    """主窗口：任务面板（主页）+ 差异看板（详情页），两页 tkraise 切换。

    主页借鉴 IDM：顶部功能菜单 + 主操作按钮 + 任务列表表格；
    详情页是差异看板，左上角为「返回任务列表」按钮。
    """

    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = tk.Tk()
        self.root.title("材料统计器")
        # 默认即最小尺寸，用户可自行拉大窗口。
        self.root.geometry("820x560")
        self.root.minsize(820, 560)

        self.output: "queue.Queue[Any]" = queue.Queue()
        self.busy = False
        self.menu_busy_items: list[Any] = []
        self.icons: dict[str, Any] = {}
        self.has_pil = False
        try:
            from PIL import Image, ImageTk

            self._image = Image
            self._imagetk = ImageTk
            self.has_pil = True
        except ImportError:
            self._image = None
            self._imagetk = None

        self.current_task: str | None = None
        self.board: dict[str, Any] | None = None
        self.proc: subprocess.Popen | None = None
        self.proc_task: str | None = None
        self.capture_procs: dict[str, subprocess.Popen] = {}
        self._page: str = "home"

        # 两页叠放在同一单元格，用 tkraise 切换显示。
        self.page_home = ttk.Frame(self.root)
        self.page_detail = ttk.Frame(self.root)
        self.page_home.grid(row=0, column=0, sticky="nsew")
        self.page_detail.grid(row=0, column=0, sticky="nsew")
        for page in (self.page_home, self.page_detail):
            page.columnconfigure(0, weight=1)
            page.rowconfigure(0, weight=1)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        self._build_menu()
        self._build_home()
        self._build_detail()

        self._show_home()
        self.root.after(100, self._poll)

    # ---------- 页面切换 ----------
    def _show_home(self) -> None:
        self._page = "home"
        self._refresh_task_list()
        self.page_home.tkraise()

    def _show_detail(self, task_id: str) -> None:
        self._page = "detail"
        self.current_task = task_id
        # 左侧截图区始终显示（位置固定）；右侧材料列表仅在已出报告时渲染，
        # 否则显示占位提示——这就是新建任务与已分析任务在详情页的唯一区别。
        self._refresh_collect_area()
        if has_report(task_id):
            self._select_task(task_id)
        else:
            self._show_empty("提交采集前/采集后截图并分析后，这里显示材料差异")
        self.page_detail.tkraise()

    # ---------- 构建：菜单 ----------
    def _build_menu(self) -> None:
        tk = self.tk
        menubar = tk.Menu(self.root)

        task_menu = tk.Menu(menubar, tearoff=0)
        task_menu.add_command(label="新建任务", command=self._new_task)
        task_menu.add_command(label="重新分析当前任务", command=self._analyze)
        menubar.add_cascade(label="任务", menu=task_menu)
        self.task_menu = task_menu

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="返回任务列表", command=self._show_home)
        view_menu.add_command(label="打开 HTML 报告", command=self._open_report)
        view_menu.add_command(label="打开历史趋势页", command=lambda: self._open_path("history"))
        menubar.add_cascade(label="视图", menu=view_menu)

        self.root.configure(menu=menubar)

    # ---------- 构建：主页任务面板 ----------
    def _build_home(self) -> None:
        tk = self.tk
        ttk = self.ttk
        page = self.page_home
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)

        # 主操作按钮栏（应用名已在窗口标题展示，不再重复放标题）
        bar = ttk.Frame(page, padding=(14, 8, 12, 8))
        bar.grid(row=0, column=0, sticky="ew")
        self.view_btn = ttk.Button(bar, text="查看任务", command=self._view_selected, state="disabled")
        self.view_btn.grid(row=0, column=0, padx=(0, 4))
        self.new_btn = ttk.Button(bar, text="新建任务", command=self._new_task)
        self.new_btn.grid(row=0, column=1, padx=4)
        self.delete_btn_home = ttk.Button(bar, text="删除任务", command=self._delete_selected, state="disabled")
        self.delete_btn_home.grid(row=0, column=2, padx=4)
        self.delete_all_btn = ttk.Button(bar, text="删除全部", command=self._delete_all)
        self.delete_all_btn.grid(row=0, column=3, padx=4)

        # 任务列表表格
        frame = ttk.Frame(page, padding=(14, 0, 12, 4))
        frame.grid(row=1, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        columns = ("status", "net", "start", "description")
        self.task_tree = ttk.Treeview(frame, columns=columns, show="tree headings", height=18)
        self.task_tree.heading("#0", text="任务名")
        self.task_tree.heading("status", text="状态")
        self.task_tree.heading("net", text="净变化")
        self.task_tree.heading("start", text="开始时间")
        self.task_tree.heading("description", text="描述")
        self.task_tree.column("#0", width=180, stretch=True)
        self.task_tree.column("status", width=90, anchor="center")
        self.task_tree.column("net", width=140, anchor="center")
        self.task_tree.column("start", width=130, anchor="center")
        self.task_tree.column("description", width=280, stretch=True)
        self.task_tree.tag_configure("increase", foreground=COLOR_INCREASE)
        self.task_tree.tag_configure("decrease", foreground=COLOR_DECREASE)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=scroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.task_tree.bind("<<TreeviewSelect>>", self._on_task_row_selected)
        self.task_tree.bind("<Double-Button-1>", self._on_home_cell_double)

        self.home_status_var = tk.StringVar(value="就绪")
        ttk.Label(page, textvariable=self.home_status_var, foreground=COLOR_MUTED).grid(
            row=2, column=0, sticky="w", padx=(18, 12), pady=(2, 10)
        )

    # ---------- 构建：详情页（左截图 + 右材料列表） ----------
    def _build_detail(self) -> None:
        ttk = self.ttk
        page = self.page_detail
        page.columnconfigure(0, weight=1)
        # 覆盖 __init__ 里为旧叠放结构设的 row0 weight：顶部/底部栏不伸展，仅主体行伸展。
        page.rowconfigure(0, weight=0)
        page.rowconfigure(1, weight=1)
        page.rowconfigure(2, weight=0)

        # 顶部栏（返回 / 任务名 / 摘要 / 图例）——整页共享一份。
        self._build_detail_top()

        # 主体：左侧截图区固定宽度、始终显示；右侧材料列表随窗口伸展。
        body = ttk.Frame(page, padding=(12, 4, 12, 0))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self.capture_column = ttk.Frame(body, width=CAPTURE_COLUMN_WIDTH)
        self.capture_column.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.capture_column.columnconfigure(0, weight=1)
        self.capture_column.rowconfigure(1, weight=1)
        self.capture_column.rowconfigure(2, weight=1)
        self._build_capture_column(self.capture_column)

        self.board_area = ttk.Frame(body)
        self.board_area.grid(row=0, column=1, sticky="nsew")
        self.board_area.columnconfigure(0, weight=1)
        self.board_area.rowconfigure(0, weight=1)
        self._build_table()
        self._build_bottom()

        # 底部：分析按钮 + 状态提示——整页共享一份。
        self._build_detail_foot()

    # ---------- 左侧截图区（始终显示；两轮上下排列，共享一份快捷键说明） ----------
    def _build_capture_column(self, parent: Any) -> None:
        """左侧截图栏：一份快捷键说明 + 上「采集前」、下「采集后」两个截图区。

        位置固定不随任务状态变化：新建任务时左右布局一致，区别仅在右侧有无材料列表。
        """
        ttk = self.ttk

        ttk.Label(
            parent,
            text="Ctrl + Alt + S 截图一次\nCtrl + Alt + Enter 结束截图",
            foreground=COLOR_MUTED,
            justify="left",
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self._build_capture_zone(parent, task.PHASE_BEFORE, "采集前截图", 1)
        self._build_capture_zone(parent, task.PHASE_AFTER, "采集后截图", 2)

    def _build_capture_zone(self, parent: Any, phase: str, title: str, row: int) -> None:
        """构建单个截图区：开始截图/选择文件按钮 + 计数 + 缩略图预览。"""
        tk = self.tk
        ttk = self.ttk
        zone = ttk.LabelFrame(parent, text=title, padding=8)
        zone.grid(row=row, column=0, sticky="nsew", pady=(0, 6))
        zone.columnconfigure(0, weight=1)
        zone.rowconfigure(2, weight=1)

        btns = ttk.Frame(zone)
        btns.grid(row=0, column=0, sticky="ew")
        ttk.Button(btns, text="开始截图", command=lambda: self._start_hotkey_capture(phase)).grid(
            row=0, column=0, padx=(0, 6)
        )
        ttk.Button(btns, text="选择文件", command=lambda: self._choose_files(phase)).grid(
            row=0, column=1, padx=(0, 6)
        )

        count_var = tk.StringVar(value="已提交 0 张")
        setattr(self, f"_{phase}_count_var", count_var)
        ttk.Label(zone, textvariable=count_var).grid(row=1, column=0, sticky="w", pady=(4, 2))

        # 缩略图容器：每张图一个带「×」删除按钮的小卡片，一行 2 张（× 在正下方）。
        thumbs = ttk.Frame(zone)
        thumbs.grid(row=2, column=0, sticky="nsew")
        thumbs.columnconfigure(0, weight=1)
        setattr(self, f"_{phase}_thumbs", thumbs)
        setattr(self, f"_{phase}_thumb_refs", [])

    def _build_detail_foot(self) -> None:
        """页面底部：分析按钮（未出报告时可用）+ 状态提示——整页共享一份。"""
        tk = self.tk
        ttk = self.ttk
        foot = ttk.Frame(self.page_detail, padding=(12, 8, 12, 12))
        foot.grid(row=2, column=0, sticky="ew")
        self.analyze_btn = ttk.Button(foot, text="开始分析", command=self._start_analysis)
        self.analyze_btn.grid(row=0, column=0, padx=(0, 8))
        self.collect_status_var = tk.StringVar(value="")
        ttk.Label(foot, textvariable=self.collect_status_var, foreground=COLOR_MUTED).grid(
            row=0, column=1, sticky="w"
        )

    def _refresh_collect_area(self) -> None:
        """刷新采集区：两轮缩略图/计数、分析按钮文案与可用性。"""
        if not self.current_task:
            return
        for phase in (task.PHASE_BEFORE, task.PHASE_AFTER):
            self._refresh_capture_zone(phase)
        spec = analysis_button_spec(self.current_task, self.busy)
        self.analyze_btn.configure(
            text=spec["text"],
            state=self.tk.NORMAL if spec["enabled"] else self.tk.DISABLED,
        )
        self.collect_status_var.set(spec["hint"])

    def _refresh_capture_zone(self, phase: str) -> None:
        """重建某一采集区的缩略图卡片（每张图带「×」删除按钮）。"""
        if not self.current_task:
            return
        container = getattr(self, f"_{phase}_thumbs", None)
        if container is None:
            return
        for child in container.winfo_children():
            child.destroy()
        refs: list[Any] = []
        frames = phase_frames(self.current_task, phase)
        for index, path in enumerate(frames):
            # 删除按钮放在缩略图正下方，卡片之间只留 1px 间隙，节省横向空间。
            card = self.ttk.Frame(container, padding=1)
            card.grid(row=index // 2, column=index % 2, sticky="nw", padx=1, pady=1)
            thumb = self._thumbnail(path)
            label = (
                self.ttk.Label(card, image=thumb, cursor="hand2")
                if thumb is not None
                else self.ttk.Label(card, text=os.path.basename(path), cursor="hand2")
            )
            if thumb is not None:
                refs.append(thumb)
            label.grid(row=0, column=0)
            label.bind("<Button-1>", lambda _e, p=path: self._open_image_viewer(p))
            self.ttk.Button(
                card,
                text="×",
                width=2,
                command=lambda p=path, ph=phase: self._delete_screenshot(ph, p),
            ).grid(row=1, column=0)
        setattr(self, f"_{phase}_thumb_refs", refs)
        count_var = getattr(self, f"_{phase}_count_var", None)
        if count_var is not None:
            count_var.set(f"已提交 {len(frames)} 张")

    def _thumbnail(self, path: str) -> Any:
        """从图片生成 96x72 缩略图 PhotoImage；失败返回 None。"""
        if not self.has_pil:
            return None
        try:
            img = self._image.open(path).convert("RGB")
            img.thumbnail((96, 72), getattr(self._image, "LANCZOS", 3))
            return self._imagetk.PhotoImage(img)
        except Exception:
            return None

    def _open_image_viewer(self, path: str) -> None:
        """点击缩略图：在屏幕中央打开可缩放/拖拽的图片查看窗口。"""
        if not self.has_pil or not os.path.isfile(path):
            self.collect_status_var.set("无法打开该截图预览")
            return
        try:
            ImageViewer(self.root, path, title=os.path.basename(path))
        except Exception as exc:
            self.collect_status_var.set(f"打开截图预览失败：{exc}")

    def _start_hotkey_capture(self, phase: str) -> None:
        """启动快捷键截图子进程并自动最小化窗口；结束自动恢复并刷新。"""
        if not self.current_task:
            return
        if has_report(self.current_task):
            self.collect_status_var.set("已生成报告的任务不可再增删截图")
            return
        if phase in getattr(self, "capture_procs", {}):
            proc = self.capture_procs[phase]
            if proc is not None and proc.poll() is None:
                self.collect_status_var.set("该轮截图正在进行中，请按 Ctrl+Alt+Enter 结束后再重试")
                return
        kind = "capture_before" if phase == task.PHASE_BEFORE else "capture_after"
        try:
            proc = start_process(kind, self.current_task)
        except (OSError, ValueError) as exc:
            self.collect_status_var.set(f"启动截图失败：{exc}")
            return
        self.capture_procs[phase] = proc
        self._minimize_window()
        label = "采集前" if phase == task.PHASE_BEFORE else "采集后"
        self.collect_status_var.set(f"{label}截图已开始，窗口已最小化；Ctrl+Alt+S 截图，Ctrl+Alt+Enter 结束")
        threading.Thread(
            target=pump_process,
            args=(proc, f"{label}截图", self.output, capture_done_token(phase)),
            daemon=True,
        ).start()

    def _minimize_window(self) -> None:
        try:
            self.root.iconify()
        except Exception:
            pass

    def _restore_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass

    def _choose_files(self, phase: str) -> None:
        """选择本地图片导入为截图帧。"""
        if not self.current_task:
            return
        if has_report(self.current_task):
            self.collect_status_var.set("已生成报告的任务不可再增删截图")
            return
        from tkinter import filedialog

        paths = filedialog.askopenfilenames(
            title="选择截图文件（可多选）",
            filetypes=[("图片文件", "*.png *.jpg *.jpeg *.bmp *.webp"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        result = import_image_files(self.current_task, phase, list(paths))
        if result["ok"]:
            self.collect_status_var.set(f"已导入 {len(result['imported'])} 张截图")
        else:
            errors = result.get("errors", [])
            self.collect_status_var.set("导入失败：" + "；".join(str(e) for e in errors))
        self._refresh_capture_zone(phase)
        self._refresh_collect_area()

    def _delete_screenshot(self, phase: str, path: str) -> None:
        """删除单张已提交截图（仅限未生成报告的任务）。"""
        if not self.current_task:
            return
        if has_report(self.current_task):
            self.collect_status_var.set("已生成报告的任务不可增删截图；可用「重新分析」重跑当前截图")
            return
        if remove_phase_frame(self.current_task, phase, path):
            self.collect_status_var.set("已删除 1 张截图")
        else:
            self.collect_status_var.set("删除失败：文件不存在或路径非法")
        self._refresh_capture_zone(phase)
        self._refresh_collect_area()

    def _start_analysis(self) -> None:
        """两轮截图就绪后分析；已有报告则就地重新分析，覆盖旧结果与旧修正。"""
        if not self.current_task:
            return
        if not (phase_frames(self.current_task, task.PHASE_BEFORE) and phase_frames(self.current_task, task.PHASE_AFTER)):
            self.collect_status_var.set("采集前和采集后都需至少一张截图才能分析")
            return
        reanalyze = has_report(self.current_task)
        if reanalyze:
            # 旧修正与旧确认会让 report_data 继续展示上一轮结果；重新分析要看到
            # 本轮识别结果，必须先清掉两者（原始识别证据与截图不动）。
            if not clear_old_corrections(self.current_task):
                self.collect_status_var.set("清除旧修正失败，已取消重新分析")
                return
            clear_material_confirmations(self.current_task)
            self._refresh_board()  # 旧确认已失效，立即回到「待确认」显示
        run_state.clear_confirmation(self.current_task)
        self._run_kind("重新分析" if reanalyze else "分析截图", "analyze", self.current_task)

    def _build_detail_top(self) -> None:
        """整页共享的顶部栏：返回 / 任务名 / 摘要 / 图例。"""
        ttk = self.ttk
        top = ttk.Frame(self.page_detail, padding=(12, 8, 12, 2))
        top.grid(row=0, column=0, sticky="ew")

        back = ttk.Button(top, text="← 返回", command=self._show_home)
        back.grid(row=0, column=0, sticky="w")

    def _build_table(self) -> None:
        tk = self.tk
        ttk = self.ttk
        frame = ttk.Frame(self.board_area, padding=(12, 6, 12, 0))
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 材料列表正上方：矿/花本次净变化汇总（仅统计有可靠 delta 的行）。
        self.category_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.category_var, font=("", 11, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )

        # 行高大于图标尺寸，图标上下留白、完整可见。
        style = ttk.Style()
        style.configure("Board.Treeview", rowheight=ROW_HEIGHT)

        columns = ("before", "after", "delta", "status")
        self.tree = ttk.Treeview(
            frame, columns=columns, show="tree headings", height=18, style="Board.Treeview"
        )
        self.tree.heading("#0", text="材料")
        self.tree.heading("before", text="采集前")
        self.tree.heading("after", text="采集后")
        self.tree.heading("delta", text="变化")
        self.tree.heading("status", text="状态")
        # 左侧截图区固定占用，材料表在约 540px 内分配：前四列可伸展，状态列固定保证可见。
        self.tree.column("#0", width=110, stretch=True)
        self.tree.column("before", width=95, anchor="center", stretch=True)
        self.tree.column("after", width=95, anchor="center", stretch=True)
        self.tree.column("delta", width=85, anchor="center", stretch=True)
        self.tree.column("status", width=90, anchor="center", stretch=False)

        self.tree.tag_configure("increase", foreground=COLOR_INCREASE)
        self.tree.tag_configure("decrease", foreground=COLOR_DECREASE)
        self.tree.tag_configure("unmatched", foreground=COLOR_UNMATCHED)

        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        scroll.grid(row=1, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_selected)
        # 双击 before/after 单元格就地编辑数字；变化列只读，由程序结算。
        self.tree.bind("<Double-Button-1>", self._on_cell_double_click)

    def _build_bottom(self) -> None:
        tk = self.tk
        ttk = self.ttk
        bottom = ttk.Frame(self.board_area, padding=(12, 8, 12, 12))
        bottom.grid(row=1, column=0, sticky="ew")
        bottom.columnconfigure(4, weight=1)

        self.delete_btn = ttk.Button(bottom, text="删除误识别", command=self._delete_material, state="disabled")
        self.delete_btn.grid(row=0, column=0, padx=(0, 4))
        self.add_btn = ttk.Button(bottom, text="补录材料", command=self._add_material)
        self.add_btn.grid(row=0, column=1, padx=4)
        self.confirm_btn = ttk.Button(
            bottom, text="确认", command=self._confirm_selected, state="disabled"
        )
        self.confirm_btn.grid(row=0, column=2, padx=4)
        self.confirm_all_btn = ttk.Button(bottom, text="确认全部", command=self._confirm_all)
        self.confirm_all_btn.grid(row=0, column=3, padx=4)

        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(bottom, textvariable=self.status_var, foreground=COLOR_MUTED).grid(
            row=1, column=0, columnspan=5, sticky="w", pady=(8, 0)
        )

    # ---------- 主页任务列表 ----------
    def _refresh_task_list(self) -> None:
        """重建任务面板表格；iid 即 task_id，双击可改名/改备注。"""
        rows = build_task_rows()
        self._task_rows = {row["task_id"]: row for row in rows}
        for iid in self.task_tree.get_children():
            self.task_tree.delete(iid)
        for row in rows:
            net = "\u200b" + format_net_delta(row["net_delta"])
            tag = "increase" if (row["net_delta"] or 0) > 0 else (
                "decrease" if (row["net_delta"] or 0) < 0 else ""
            )
            self.task_tree.insert(
                "",
                "end",
                iid=row["task_id"],
                text=row["name"],
                values=(
                    row["status_label"],
                    net,
                    row["started_at"],
                    row["description"],
                ),
                tags=(tag,) if tag else (),
            )
        self._update_home_buttons()

    def _selected_task_id(self) -> str | None:
        selected = self.task_tree.selection()
        return selected[0] if selected else None

    def _selected_task_row(self) -> dict[str, Any] | None:
        task_id = self._selected_task_id()
        return getattr(self, "_task_rows", {}).get(task_id) if task_id else None

    def _on_task_row_selected(self, _event: Any) -> None:
        self._update_home_buttons()

    def _update_home_buttons(self) -> None:
        row = self._selected_task_row()
        busy = self.busy
        self.view_btn.configure(state=self.tk.NORMAL if row and not busy else self.tk.DISABLED)
        self.delete_btn_home.configure(state=self.tk.NORMAL if row and not busy else self.tk.DISABLED)
        self.delete_all_btn.configure(state=self.tk.NORMAL if not busy else self.tk.DISABLED)

    def _view_selected(self) -> None:
        row = self._selected_task_row()
        if row:
            self._show_detail(row["task_id"])

    # ---------- 主页单元格双击：改名/改备注 ----------
    def _on_home_cell_double(self, event: Any) -> None:
        if self.task_tree.identify_region(event.x, event.y) != "cell":
            return
        column = self.task_tree.identify_column(event.x)
        field = {"#0": "name", "#4": "description"}.get(column)
        if field is None:
            return
        iid = self.task_tree.identify_row(event.y)
        row = getattr(self, "_task_rows", {}).get(iid)
        if row is None:
            return
        current = row[field]
        self._open_home_editor(iid, column, field, current)

    def _open_home_editor(self, iid: str, column: str, field: str, current: str) -> None:
        """在任务列表单元格上叠 Entry，回车/失焦提交，Esc 取消。"""
        ttk = self.ttk
        bbox = self.task_tree.bbox(iid, column)
        if not bbox:
            return
        x, y, width, height = bbox
        editor = ttk.Entry(self.task_tree, justify="left")
        editor.place(x=x, y=y, width=width, height=height)
        editor.insert(0, current)
        editor.focus_set()
        editor.select_range(0, "end")
        done = {"flag": False}

        def finish(cancel: bool) -> None:
            if done["flag"]:
                return
            done["flag"] = True
            value = editor.get().strip()
            editor.destroy()
            if cancel:
                return
            if field == "name":
                task_labels.set_label(iid, value)
            else:
                task_meta.set_note(iid, value)
            self._refresh_task_list()
            self.home_status_var.set(f"已更新任务 {iid} 的{'名称' if field == 'name' else '描述'}")

        editor.bind("<Return>", lambda _event: finish(cancel=False))
        editor.bind("<Escape>", lambda _event: finish(cancel=True))
        editor.bind("<FocusOut>", lambda _event: finish(cancel=False))

    # ---------- 数据加载（详情页） ----------
    def _select_task(self, task_id: str) -> None:
        self.current_task = task_id
        self._refresh_board()

    def _refresh_board(self) -> None:
        if not self.current_task:
            self._show_empty("当前没有任务分析结果。")
            return
        board = load_board(self.current_task)
        if board is None:
            self._show_empty(f"任务 {self.current_task} 暂无分析结果，请先运行分析。")
            return
        self.board = board
        self._render_board()

    def _show_empty(self, message: str) -> None:
        self.board = None
        self.category_var.set("")
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.tree.insert("", "end", text=message)
        self.delete_btn.configure(state="disabled")

    def _render_board(self) -> None:
        assert self.board is not None
        rows = self.board["rows"]
        self.category_var.set(format_category_summary(category_net_totals(rows)))
        for iid in self.tree.get_children():
            self.tree.delete(iid)

        for row in rows:
            material_id = row["material_id"]
            image = self._icon_image(row.get("icon", ""))
            # 颜色只表示增减方向（绿增 / 红减 / 橙缺口），状态文本独立表达是否需要确认。
            if row["kind"] == "unmatched":
                tag = "unmatched"
            else:
                tag = "increase" if int(row.get("delta") or 0) > 0 else "decrease"
            status = material_status_label(row)
            self.tree.insert(
                "",
                "end",
                iid=material_id,
                text=row["display"],
                image=image or "",
                values=(
                    self._qty_text(row.get("before")),
                    self._qty_text(row.get("after")),
                    # Tcl 会把 '+14' 规整成整数 14 吞掉加号；零宽空格前缀不可见，
                    # 但能阻止数值转换，让 '+N'/'-N' 原样显示。
                    "\u200b" + format_delta(row),
                    status,
                ),
                tags=(tag,),
            )

        self.delete_btn.configure(state="disabled")
        self.status_var.set(
            "数据来自" + ("用户修正后的最终结果" if self.board["source"] == "report_data" else "原始识别结果")
        )

    @staticmethod
    def _qty_text(value: Any) -> str:
        # 展示用千分位点号；双击编辑取的是 row 里的纯整数，不受影响。
        return "—" if value is None else format_count(_int(value))

    def _icon_image(self, path: str) -> Any:
        if not path:
            return None
        if not self.has_pil:
            return None
        if path not in self.icons:
            try:
                image = self._image.open(path).convert("RGBA")
                # 等比缩放到正方形内，保持完整图形不被裁切（图标多为 128x128）。
                image.thumbnail((ICON_SIZE, ICON_SIZE), self._image.LANCZOS)
                self.icons[path] = self._imagetk.PhotoImage(image)
            except Exception:
                return None
        return self.icons[path]

    # ---------- 选择 ----------
    def _selected_row(self) -> dict[str, Any] | None:
        selected = self.tree.selection()
        if not selected or self.board is None:
            return None
        material_id = selected[0]
        for row in self.board["rows"]:
            if row["material_id"] == material_id:
                return row
        return None

    def _on_row_selected(self, _event: Any) -> None:
        row = self._selected_row()
        state = self.tk.NORMAL if row else self.tk.DISABLED
        self.delete_btn.configure(state=state)
        self.confirm_btn.configure(state=state)

    # ---------- 编辑 ----------
    def _desired(self) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]] | None:
        if self.board is None:
            return None
        before = {key: dict(value) for key, value in self.board["desired_before"].items()}
        after = {key: dict(value) for key, value in self.board["desired_after"].items()}
        return before, after

    # Treeview 的数据列：#0=材料（图标+名称），#1/#2=可编辑数量，
    # #3=变化（只读），#4=状态（双击即确认该材料）。
    _EDITABLE_COLUMNS = {"#1": "before", "#2": "after"}
    _STATUS_COLUMN = "#4"

    def _on_cell_double_click(self, event: Any) -> None:
        """双击数量列就地编辑；双击状态列直接确认；其它列与空白区忽略。"""
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        column = self.tree.identify_column(event.x)
        iid = self.tree.identify_row(event.y)
        rows = self.board["rows"] if self.board else []
        row = next((item for item in rows if item["material_id"] == iid), None)
        if row is None:
            return
        if column == self._STATUS_COLUMN:
            self._confirm_materials([row["material_id"]])
            return
        field = self._EDITABLE_COLUMNS.get(column)
        if field is None:
            return
        self._open_cell_editor(iid, column, field, row)

    def _open_cell_editor(self, iid: str, column: str, field: str, row: dict[str, Any]) -> None:
        """在单元格上叠加临时 Entry：回车/失焦提交，Esc 取消。"""
        ttk = self.ttk
        bbox = self.tree.bbox(iid, column)
        if not bbox:
            return
        x, y, width, height = bbox
        editor = ttk.Entry(self.tree, justify="center")
        editor.place(x=x, y=y, width=width, height=height)
        current = row.get(field)
        editor.insert(0, "" if current is None else str(current))
        editor.focus_set()
        editor.select_range(0, "end")
        done = {"flag": False}

        def finish(cancel: bool) -> None:
            if done["flag"]:
                return
            done["flag"] = True
            raw = editor.get().strip()
            editor.destroy()
            if not cancel and raw and self._commit_cell_value(row, field, raw):
                return
            if not cancel and raw:
                self.status_var.set("数量必须是非负整数，已取消本次修改")
            if self.board is not None:
                self._render_board()

        editor.bind("<Return>", lambda _event: finish(cancel=False))
        editor.bind("<Escape>", lambda _event: finish(cancel=True))
        editor.bind("<FocusOut>", lambda _event: finish(cancel=False))

    def _commit_cell_value(self, row: dict[str, Any], field: str, raw: str) -> bool:
        """校验并提交：只允许非负整数，变化量重算后立即落盘并确认。"""
        value = _int(raw, -1)
        if value < 0:
            return False
        desired = self._desired()
        if desired is None or self.board is None:
            return False
        before, after = desired
        material_id = row["material_id"]
        updated = apply_inline_quantity(row, field, value)
        # 同步可编辑快照，保存时按 raw→desired 求差。
        target = before if field == "before" else after
        target.setdefault(material_id, {"quantity": value, "stack_count": 1})["quantity"] = value
        for index, item in enumerate(self.board["rows"]):
            if item["material_id"] == material_id:
                self.board["rows"][index] = updated
                break
        phase = "采集前" if field == "before" else "采集后"
        self._save_now(
            before, after, f"{row['display']} 的{phase}改为 {value}，变化已自动结算"
        )
        return True

    def _delete_material(self) -> None:
        row = self._selected_row()
        desired = self._desired()
        if row is None or desired is None:
            return
        from tkinter import messagebox

        material_id = row["material_id"]
        if not messagebox.askyesno("删除误识别", f"确认从 BEFORE 和 AFTER 中删除「{row['display']}」？"):
            return
        before, after = desired
        before.pop(material_id, None)
        after.pop(material_id, None)
        self._save_now(before, after, f"已删除 {material_id}")

    def _add_material(self) -> None:
        desired = self._desired()
        if desired is None:
            return
        before, after = desired
        material_ids = sorted(self._known_material_ids(), key=inventory_order.sort_key)
        if not material_ids:
            self.status_var.set("没有可补录的材料（模板目录为空）")
            return
        tk = self.tk
        ttk = self.ttk
        dialog = tk.Toplevel(self.root)
        dialog.title("补录漏识别材料")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        ttk.Label(dialog, text="材料", padding=(12, 12, 4, 0)).grid(row=0, column=0, sticky="w")
        material_var = tk.StringVar(value=material_ids[0])
        combo = ttk.Combobox(dialog, textvariable=material_var, values=material_ids, state="readonly", width=24)
        combo.grid(row=0, column=1, padx=(4, 12), pady=(12, 0))

        phase_var = tk.StringVar(value="after")
        ttk.Label(dialog, text="阶段", padding=(12, 8, 4, 0)).grid(row=1, column=0, sticky="w")
        ttk.Radiobutton(dialog, text="BEFORE", variable=phase_var, value="before").grid(row=1, column=1, sticky="w")
        ttk.Radiobutton(dialog, text="AFTER", variable=phase_var, value="after").grid(row=1, column=1, sticky="e", padx=(0, 12))

        ttk.Label(dialog, text="数量", padding=(12, 8, 4, 0)).grid(row=2, column=0, sticky="w")
        qty_var = tk.StringVar(value="0")
        ttk.Entry(dialog, textvariable=qty_var, width=12).grid(row=2, column=1, sticky="w", padx=(4, 12))
        error_var = tk.StringVar(value="")
        ttk.Label(dialog, textvariable=error_var, foreground=COLOR_DECREASE).grid(row=3, column=0, columnspan=2, sticky="w", padx=12)

        def confirm() -> None:
            qty = _int(qty_var.get(), -1)
            if qty < 0:
                error_var.set("数量必须是非负整数")
                return
            material_id = material_var.get().strip()
            target = before if phase_var.get() == "before" else after
            target[material_id] = {"quantity": qty, "stack_count": 1}
            saved = self._save_now(
                before, after, f"已补录 {material_id}（{phase_var.get().upper()}={qty}）"
            )
            if saved:
                dialog.destroy()

        btn_frame = ttk.Frame(dialog, padding=12)
        btn_frame.grid(row=4, column=0, columnspan=2, sticky="e")
        ttk.Button(btn_frame, text="取消", command=dialog.destroy).pack(side="right")
        ttk.Button(btn_frame, text="确定", command=confirm).pack(side="right", padx=6)

    def _known_material_ids(self) -> set[str]:
        ids: set[str] = set()
        names = display_names.load()
        ids.update(names.keys())
        for directory in (MATERIAL_ICON_DIR, TEMPLATE_ICON_DIR):
            icon_dir = os.path.join(PROJECT_ROOT, directory)
            if os.path.isdir(icon_dir):
                for name in os.listdir(icon_dir):
                    if name.lower().endswith(ICON_EXTS):
                        ids.add(os.path.splitext(name)[0])
        if self.board:
            ids.update(self.board["desired_before"])
            ids.update(self.board["desired_after"])
        return {item for item in ids if item and not excluded_materials.is_excluded(item)}

    def _save_now(
        self,
        before: dict[str, dict[str, int]],
        after: dict[str, dict[str, int]],
        action: str,
    ) -> bool:
        """每次编辑后立即保存修正；确认状态独立，不因改数量而改变。"""
        if not self.current_task or self.board is None:
            return False
        result = save_board_edits(self.current_task, before, after)
        if not result.get("ok"):
            errors = result.get("errors", [])
            self.status_var.set("保存失败：" + "；".join(str(item) for item in errors))
            self._refresh_board()  # 回滚到磁盘现有结果，避免界面与落盘数据不一致
            return False
        self._refresh_board()
        self._refresh_task_list()
        self.status_var.set(f"{action}；已自动保存，确认状态未变")
        return True

    # ---------- 显式核对确认 ----------
    def _confirm_materials(self, material_ids: list[str]) -> None:
        """把指定材料标记为已确认：保留已有确认，只增不减；落盘后刷新。"""
        if not self.current_task or self.board is None or not material_ids:
            return
        analysis_dir = paths_for_task(self.current_task)["analysis_dir"]
        existing = material_confirmations.load_confirmations(analysis_dir)
        wanted = {str(item) for item in material_ids}
        wanted.discard("")
        # 只允许确认当前看板里存在的材料，避免残留 id 混进记录。
        current_ids = {row["material_id"] for row in self.board["rows"]}
        merged = existing | (wanted & current_ids)
        if not save_material_confirmations(self.current_task, merged, analysis_dir):
            self.status_var.set("确认失败：无法写入确认记录")
            return
        self._refresh_board()
        self._refresh_task_list()
        total = len(self.board["rows"]) if self.board else 0
        self.status_var.set(f"已确认 {len(wanted & current_ids)} 项；共 {len(merged)}/{total} 项已确认")

    def _confirm_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self.status_var.set("请先选中一行材料")
            return
        self._confirm_materials([row["material_id"]])

    def _confirm_all(self) -> None:
        if self.board is None or not self.board["rows"]:
            self.status_var.set("当前没有可确认的材料")
            return
        self._confirm_materials([row["material_id"] for row in self.board["rows"]])

    # ---------- 后台任务（新建采集 / 重新分析，子进程执行） ----------
    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = self.tk.DISABLED if busy else self.tk.NORMAL
        last = self.task_menu.index("end")
        if last is None:
            return
        for index in range(0, int(last) + 1):
            try:
                self.task_menu.entryconfigure(index, state=state)
            except Exception:
                pass
        self._update_home_buttons()

    def _append_status(self, text: str) -> None:
        message = text.strip()[-160:]
        self.status_var.set(message)
        self.home_status_var.set(message)

    def _poll(self) -> None:
        while True:
            try:
                item = self.output.get_nowait()
            except queue.Empty:
                break
            capture_phase = is_capture_done(item)
            if capture_phase is not None:
                # 一轮快捷键截图结束：恢复窗口、刷新该轮缩略图与主页列表。
                self.capture_procs.pop(capture_phase, None)
                self._restore_window()
                if self.current_task:
                    self._refresh_capture_zone(capture_phase)
                    self._refresh_collect_area()
                self._refresh_task_list()
                label = "采集前" if capture_phase == task.PHASE_BEFORE else "采集后"
                self._append_status(f"{label}截图采集已结束")
                continue
            if item is DONE:
                self.proc = None
                self.proc_task = None
                self._set_busy(False)
                self._refresh_task_list()
                if self.current_task:
                    # 分析完成：左侧截图区留在原位（已出报告后自动锁定），
                    # 右侧就地渲染材料差异列表，不再切换页面。
                    self._refresh_collect_area()
                    self._refresh_board()
                continue
            self._append_status(str(item))
        self.root.after(100, self._poll)

    def _new_task(self) -> None:
        """本地新建任务并直接进入其采集区（不启动阻塞子进程）。"""
        task_id = create_new_task()
        self.current_task = task_id
        self._refresh_task_list()
        self._show_detail(task_id)
        self._append_status(f"已创建任务 {task_id}，请提交采集前/采集后截图")

    def _run_kind(self, label: str, kind: str, task_id: str | None = None) -> None:
        """启动一个长任务子进程；同一时刻只允许一个。"""
        if self.proc is not None and self.proc.poll() is None:
            self._append_status("已有任务在运行，请等待其完成")
            return
        try:
            proc = start_process(kind, task_id)
        except (OSError, ValueError) as exc:
            self._append_status(f"启动失败：{exc}")
            return
        self.proc = proc
        self.proc_task = task_id
        self._set_busy(True)
        self._append_status(f"正在执行：{label}（PID {proc.pid}）")
        threading.Thread(
            target=pump_process, args=(proc, label, self.output), daemon=True
        ).start()

    def _delete_selected(self) -> None:
        """彻底删除选中任务目录（含原始截图），需二次确认。"""
        from tkinter import messagebox

        row = self._selected_task_row()
        if not row:
            return
        task_id = row["task_id"]
        if not messagebox.askyesno(
            "删除任务",
            f"确认彻底删除任务「{row['name']}」（{task_id}）？\n目录下的截图与分析结果会永久删除，不可恢复。",
        ):
            return
        self._remove_task_dir(task_id)
        self._refresh_task_list()
        self._append_status(f"已删除任务 {task_id}")

    def _delete_all(self) -> None:
        """彻底删除全部任务目录，需二次确认。"""
        from tkinter import messagebox

        ids = list(getattr(self, "_task_rows", {}))
        if not ids:
            return
        if not messagebox.askyesno(
            "删除全部",
            f"确认彻底删除全部 {len(ids)} 个任务？\n所有截图与分析结果都会永久删除，不可恢复。",
        ):
            return
        removed = 0
        for task_id in ids:
            if self._remove_task_dir(task_id):
                removed += 1
        if self.current_task in ids:
            self.current_task = None
            self.board = None
        self._refresh_task_list()
        self._append_status(f"已删除 {removed} 个任务")

    @staticmethod
    def _remove_task_dir(task_id: str) -> bool:
        """删除单个任务目录；非法 task_id 一律拒绝，避免路径穿越。"""
        if not task.is_valid_task_id(task_id):
            return False
        directory = task.task_directory(task_id)
        if not os.path.isdir(directory):
            return False
        try:
            shutil.rmtree(directory)
            return True
        except OSError as exc:
            print(f"[desktop] 删除任务失败：{directory}（{exc}）")
            return False

    def _analyze(self) -> None:
        """菜单入口：与详情页分析按钮共用同一套重新分析逻辑。"""
        self._start_analysis()

    def _open_report(self) -> None:
        if not self.current_task:
            return
        path = paths_for_task(self.current_task)["report"]
        if not open_in_browser(path):
            self.status_var.set(f"报告文件不存在：{path}")

    def _open_path(self, key: str) -> None:
        if not self.current_task:
            return
        path = paths_for_task(self.current_task)[key]
        if not open_in_browser(path):
            self.status_var.set(f"文件不存在：{path}")

    def run(self) -> None:
        self.root.mainloop()


def check_environment() -> int:
    """--check：只打印环境与任务状态，不创建窗口。"""
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("[desktop] 当前 Python 缺少 tkinter，无法启动桌面窗口")
        return 1
    print("[desktop] tkinter 可用")
    print(status_text())
    task_id = task.read_current_task_id()
    if task_id:
        for key, value in paths_for_task(task_id).items():
            print(f"[desktop] {key}: {value}")
        board = load_board(task_id)
        if board:
            print(f"[desktop] 看板行：{len(board['rows'])}（变化 {board['changed_count']}，无法比较 {board['unmatched_count']}）")
    print(f"[desktop] 历史任务：{len(list_board_tasks())}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.chdir(PROJECT_ROOT)
    if args.check:
        return check_environment()
    try:
        app = DesktopApp()
    except Exception as exc:
        print(f"[desktop] 启动失败：{exc}")
        return 1
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
