"""采集物计算器桌面入口：任务面板（主页）+ 材料差异看板（详情页）。

主页以任务列表为中心：任务名 / 状态 / 变化 / 开始时间 / 描述，
可查看、新建、删除任务。状态只有「完成」和「进行中」两态：
完成 = BEFORE 与 AFTER 两轮都就绪（已提交截图，或用户显式声明该轮背包为空）+ 已分析 + 材料全部「已确认」；其余皆为进行中。
详情页看展示材料增减：图标 + 显示名 + BEFORE/AFTER + 变化量，
增加用绿色 +N、减少用红色 -N，无法可靠比较的单边材料用橙色标记，
绝不把缺口当成 0。状态列只有「已确认」「待确认」两种，完全由用户显式核对决定，
与识别置信度、数量修改无关：双击数量可改、可删误识别、可补录漏识别，这些只写
corrections.json（原始识别 JSON 与截图一律不动），不会自动确认；选中材料点「确认」、
点「确认全部」、或双击状态列，才会写入 material_confirmations.json。
底部按钮在分析前为「开始分析」，出报告后变「重新分析」，重跑会清空旧修正与旧确认。

业务能力仍由 run.py / main.py / analyze.py 提供，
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
from typing import Any, Callable, Iterable

import history
import report_data
from inventory import (
    corrections,
    display_names,
    empty_backpack,
    excluded_materials,
    inventory_order,
    manifest,
    material_confirmations,
    manual_rows,
    run_state,
    task,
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
# 缺失时回退到 templates 里的模板图（用户放入同名 png 即自动覆盖）。
# material_icons 与 templates 均已统一为 png。
MATERIAL_ICON_DIR = os.path.join("resources", "material_icons")
TEMPLATE_ICON_DIR = os.path.join("resources", "templates")
ICON_EXTS = (".png", ".jpg", ".jpeg", ".bmp")
# 图标按正方形等比缩放完整显示，行高略大于图标避免上下被裁切。
ICON_SIZE = 24
ROW_HEIGHT = 32
# 详情页左侧截图区固定宽度；右侧材料列表吸收其余空间。
CAPTURE_COLUMN_WIDTH = 230
# 缩略图行最小高度：约等于一行缩略图（96x72 图 + 删除按钮）的高度。
# 让「背包为空」按钮在 0 张截图时也有位置，且有无截图时布局高度稳定；
# 截图多于一行时该行自然增高，不会裁切缩略图。
CAPTURE_THUMBS_MIN_HEIGHT = 104

# 软件窗口图标：取自材料图标里的向阳花，裁掉透明边距后逐帧生成多尺寸 ICO，
# 覆盖 tkinter 默认羽毛图标；Windows 任务栏取 32px 帧时也能保持清晰。
APP_ICON_SOURCE = os.path.join(
    PROJECT_ROOT, "resources", "material_icons", "向阳花.png"
)
APP_ICON_FILE = os.path.join(PROJECT_ROOT, "resources", "app_icon.ico")

# 采集物分两类：这四种 material_id 归为「矿」，其余归为「花」。
# 用稳定的 material_id（而非显示名）判定，改显示名不影响分类。
ORE_MATERIAL_IDS = frozenset({"黑晶琉璃", "黄石榴石", "蓝晶碧玺", "紫莲刚玉"})

# 增加绿、减少红、无法比较橙。用户明确指定增绿减红（与股市惯例相反）。
COLOR_INCREASE = "#1b8f3a"
COLOR_DECREASE = "#c62828"
COLOR_UNMATCHED = "#9a6700"
COLOR_MUTED = "#666666"

# ---- 主页任务列表布局 ----
# 任务列表统一黑字，不再按变化增减上色；主页按钮保持默认大小。
TASK_TEXT_COLOR = "#000000"
# 固定列宽（stretch=False）：总和略大于最小窗口可用宽度，保证默认窗口仍有横向滑动量。
TASK_COLUMN_WIDTHS = {"name": 210, "status": 90, "net": 140, "start": 130}
DESC_MIN_WIDTH = 300  # 描述为空时的列宽，撑出基础滑动量
DESC_MAX_WIDTH = 700  # 描述列上限，避免长描述把表格撑得无限宽
DESC_FREE_CHARS = 32  # 基础宽度内可容纳的视觉字符数（半角算 1、全角算 2）
DESC_PX_PER_CHAR = 9
DESC_MAX_CHARS = 80  # 描述输入上限，防止无限长文本
HOME_BUTTON_PAD_Y = 8  # 主页按钮栏上下留白


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="采集物计算器桌面看板")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只检查环境与当前任务状态，不打开窗口",
    )
    return parser.parse_args(argv)


def paths_for_task(task_id: str) -> dict[str, str]:
    """返回某任务的分析目录（html 报告/历史页已移除，不再返回其路径）。"""
    analysis_dir = os.path.join(task.task_directory(task_id), "analysis")
    return {"analysis_dir": analysis_dir}


def material_icon_path(material_id: str, project_root: str | None = None) -> str:
    """解析材料图标：resources/material_icons 优先，其次 resources/templates。

    material_id 只取 basename，避免任何路径片段穿越到图标目录之外。
    两处目录都按 ICON_EXTS 顺序探测，均为 png；
    放入同名 png 即覆盖模板图作为结算面板图标。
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
    before_ready: bool,
    after_ready: bool,
    has_report: bool,
    materials_all_confirmed: bool = False,
) -> str:
    """面板只有两态：完成 / 进行中。

    「完成」要求：BEFORE 与 AFTER 两轮都就绪（有截图，或用户显式声明该轮
    背包为空）、已生成分析报告，且材料全部「已确认」。历史 confirmed_at
    不再参与判定；state 参数仅为保持调用签名保留。缺任何一项（含采集/
    分析中途、失败、有待确认材料）都是「进行中」。

    注意参数名是「就绪」而非「有截图」：空背包声明也是合法的就绪方式，
    由调用方 build_task_rows 合成后传入，这里只做两轮都就绪的纯判定。
    """
    if before_ready and after_ready and has_report and materials_all_confirmed:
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
    notes: dict[str, str] | None = None,
    state_loader: Callable[[str], dict[str, Any] | None] | None = None,
    has_frames: Callable[[str, str], bool] | None = None,
    board_loader: Callable[[str], dict[str, Any] | None] | None = None,
    empty_checker: Callable[[str, str], bool] | None = None,
) -> list[dict[str, Any]]:
    """聚合任务面板行：扫描全部任务，合并状态/汇总/备注。

    任务名直接用原始 task_id（已有开始时间列与按新到旧排序，无需映射）。
    依赖全部可注入，便于纯逻辑测试（不触碰真实目录与截图）。
    """
    root = tasks_dir or task.TASKS_DIR
    summary_map = {
        str(item.get("task_id")): item
        for item in (summaries if summaries is not None else history.collect_tasks(root))
    }
    notes = notes if notes is not None else task_meta.load()
    load_state = state_loader or run_state.load
    check_frames = has_frames or _default_has_frames
    check_empty = empty_checker or empty_backpack.is_declared
    load_board_for = board_loader or load_board

    rows: list[dict[str, Any]] = []
    for task_id in scan_task_ids(root):
        summary = summary_map.get(task_id, {})
        state = load_state(task_id)
        analysis_dir = os.path.join(task.task_directory(task_id), "analysis")
        has_report = os.path.isfile(os.path.join(analysis_dir, "comparison.json"))
        # 就绪 = 有截图 或 用户声明该轮背包为空；两轮都就绪才算采集完成。
        before_ready = check_frames(task_id, task.PHASE_BEFORE) or check_empty(
            task_id, task.PHASE_BEFORE
        )
        after_ready = check_frames(task_id, task.PHASE_AFTER) or check_empty(
            task_id, task.PHASE_AFTER
        )
        # 材料全部「已确认」即可判完成；有报告但没有看板数据时视为未确认。
        board = load_board_for(task_id) if has_report else None
        status = infer_task_status(
            state, before_ready, after_ready, has_report, board_all_confirmed(board)
        )
        delta = summary.get("net_delta")
        rows.append(
            {
                "task_id": task_id,
                "name": task_id,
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


def candidate_material_ids(known: Iterable[str], existing: Iterable[str]) -> list[str]:
    """补录候选：已知材料里排除当前材料列表已显示的材料。

    快照里已有但未显示的材料仍可作为候选；加入时只补一行展示，不覆盖数量。
    """
    existing_ids = {str(item) for item in existing if str(item)}
    candidates = {str(item) for item in known if str(item)} - existing_ids
    return sorted(candidates, key=inventory_order.sort_key)


def format_net_delta(value: Any) -> str:
    """任务面板变化量：增加 +N、减少 -N、未知显示破折号；数量用英文逗号分组。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return "—"
    if value > 0:
        return "+" + format_count(value)
    if value < 0:
        return "-" + format_count(abs(value))
    return "0"


def home_change_text(row: dict[str, Any]) -> str:
    """任务列表变化列：只有完成态才展示结算数值，进行中一律显示破折号。"""
    if row.get("status") != STATUS_DONE:
        return "\u200b—"
    return "\u200b" + format_net_delta(row.get("net_delta"))


def description_column_width(descriptions: list[str]) -> int:
    """按最长描述估算列宽：空描述给基础宽度，长描述增长但有上限。

    中文按双宽字符估算。保证最小窗口下即使全空也有基础滑动量，
    描述变长可滑量增大，但受 DESC_MAX_WIDTH 约束。
    """
    widest = 0
    for text in descriptions:
        units = sum(2 if ord(ch) > 0x7f else 1 for ch in text)
        widest = max(widest, units)
    extra = max(0, widest - DESC_FREE_CHARS) * DESC_PX_PER_CHAR
    return min(DESC_MAX_WIDTH, DESC_MIN_WIDTH + extra)


def needs_horizontal_scrollbar(table_width: int, viewport_width: int) -> bool:
    """表格总宽超过可视宽度才显示横向滚动条；窗口够大则隐藏。"""
    return table_width > viewport_width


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
    """任务是否已完成分析：以 comparison.json（核心分析产物）是否存在判定。

    html 报告已移除，不再以 report.html 作为判据；comparison.json 才是分析
    真正的核心产物，决定右侧材料区是否渲染、截图区是否锁定。
    """
    analysis_dir = paths_for_task(task_id)["analysis_dir"]
    return os.path.isfile(os.path.join(analysis_dir, "comparison.json"))


def detail_mode(task_id: str) -> str:
    """按报告判定材料区状态（左侧截图区始终显示，与此无关）。"""
    return "board" if has_report(task_id) else "collect"


def capture_button_label(running: bool) -> str:
    """截图按钮文案：运行中给「结束截图」作为快捷键之外的结束入口。"""
    return "结束截图" if running else "开始截图"


def empty_backpack_button_state(has_frames: bool, declared: bool) -> tuple[str, bool]:
    """「背包为空」按钮文案与是否禁用。

    - 有截图：缩略图会占据该区域，按钮不渲染（返回值仅用于逻辑完整性）。
    - 无截图且已声明：显示「背包已空」，禁用，不可再次点击。
    - 无截图未声明：显示「背包为空」，可点击声明。
    """
    if declared:
        return "背包已空", True
    return "背包为空", False


def finish_capture_hotkey() -> None:
    """合成 Ctrl+Alt+Enter（保留给快捷键场景）。

    注意：Windows 下 pynput 合成按键不会被子进程的 GlobalHotKeys 捕获，
    所以 UI 的「结束截图」按钮不走这里，而是 stop_capture_process 直接终止进程。
    """
    from pynput import keyboard

    controller = keyboard.Controller()
    controller.press(keyboard.Key.ctrl)
    controller.press(keyboard.Key.alt)
    controller.press(keyboard.Key.enter)
    controller.release(keyboard.Key.enter)
    controller.release(keyboard.Key.alt)
    controller.release(keyboard.Key.ctrl)


def stop_capture_process(proc: Any, task_id: str, phase: str) -> bool:
    """结束一个截图子进程并补写该轮 manifest。

    UI 的「结束截图」按钮与阶段互斥都走这条路径：pynput 合成热键在 Windows 下
    无法被子进程的 GlobalHotKeys 捕获，因此直接终止进程。每帧截图已逐张落盘，
    进程退出后按目录实际帧重新生成 manifest（analyze 同样按目录扫描帧）。
    """
    if proc is None or proc.poll() is not None:
        return False
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            proc.wait(timeout=2)
    # 子进程被主动终止时不会自己写清单，这里按实际落盘的帧补写。
    with contextlib.suppress(Exception):
        manifest.write_manifest(task_id, phase, task.round_directory(task_id, phase))
    return True


def other_capture_phase(phase: str) -> str:
    """返回另一采集阶段（用于开始截图前结束正在运行的另一阶段）。"""
    return task.PHASE_AFTER if phase == task.PHASE_BEFORE else task.PHASE_BEFORE


def analysis_button_spec(task_id: str, busy: bool = False) -> dict[str, Any]:
    """详情页分析按钮文案/可用性。

    未出报告为「开始分析」，已出报告为「重新分析」；后台分析运行时显示
    「分析中」并禁用，完成后由 _poll 恢复为「重新分析」。
    """
    if busy:
        return {"text": "分析中", "enabled": False}
    # 就绪 = 有截图 或 用户显式声明该轮背包为空。两轮都就绪才允许分析；
    # 单有截图而未声明另一侧时不再自动推断空背包（避免误删/忘截被当 0）。
    before_ready = bool(phase_frames(task_id, task.PHASE_BEFORE)) or empty_backpack.is_declared(
        task_id, task.PHASE_BEFORE
    )
    after_ready = bool(phase_frames(task_id, task.PHASE_AFTER)) or empty_backpack.is_declared(
        task_id, task.PHASE_AFTER
    )
    reanalyze = has_report(task_id)
    return {
        "text": "重新分析" if reanalyze else "开始分析",
        "enabled": before_ready and after_ready,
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
        # 空背包轮次：comparison 已把缺失侧按 0 算进 delta，net 项的 before/
        # after 就是比较时的权威值（0）；但快照里该侧没有材料，展示会变「—」。
        # 用户确认后，用该权威值补齐缺失侧，让「采集前/采集后」列如实显示 0；
        # 未确认时保留「—」表示待核实。只补缺失侧，不覆盖任何已识别的数值。
        if material_id in confirmed_ids:
            if before_qty is None and item.get("before") is not None:
                before_qty = _int(item.get("before"))
            if after_qty is None and item.get("after") is not None:
                after_qty = _int(item.get("after"))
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

    # 用户补录的材料：快照里已有但因前后数量相同未进入 comparison，
    # 仅按已有数量补一行到列表，不把缺失侧当 0、也不生成修正。
    manual_ids = manual_rows.load_manual_rows(directory)
    listed_ids = {row["material_id"] for row in rows}
    for material_id in sorted(manual_ids - listed_ids):
        if not material_id or excluded_materials.is_excluded(material_id):
            continue
        before_qty = before_mats.get(material_id, {}).get("quantity")
        after_qty = after_mats.get(material_id, {}).get("quantity")
        if before_qty is None and after_qty is None:
            continue
        paired = before_qty is not None and after_qty is not None
        rows.append(
            {
                "material_id": material_id,
                "display": display_names.display_name(material_id, names),
                "before": before_qty,
                "after": after_qty,
                "delta": (after_qty - before_qty) if paired else None,
                "kind": "changed" if paired else "unmatched",
                "status": "ok" if paired else "needs_review",
                "reason": "用户补录",
                "source": "user",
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
    """把整数按三位用英文逗号分组，便于读取位数：1000000 -> 1,000,000。

    仅用于展示；编辑与计算始终用纯整数，分隔符只是渲染结果。
    """
    sign = "-" if value < 0 else ""
    digits = str(abs(value))
    parts = []
    while digits:
        parts.append(digits[-3:])
        digits = digits[:-3]
    return sign + ",".join(reversed(parts))


def format_delta(row: dict[str, Any]) -> str:
    """变化量文本：增加 +N，减少 -N，无法比较显示破折号；数量按千分位逗号分组。"""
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


def _signed_count(value: int) -> str:
    """带符号的千分位数量文本：正 "+ N"、负 "-N"、零 "0"。"""
    if value > 0:
        return "+ " + format_count(value)
    if value < 0:
        return "-" + format_count(abs(value))
    return "0"


def _category_color(value: int) -> str:
    """总览数字配色：增加绿、减少红、零中性灰（与增减方向一致）。"""
    if value > 0:
        return COLOR_INCREASE
    if value < 0:
        return COLOR_DECREASE
    return COLOR_MUTED


def format_category_summary(totals: dict[str, int]) -> str:
    """生成「[花] X - [矿] Y」文本，数量用 format_count 千分位格式，含正负号。

    花在前、矿在后，与材料列表的排列顺序一致。
    """
    return (
        f"[花] {_signed_count(_int(totals.get('flower', 0)))} - "
        f"[矿] {_signed_count(_int(totals.get('ore', 0)))}"
    )


def category_summary_parts(totals: dict[str, int]) -> list[tuple[str, str]]:
    """把总览拆成 (文本, 颜色) 分段，供分别着色的 Label 渲染。

    花在前、矿在后；分隔符用中性色，花/矿数值按各自增减方向着色。
    """
    flower = _int(totals.get("flower", 0))
    ore = _int(totals.get("ore", 0))
    return [
        (f"[花] {_signed_count(flower)}", _category_color(flower)),
        ("  -  ", COLOR_MUTED),
        (f"[矿] {_signed_count(ore)}", _category_color(ore)),
    ]


def zero_fill_missing_sides(
    rows: list[dict[str, Any]],
    material_ids: Iterable[str],
    desired_before: dict[str, dict[str, int]],
    desired_after: dict[str, dict[str, int]],
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]], set[str]]:
    """确认操作：把待确认材料里 unmatched 行的缺失侧补 0。

    用户核对后确认「本来就是 0」，无需手动填 0：这里为每侧缺失的材料
    生成 quantity=0 的期望值，交由 save_board_edits 写修正并重算差值，
    使该材料从 unmatched 变成 changed（delta=已知侧-0）。changed 行两侧
    都有值，保持原样；返回 (before, after, 被补 0 的材料 id 集合)。
    """
    wanted = {str(item) for item in material_ids if str(item)}
    row_by_id = {
        str(row.get("material_id", "")): row
        for row in rows
        if isinstance(row, dict) and str(row.get("material_id", ""))
    }
    before = {key: dict(value) for key, value in desired_before.items()}
    after = {key: dict(value) for key, value in desired_after.items()}
    filled: set[str] = set()
    for material_id in wanted:
        row = row_by_id.get(material_id)
        if row is None or row.get("kind") != "unmatched":
            continue
        if row.get("before") is None and material_id not in before:
            before[material_id] = {"quantity": 0, "stack_count": 0}
            filled.add(material_id)
        if row.get("after") is None and material_id not in after:
            after[material_id] = {"quantity": 0, "stack_count": 0}
            filled.add(material_id)
    return before, after, filled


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


def modify_material_quantities(
    before_map: dict[str, dict[str, int]],
    after_map: dict[str, dict[str, int]],
    material_id: str,
    before_raw: str,
    after_raw: str,
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """「修改」弹窗提交：解析两侧输入并更新期望快照，返回新字典副本。

    - 空白输入 -> 该侧保持原值不变（不覆盖、不清空）。
    - 非负整数 -> 更新该侧数量；原本缺失该侧时新增 quantity 项。
    - 非法输入（负数/非数字）-> 抛 ValueError，由 UI 提示且不落盘。
    变化量仍由下游 report_data 重算，这里只产出 before/after 期望快照。
    """
    if not material_id:
        raise ValueError("材料名为空")

    def parse(raw: str) -> int | None:
        text = str(raw).strip()
        if not text:
            return None
        value = _int(text, -1)
        if value < 0:
            raise ValueError(f"数量必须是非负整数：{text!r}")
        return value

    before_val = parse(before_raw)
    after_val = parse(after_raw)
    if before_val is None and after_val is None:
        raise ValueError("采集前和采集后至少填写一项")

    before = {key: dict(value) for key, value in before_map.items()}
    after = {key: dict(value) for key, value in after_map.items()}
    if before_val is not None:
        before.setdefault(material_id, {"quantity": before_val, "stack_count": 1})[
            "quantity"
        ] = before_val
    if after_val is not None:
        after.setdefault(material_id, {"quantity": after_val, "stack_count": 1})[
            "quantity"
        ] = after_val
    return before, after


def save_board_edits(
    task_id: str,
    desired_before: dict[str, dict[str, int]],
    desired_after: dict[str, dict[str, int]],
    note: str = "桌面看板修正",
) -> dict[str, Any]:
    """保存看板编辑：只写 corrections 与 report_data，原始证据不动。"""
    analysis_dir = paths_for_task(task_id)["analysis_dir"]
    return report_data.save_board_edits(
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
        return "当前没有任务；请先在任务面板新建任务。"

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

    lines.append(f"分析结果：{'有' if has_report(current) else '无'}")
    return "\n".join(lines)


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
    - 按住左键拖动图片平移；打开时自动适配窗口。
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

        # 画布承载图片（无工具栏，图片占满窗口，顶部不留白）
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
            # 窗口尚未渲染时 canvas 尺寸为 1，退回窗口尺寸兜底。
            width, height = self._win_size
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
        self.root.title("采集物计算器")
        # 默认即最小尺寸，用户可自行拉大窗口。
        self.root.geometry("820x560")
        self.root.minsize(820, 560)

        self.output: "queue.Queue[Any]" = queue.Queue()
        self.busy = False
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
        self._apply_app_icon()

        self.current_task: str | None = None
        self.board: dict[str, Any] | None = None
        self.proc: subprocess.Popen | None = None
        self.proc_task: str | None = None
        self.capture_procs: dict[str, subprocess.Popen] = {}
        self._capture_buttons: dict[str, Any] = {}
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

        self._build_home()
        self._build_detail()

        self._show_home()
        self.root.after(100, self._poll)

    def _apply_app_icon(self) -> None:
        """用向阳花替换 tkinter 默认羽毛图标；图标读取失败不影响程序启动。"""
        # Windows 任务栏优先使用 .ico；图片由 APP_ICON_SOURCE 转换而来。
        # Windows 直接交给 ICO，让系统按当前 DPI 选择对应尺寸，
        # 避免 iconphoto 的单一大图被 Windows 再次缩放而发虚。
        if sys.platform == "win32" and os.path.isfile(APP_ICON_FILE):
            with contextlib.suppress(Exception):
                self.root.iconbitmap(APP_ICON_FILE)
            return
        icon_path = APP_ICON_FILE if os.path.isfile(APP_ICON_FILE) else APP_ICON_SOURCE
        if self.has_pil and os.path.isfile(icon_path):
            with contextlib.suppress(Exception):
                image = self._image.open(icon_path).convert("RGBA")
                self._app_icon_photo = self._imagetk.PhotoImage(image)
                self.root.iconphoto(True, self._app_icon_photo)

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
            self._show_empty("上传采集前后的背包截图，并点击【开始分析】获取对比结果")
        self.page_detail.tkraise()
        # 页面抬起后下一轮事件循环再配置一次，首次新建进入时才能拿到真实尺寸。
        self.page_detail.after_idle(self._refresh_empty_placeholder_layout)

    # ---------- 构建：主页任务面板 ----------
    def _build_home(self) -> None:
        tk = self.tk
        ttk = self.ttk
        page = self.page_home
        page.columnconfigure(0, weight=1)
        # 覆盖 __init__ 里为叠放页面设置的 row0 weight=1：按钮栏不伸展，
        # 否则这一行会被窗口高度撑大，按钮上下出现大片空白。
        page.rowconfigure(0, weight=0)
        page.rowconfigure(1, weight=1)

        # 主操作按钮栏：恢复按钮到原大小，保留 8px 上下留白。
        style = ttk.Style()
        style.configure("Home.Treeview", foreground=TASK_TEXT_COLOR, fieldbackground="#ffffff")
        style.configure("Home.Treeview.Heading", foreground=TASK_TEXT_COLOR)
        bar = ttk.Frame(page, padding=(14, HOME_BUTTON_PAD_Y, 12, HOME_BUTTON_PAD_Y))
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
        columns = ("name", "status", "net", "start", "description")
        # 不用 tree 列：tree 列会为层级图标预留缩进，导致任务名与表头错位。
        self.task_tree = ttk.Treeview(
            frame, columns=columns, show="headings", height=18, style="Home.Treeview"
        )
        for text_col, text in (
            ("name", "任务名"),
            ("status", "状态"),
            ("net", "变化"),
            ("start", "开始时间"),
            ("description", "描述"),
        ):
            self.task_tree.heading(text_col, text=text, anchor="w")
        # 所有列固定宽度：总和略超最小窗口，滚动条才按内容/窗口自适应。
        for col, width in TASK_COLUMN_WIDTHS.items():
            self.task_tree.column(col, width=width, stretch=False, anchor="w")
        self.task_tree.column("description", width=DESC_MIN_WIDTH, stretch=False, anchor="w")
        # 任务列表统一黑字，不因变化增减上色（tag 控制行文字颜色）。
        self.task_tree.tag_configure("normal", foreground=TASK_TEXT_COLOR)
        vscroll = ttk.Scrollbar(frame, orient="vertical", command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=vscroll.set)
        self.task_tree.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        # 横向滚动条：下方单行；是否显示由内容宽度与可视宽度决定。
        self.task_hscroll = ttk.Scrollbar(frame, orient="horizontal", command=self.task_tree.xview)
        self.task_tree.configure(xscrollcommand=self._on_task_xscroll)
        self.task_hscroll.grid(row=1, column=0, sticky="ew")
        self._hscroll_shown = True
        # 窗口/列宽变化时重新评估横向滚动条显示状态。
        frame.bind("<Configure>", lambda _e: self._refresh_task_hscroll(), add="+")
        self.task_tree.bind("<<TreeviewSelect>>", self._on_task_row_selected)
        self.task_tree.bind("<Double-Button-1>", self._on_home_cell_double)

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
        # 前两行按内容高度排布；最后一行吸收剩余空间，用于垂直居中分析按钮。
        self.capture_column.rowconfigure(3, weight=1)
        self._build_capture_column(self.capture_column)

        self.board_area = ttk.Frame(body)
        self.board_area.grid(row=0, column=1, sticky="nsew")
        self.board_area.columnconfigure(0, weight=1)
        self.board_area.rowconfigure(0, weight=1)
        self._build_table()
        self._build_bottom()
        self._build_add_panel(self.board_area, 2)
        self._build_empty_placeholder(self.board_area)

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
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        self._build_capture_zone(parent, task.PHASE_BEFORE, "采集前截图", 1)
        self._build_capture_zone(parent, task.PHASE_AFTER, "采集后截图", 2)
        self._build_capture_foot(parent, 3)

    def _build_capture_zone(self, parent: Any, phase: str, title: str, row: int) -> None:
        """构建单个截图区：开始截图/选择文件按钮 + 计数 + 缩略图预览。"""
        tk = self.tk
        ttk = self.ttk
        zone = ttk.LabelFrame(parent, text=title, padding=(8, 6))
        # 只横向伸展、不随窗口拉高：避免缩略图下方出现大片空白。
        zone.grid(row=row, column=0, sticky="ew", pady=(0, 4 if row == 1 else 0))
        zone.columnconfigure(0, weight=1)

        btns = ttk.Frame(zone)
        btns.grid(row=0, column=0, sticky="ew")
        capture_btn = ttk.Button(
            btns,
            text=capture_button_label(False),
            command=lambda: self._toggle_hotkey_capture(phase),
        )
        capture_btn.grid(row=0, column=0, padx=(0, 6))
        self._capture_buttons[phase] = capture_btn
        ttk.Button(btns, text="选择文件", command=lambda: self._choose_files(phase)).grid(
            row=0, column=1, padx=(0, 6)
        )

        count_var = tk.StringVar(value="已提交 0 张")
        setattr(self, f"_{phase}_count_var", count_var)
        ttk.Label(zone, textvariable=count_var).grid(row=1, column=0, sticky="w", pady=(2, 2))

        # 缩略图容器：每张图一个带「×」删除按钮的小卡片，一行 2 张（× 在正下方）。
        # 无截图时这里改放「背包为空」按钮；设最小高度让两种状态布局一致。
        thumbs = ttk.Frame(zone)
        thumbs.grid(row=2, column=0, sticky="ew")
        thumbs.columnconfigure(0, weight=1)
        thumbs.rowconfigure(0, minsize=CAPTURE_THUMBS_MIN_HEIGHT)
        setattr(self, f"_{phase}_thumbs", thumbs)
        setattr(self, f"_{phase}_thumb_refs", [])

    def _build_capture_foot(self, parent: Any, row: int) -> None:
        """截图区底部：分析按钮，居中显示在采集后缩略图下方。"""
        ttk = self.ttk
        foot = ttk.Frame(parent)
        foot.grid(row=row, column=0, sticky="nsew")
        self.analyze_btn = ttk.Button(foot, text="开始分析", command=self._start_analysis)

        # 目标位置 = 紧贴采集后区域时的旧位置 与 区域正中央 的中点。
        # 旧位置中心约为「区域顶部 + 按钮高度的一半 + 6px 间距」。
        def reposition() -> None:
            height = foot.winfo_height()
            btn_height = self.analyze_btn.winfo_height() or self.analyze_btn.winfo_reqheight()
            y = max(0, height / 4 + 9.75 - btn_height / 2)
            self.analyze_btn.place(relx=0.5, y=y, anchor="n")

        foot.bind("<Configure>", lambda _event: reposition(), add="+")
        foot.after_idle(reposition)

    def _refresh_collect_area(self) -> None:
        """刷新采集区：两轮缩略图/计数、分析按钮文案与可用性。"""
        if not self.current_task:
            return
        for phase in (task.PHASE_BEFORE, task.PHASE_AFTER):
            self._refresh_capture_zone(phase)
            self._refresh_capture_button(phase)
        spec = analysis_button_spec(self.current_task, self.busy)
        self.analyze_btn.configure(
            text=spec["text"],
            state=self.tk.NORMAL if spec["enabled"] else self.tk.DISABLED,
        )

    def _refresh_capture_button(self, phase: str) -> None:
        """根据截图子进程是否运行，切换「开始截图 / 结束截图」。"""
        button = self._capture_buttons.get(phase)
        if button is None:
            return
        proc = self.capture_procs.get(phase)
        running = proc is not None and proc.poll() is None
        button.configure(text=capture_button_label(running))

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

        # 有截图：提交成功即覆盖此前「背包为空」声明（避免声明与截图共存导致
        # 口径冲突），缩略图占据该区域。
        if frames:
            if empty_backpack.is_declared(self.current_task, phase):
                empty_backpack.clear(self.current_task, phase)
        else:
            # 无截图：显示「背包为空 / 背包已空」按钮，二者互斥占据缩略图区。
            declared = empty_backpack.is_declared(self.current_task, phase)
            text, disabled = empty_backpack_button_state(False, declared)
            self.ttk.Button(
                container,
                text=text,
                state=self.tk.DISABLED if disabled else self.tk.NORMAL,
                command=lambda ph=phase: self._declare_empty_backpack(ph),
            ).grid(row=0, column=0, sticky="w")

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
            return
        try:
            ImageViewer(self.root, path, title=os.path.basename(path))
        except Exception:
            pass

    def _toggle_hotkey_capture(self, phase: str) -> None:
        """截图按钮：未运行则开始，运行中则发送结束热键。"""
        proc = self.capture_procs.get(phase)
        if proc is not None and proc.poll() is None:
            self._finish_hotkey_capture(phase)
            return
        self._start_hotkey_capture(phase)

    def _finish_hotkey_capture(self, phase: str) -> None:
        """结束截图：终止子进程并补写清单（合成热键无法触发子进程监听）。"""
        if not self.current_task:
            return
        proc = self.capture_procs.get(phase)
        if stop_capture_process(proc, self.current_task, phase):
            # pump 线程会读到进程结束并投递 done token，统一在 _poll 里收尾刷新；
            # 这里也立即刷新一次按钮，避免等待期间仍显示「结束截图」。
            self._refresh_capture_button(phase)

    def _start_hotkey_capture(self, phase: str) -> None:
        """启动快捷键截图子进程并自动最小化窗口；结束自动恢复并刷新。

        同一时刻只允许一个采集阶段截图：开始本阶段前，若另一阶段仍在截图，
        先结束它，避免两轮注册相同全局热键导致同一批图被双写到 BEFORE/AFTER。
        """
        if not self.current_task:
            return
        if has_report(self.current_task):
            return
        # 阶段互斥：另一阶段在跑就先结束，避免同一次截图同时落入两轮。
        other = other_capture_phase(phase)
        other_proc = self.capture_procs.get(other)
        if other_proc is not None and other_proc.poll() is None:
            self._finish_hotkey_capture(other)
        if phase in getattr(self, "capture_procs", {}):
            proc = self.capture_procs[phase]
            if proc is not None and proc.poll() is None:
                return
        kind = "capture_before" if phase == task.PHASE_BEFORE else "capture_after"
        try:
            proc = start_process(kind, self.current_task)
        except (OSError, ValueError):
            return
        self.capture_procs[phase] = proc
        self._refresh_capture_button(phase)
        self._minimize_window()
        label = "采集前" if phase == task.PHASE_BEFORE else "采集后"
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
            return
        from tkinter import filedialog

        paths = filedialog.askopenfilenames(
            title="选择截图文件（可多选）",
            filetypes=[("图片文件", "*.png *.jpg *.jpeg *.bmp *.webp"), ("所有文件", "*.*")],
        )
        if not paths:
            return
        import_image_files(self.current_task, phase, list(paths))
        self._refresh_capture_zone(phase)
        self._refresh_collect_area()

    def _declare_empty_backpack(self, phase: str) -> None:
        """声明某轮背包为空：落盘标记，刷新按钮与分析按钮可用性。

        出报告后截图区锁定，不再接受声明变更；已有截图时按钮本就不渲染。
        """
        if not self.current_task or has_report(self.current_task):
            return
        if phase_frames(self.current_task, phase):
            return
        if not empty_backpack.declare(self.current_task, phase):
            return
        self._refresh_capture_zone(phase)
        self._refresh_collect_area()

    def _delete_screenshot(self, phase: str, path: str) -> None:
        """删除单张已提交截图（仅限未生成报告的任务）。"""
        if not self.current_task:
            return
        if has_report(self.current_task):
            return
        remove_phase_frame(self.current_task, phase, path)
        self._refresh_capture_zone(phase)
        self._refresh_collect_area()

    def _start_analysis(self) -> None:
        """两轮截图就绪后分析；已有报告则就地重新分析，覆盖旧结果与旧修正。"""
        if not self.current_task:
            return
        def ready(phase: str) -> bool:
            return bool(phase_frames(self.current_task, phase)) or empty_backpack.is_declared(
                self.current_task, phase
            )

        if not (ready(task.PHASE_BEFORE) and ready(task.PHASE_AFTER)):
            return
        reanalyze = has_report(self.current_task)
        if reanalyze:
            # 旧修正与旧确认会让 report_data 继续展示上一轮结果；重新分析要看到
            # 本轮识别结果，必须先清掉两者（原始识别证据与截图不动）。
            if not clear_old_corrections(self.current_task):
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

        back = ttk.Button(top, text="返回", command=self._show_home)
        back.grid(row=0, column=0, sticky="w")

    def _build_table(self) -> None:
        tk = self.tk
        ttk = self.ttk
        frame = ttk.Frame(self.board_area, padding=(12, 6, 12, 0))
        frame.grid(row=0, column=0, sticky="nsew")
        self.table_frame = frame
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # 材料列表正上方：花/矿本次净变化汇总，数值按增减方向着色。
        # 用 tk.Label 而非 ttk.Label：Windows 默认主题下 ttk.Label 的
        # foreground 常被主题忽略，tk.Label 能保证绿/红/灰着色生效。
        summary_bar = tk.Frame(frame)
        summary_bar.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        self.category_labels: list[Any] = []
        for _ in range(3):
            label = tk.Label(summary_bar, text="", font=("", 13, "bold"))
            label.pack(side="left")
            self.category_labels.append(label)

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
        ttk = self.ttk
        bottom = ttk.Frame(self.board_area, padding=(12, 8, 12, 12))
        bottom.grid(row=1, column=0, sticky="ew")
        self.bottom_frame = bottom
        bottom.columnconfigure(5, weight=1)

        self.delete_btn = ttk.Button(bottom, text="删除", command=self._delete_material, state="disabled")
        self.delete_btn.grid(row=0, column=0, padx=(0, 4))
        self.add_btn = ttk.Button(bottom, text="补录材料", command=self._add_material)
        self.add_btn.grid(row=0, column=1, padx=4)
        self.modify_btn = ttk.Button(
            bottom, text="修改", command=self._open_modify_dialog, state="disabled"
        )
        self.modify_btn.grid(row=0, column=2, padx=4)
        self.confirm_btn = ttk.Button(
            bottom, text="确认", command=self._confirm_selected, state="disabled"
        )
        self.confirm_btn.grid(row=0, column=3, padx=4)
        self.confirm_all_btn = ttk.Button(bottom, text="确认全部", command=self._confirm_all)
        self.confirm_all_btn.grid(row=0, column=4, padx=4)

    def _build_add_panel(self, parent: Any, row: int) -> None:
        """补录材料的折叠栏：默认隐藏，展开后点击候选材料直接加入列表。"""
        tk = self.tk
        ttk = self.ttk
        panel = ttk.LabelFrame(parent, text="补录材料", padding=6)
        panel.grid(row=row, column=0, sticky="ew", pady=(6, 0))
        panel.grid_remove()

        self.add_hint_var = tk.StringVar(value="点击材料直接加入列表，数量待填")
        ttk.Label(panel, textvariable=self.add_hint_var, foreground=COLOR_MUTED).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        self.add_tree = ttk.Treeview(panel, columns=("name",), show="headings", height=8)
        self.add_tree.heading("name", text="未列出的材料", anchor="w")
        self.add_tree.column("name", width=180, anchor="w", stretch=True)
        add_scroll = ttk.Scrollbar(panel, orient="vertical", command=self.add_tree.yview)
        self.add_tree.configure(yscrollcommand=add_scroll.set)
        self.add_tree.grid(row=1, column=0, sticky="nsew")
        add_scroll.grid(row=1, column=1, sticky="ns")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        self.add_tree.bind("<<TreeviewSelect>>", self._add_from_panel)
        self.add_panel = panel
        self._add_panel_shown = False
        self._suppress_add_select = False

    def _build_empty_placeholder(self, parent: Any) -> None:
        """无截图/无结果时的独立提示：居中显示并自动换行，不占用材料名列。"""
        ttk = self.ttk
        placeholder = ttk.Frame(parent)
        placeholder.grid(row=0, column=0, sticky="nsew")
        self.empty_var = self.tk.StringVar(value="")
        label = ttk.Label(
            placeholder,
            textvariable=self.empty_var,
            justify="center",
            foreground=COLOR_MUTED,
        )
        label.place(relx=0.5, rely=0.5, anchor="center")
        placeholder.bind(
            "<Configure>",
            lambda event: label.configure(wraplength=max(160, event.width - 48)),
            add="+",
        )
        self.empty_placeholder = placeholder
        self.empty_label = label
        placeholder.grid_remove()

    def _refresh_empty_placeholder_layout(self) -> None:
        """页面抬起后再配置一次网格，确保首次进入详情页占位区获得真实尺寸。"""
        if hasattr(self, "empty_placeholder") and self.empty_placeholder.winfo_manager() == "grid":
            self.empty_placeholder.grid_configure(row=0, column=0, sticky="nsew")

    # ---------- 主页任务列表 ----------
    def _on_task_xscroll(self, first: str, last: str) -> None:
        """Treeview 横向滚动回调：转发给滚动条，并按可见比例更新显示状态。"""
        self.task_hscroll.set(first, last)
        visible = float(last) - float(first)
        self._set_task_hscroll(visible < 0.999)

    def _set_task_hscroll(self, show: bool) -> None:
        """按需 grid/grid_remove 横向滚动条，避免反复布局抖动。"""
        if show == getattr(self, "_hscroll_shown", None):
            return
        if show:
            self.task_hscroll.grid(row=1, column=0, sticky="ew")
        else:
            self.task_hscroll.grid_remove()
        self._hscroll_shown = show

    def _refresh_task_hscroll(self) -> None:
        """窗口大小变化后：表格总宽 > 可视宽度才显示横向滚动条。"""
        try:
            viewport = self.task_tree.winfo_width()
        except Exception:
            viewport = 0
        if viewport <= 1:  # 未绘制，交给后续 Configure 事件
            return
        total = sum(TASK_COLUMN_WIDTHS.values())
        total += int(self.task_tree.column("description", "width") or DESC_MIN_WIDTH)
        self._set_task_hscroll(needs_horizontal_scrollbar(total, viewport))

    def _refresh_task_list(self) -> None:
        """重建任务面板表格；iid 即 task_id，仅描述列可双击改备注。"""
        if not hasattr(self, "task_tree"):
            return
        rows = build_task_rows()
        self._task_rows = {row["task_id"]: row for row in rows}
        for iid in self.task_tree.get_children():
            self.task_tree.delete(iid)
        desc_width = description_column_width([str(row["description"]) for row in rows])
        self.task_tree.column("description", width=desc_width, stretch=False)
        for row in rows:
            net = home_change_text(row)
            self.task_tree.insert(
                "",
                "end",
                iid=row["task_id"],
                values=(
                    row["name"],
                    row["status_label"],
                    net,
                    row["started_at"],
                    row["description"],
                ),
                tags=("normal",),
            )
        self._update_home_buttons()
        self._refresh_task_hscroll()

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

    # ---------- 主页单元格双击：改备注（任务名为原始 task_id，不可编辑） ----------
    def _on_home_cell_double(self, event: Any) -> None:
        if self.task_tree.identify_region(event.x, event.y) != "cell":
            return
        column = self.task_tree.identify_column(event.x)
        if column != "#5":  # 仅描述列可编辑；任务名是原始 task_id，不可编辑。
            return
        iid = self.task_tree.identify_row(event.y)
        row = getattr(self, "_task_rows", {}).get(iid)
        if row is None:
            return
        self._open_home_editor(iid, column, row["description"])

    def _open_home_editor(self, iid: str, column: str, current: str) -> None:
        """在描述单元格上叠 Entry，回车/失焦提交，Esc 取消。"""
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
            value = editor.get().strip()[:DESC_MAX_CHARS]
            editor.destroy()
            if cancel:
                return
            task_meta.set_note(iid, value)
            self._refresh_task_list()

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
        if hasattr(self, "add_panel"):
            self._hide_add_panel()
        for label in self.category_labels:
            label.configure(text="")
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        if hasattr(self, "empty_placeholder"):
            self.empty_var.set(message)
            self.table_frame.grid_remove()
            self.bottom_frame.grid_remove()
            # 显式重新配置网格：仅 grid() 恢复时，首次进入详情页可能不触发布局，
            # 占位区会保持 1x1，导致文字看起来没显示。
            self.empty_placeholder.grid_configure(row=0, column=0, sticky="nsew")
            self.empty_placeholder.tkraise()
        self.delete_btn.configure(state="disabled")
        self.modify_btn.configure(state="disabled")

    def _render_board(self) -> None:
        assert self.board is not None
        if hasattr(self, "empty_placeholder"):
            self.empty_placeholder.grid_remove()
            self.table_frame.grid_configure(row=0, column=0, sticky="nsew")
            self.bottom_frame.grid_configure(row=1, column=0, sticky="ew")
        rows = self.board["rows"]
        for label, (text, color) in zip(
            self.category_labels, category_summary_parts(category_net_totals(rows))
        ):
            label.configure(text=text, foreground=color)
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
        self.modify_btn.configure(state="disabled")

    @staticmethod
    def _qty_text(value: Any) -> str:
        # 展示用千分位逗号；双击编辑取的是 row 里的纯整数，不受影响。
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
        self.modify_btn.configure(state=state)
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
        self._save_now(before, after)
        return True

    def _open_modify_dialog(self) -> None:
        """「修改」按钮：弹窗编辑选中材料的采集前/采集后数量。

        两个输入框留空表示保持原值不变；确定后走 save_board_edits 保存修正
        并重算差值，确认状态不受影响。
        """
        row = self._selected_row()
        if row is None or self.board is None or not self.current_task:
            return
        tk = self.tk
        ttk = self.ttk

        win = tk.Toplevel(self.root)
        win.title("修改材料数量")
        win.resizable(False, False)
        width, height = 320, 180
        screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{width}x{height}+{(screen_w - width) // 2}+{(screen_h - height) // 2}")
        win.bind("<Escape>", lambda _e: win.destroy())

        body = ttk.Frame(win, padding=(14, 12))
        body.pack(fill="both", expand=True)
        # 材料名（只读显示）
        name = str(row.get("display") or row["material_id"])
        ttk.Label(body, text=name, font=("", 11, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10)
        )
        ttk.Label(body, text="采集前").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Label(body, text="采集后").grid(row=2, column=0, sticky="w", pady=4)
        before_var = tk.StringVar(
            value="" if row.get("before") is None else str(row["before"])
        )
        after_var = tk.StringVar(
            value="" if row.get("after") is None else str(row["after"])
        )
        ttk.Entry(body, textvariable=before_var).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Entry(body, textvariable=after_var).grid(row=2, column=1, sticky="ew", pady=4)
        body.columnconfigure(1, weight=1)

        def submit() -> None:
            desired = self._desired()
            if desired is None:
                win.destroy()
                return
            before_map, after_map = desired
            try:
                new_before, new_after = modify_material_quantities(
                    before_map, after_map, row["material_id"],
                    before_var.get(), after_var.get(),
                )
            except ValueError as exc:
                from tkinter import messagebox

                messagebox.showerror("输入有误", str(exc), parent=win)
                return
            win.destroy()
            self._save_now(new_before, new_after)

        actions = ttk.Frame(body)
        actions.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(actions, text="取消", command=win.destroy).pack(side="right", padx=(4, 0))
        ttk.Button(actions, text="确定", command=submit).pack(side="right")
        win.grab_set()
        win.focus_set()

    def _delete_material(self) -> None:
        row = self._selected_row()
        desired = self._desired()
        if row is None or desired is None:
            return
        material_id = row["material_id"]
        before, after = desired
        analysis_dir = paths_for_task(self.current_task)["analysis_dir"]
        manual_ids = manual_rows.load_manual_rows(analysis_dir)
        if material_id in manual_ids:
            manual_ids.remove(material_id)
            manual_rows.save_manual_rows(self.current_task, analysis_dir, manual_ids)
        before.pop(material_id, None)
        after.pop(material_id, None)
        self._save_now(before, after)

    def _add_material(self) -> None:
        """点「补录材料」展开/收起候选列表，不再弹出模态窗口。"""
        if getattr(self, "_add_panel_shown", False):
            self._hide_add_panel()
            return
        if self.board is None:
            return
        existing_ids = {row["material_id"] for row in self.board["rows"]}
        candidates = candidate_material_ids(self._known_material_ids(), existing_ids)
        names = display_names.load()
        self._suppress_add_select = True
        try:
            for iid in self.add_tree.get_children():
                self.add_tree.delete(iid)
            for material_id in candidates:
                self.add_tree.insert(
                    "", "end", iid=material_id, values=(display_names.display_name(material_id, names),)
                )
        finally:
            self._suppress_add_select = False
        self.add_hint_var.set(
            "点击材料直接加入列表，数量待填" if candidates else "没有可补录的材料"
        )
        self.add_panel.grid()
        self._add_panel_shown = True
        self.add_btn.configure(text="收起")

    def _hide_add_panel(self) -> None:
        self.add_panel.grid_remove()
        self._add_panel_shown = False
        self.add_btn.configure(text="补录材料")

    def _add_from_panel(self, _event: Any = None) -> None:
        """点击候选项：加入列表并选中/滚动到该材料，不覆盖快照里已有的数量。"""
        if getattr(self, "_suppress_add_select", False):
            return
        selected = self.add_tree.selection()
        if not selected or not self.current_task:
            return
        material_id = selected[0]
        desired = self._desired()
        if desired is None:
            return
        before, after = desired
        analysis_dir = paths_for_task(self.current_task)["analysis_dir"]
        manual_ids = manual_rows.load_manual_rows(analysis_dir) | {material_id}
        self._hide_add_panel()

        if material_id in before or material_id in after:
            # 快照里已有但 comparison 未列出（常见为前后数量相同）：只补展示行。
            if not manual_rows.save_manual_rows(self.current_task, analysis_dir, manual_ids):
                return
            self._refresh_board()
        else:
            # 0 只是待填占位并标记为待确认，不作为识别证据参与判断。
            after[material_id] = {"quantity": 0, "stack_count": 1}
            if not self._save_now(before, after):
                return
            manual_rows.save_manual_rows(self.current_task, analysis_dir, manual_ids)

        if material_id in self.tree.get_children():
            self.tree.selection_set(material_id)
            self.tree.focus(material_id)
            self.tree.see(material_id)
            self._on_row_selected(None)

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
    ) -> bool:
        """每次编辑后立即保存修正；确认状态独立，不因改数量而改变。"""
        if not self.current_task or self.board is None:
            return False
        result = save_board_edits(self.current_task, before, after)
        if not result.get("ok"):
            self._refresh_board()  # 回滚到磁盘现有结果，避免界面与落盘数据不一致
            return False
        self._refresh_board()
        self._refresh_task_list()
        return True

    # ---------- 显式核对确认 ----------
    def _confirm_materials(self, material_ids: list[str]) -> None:
        """把指定材料标记为已确认：保留已有确认，只增不减；落盘后刷新。

        确认时若材料是 unmatched（某侧缺数据），用户表示「本来就是 0」，
        自动把缺失侧补 0 并重算差值——省去手动填 0。changed 行不改动。
        """
        if not self.current_task or self.board is None or not material_ids:
            return
        analysis_dir = paths_for_task(self.current_task)["analysis_dir"]
        wanted = {str(item) for item in material_ids}
        wanted.discard("")
        # 只允许确认当前看板里存在的材料，避免残留 id 混进记录。
        current_ids = {row["material_id"] for row in self.board["rows"]}
        target = wanted & current_ids
        if not target:
            return

        # 用户确认即视为「缺失侧本来为 0」：补 0 写修正、重算 report_data。
        before, after, filled = zero_fill_missing_sides(
            self.board["rows"], target,
            self.board["desired_before"], self.board["desired_after"],
        )
        if filled:
            result = save_board_edits(
                self.current_task, before, after, "确认时缺失侧按 0 补录"
            )
            if not result.get("ok"):
                return  # 补 0 失败则不写确认，保持界面与数据一致

        existing = material_confirmations.load_confirmations(analysis_dir)
        merged = existing | target
        if not save_material_confirmations(self.current_task, merged, analysis_dir):
            return
        self._refresh_board()
        self._refresh_task_list()

    def _confirm_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        self._confirm_materials([row["material_id"]])

    def _confirm_all(self) -> None:
        if self.board is None or not self.board["rows"]:
            return
        self._confirm_materials([row["material_id"] for row in self.board["rows"]])

    # ---------- 后台任务（新建采集 / 重新分析，子进程执行） ----------
    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._update_home_buttons()
        if self._page == "detail":
            self._refresh_collect_area()

    @staticmethod
    def _append_status(text: str) -> None:
        """保留调用点以维持子进程输出的处理流程，但不再展示状态文本。"""
        return

    def _any_capture_running(self) -> bool:
        """是否还有截图子进程在运行（含尚未被 done token 清理的已退出项）。"""
        return any(
            proc is not None and proc.poll() is None
            for proc in self.capture_procs.values()
        )

    def _poll(self) -> None:
        while True:
            try:
                item = self.output.get_nowait()
            except queue.Empty:
                break
            capture_phase = is_capture_done(item)
            if capture_phase is not None:
                # 一轮快捷键截图结束：刷新该轮缩略图与主页列表。
                self.capture_procs.pop(capture_phase, None)
                # 仅在没有任何截图进程运行时才恢复窗口；否则阶段互斥结束旧轮的
                # 延迟 done token 会把刚启动的新一轮截图窗口恢复出来遮挡游戏。
                if not self._any_capture_running():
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
