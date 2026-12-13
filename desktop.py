"""材料统计器桌面入口：任务面板（主页）+ 材料差异看板（详情页）。

主页以任务列表为中心：任务名 / 状态 / 净变化 / 开始与完成时间 / 描述，
可查看、新建、删除任务。状态只有「完成」和「进行中」两态：
完成 = 已提交 BEFORE 与 AFTER 截图 + 已分析 + 用户核对后保存确认；其余皆为进行中。
详情页看展示材料增减：图标 + 显示名 + BEFORE/AFTER + 变化量，
增加用绿色 +N、减少用红色 -N，无法可靠比较的单边材料用橙色标记为「无法比较」，
绝不把缺口当成 0。双击数量可改、可删误识别、可补录漏识别；保存后只写
corrections.json 及其派生产物，原始识别 JSON 与截图一律不动。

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
from typing import Any, Callable

import history
import report_editor
from inventory import display_names, manifest, run_state, task, task_labels, task_meta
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
    """把快照 payload 转成 {material_id: {quantity, stack_count}}。"""
    result: dict[str, dict[str, int]] = {}
    raw = payload.get("materials", {})
    if not isinstance(raw, dict):
        return result
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        material_id = str(value.get("material_id") or key)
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


def task_finish_time(task_id: str, status: str, state: dict[str, Any] | None = None) -> str:
    """完成时间：仅「完成」任务显示，取用户确认时间（confirmed_at）。"""
    if status != STATUS_DONE:
        return ""
    if isinstance(state, dict) and state.get("confirmed_at"):
        return _display_time(state.get("confirmed_at"))
    return ""


def infer_task_status(
    state: dict[str, Any] | None,
    has_before: bool,
    has_after: bool,
    has_report: bool,
) -> str:
    """面板只有两态：完成 / 进行中。

    「完成」要求三点同时满足：已提交 BEFORE 截图、已提交 AFTER 截图、
    已生成分析报告，并且用户核对后保存了最终确认（confirmed_at）。
    缺任何一项（含采集/分析中途、失败、未确认、无状态文件）都是「进行中」。
    """
    if has_before and has_after and has_report and run_state.is_confirmed(state):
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

    rows: list[dict[str, Any]] = []
    for task_id in scan_task_ids(root):
        summary = summary_map.get(task_id, {})
        state = load_state(task_id)
        report_path = os.path.join(task.task_directory(task_id), "analysis", "report.html")
        has_report = bool(summary.get("report_path")) or os.path.isfile(report_path)
        has_before = check_frames(task_id, task.PHASE_BEFORE)
        has_after = check_frames(task_id, task.PHASE_AFTER)
        status = infer_task_status(state, has_before, has_after, has_report)
        delta = summary.get("net_delta")
        rows.append(
            {
                "task_id": task_id,
                "name": task_labels.display_label(task_id, summary, labels),
                "status": status,
                "status_label": STATUS_LABELS.get(status, status),
                "net_delta": delta if isinstance(delta, int) and not isinstance(delta, bool) else None,
                "started_at": task_start_time(task_id, state),
                "finished_at": task_finish_time(task_id, status, state),
                "description": task_meta.get_note(task_id, notes),
                "has_report": has_report,
                "can_view": has_report,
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

    rows: list[dict[str, Any]] = []
    for item in comparison.get("net", []) or []:
        if not isinstance(item, dict):
            continue
        material_id = str(item.get("material_id", ""))
        if not material_id:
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
                "icon": material_icon_path(material_id),
            }
        )
    for item in comparison.get("unmatched", []) or []:
        if not isinstance(item, dict):
            continue
        material_id = str(item.get("material_id", ""))
        if not material_id:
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
                "icon": material_icon_path(material_id),
            }
        )

    rows.sort(key=lambda row: (-abs(_int(row["delta"])), str(row["display"])))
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


def pump_process(proc: subprocess.Popen, label: str, output: "queue.Queue[Any]") -> None:
    """后台读子进程输出进队列，结束时写完成标记与 DONE。"""
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            output.put(line)
    except (OSError, ValueError):
        pass
    finally:
        output.put(f"<<< {label} 结束（退出码 {proc.returncode}）\n")
        output.put(DONE)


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
        self._pending: tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]] | None = None
        self.proc: subprocess.Popen | None = None
        self.proc_task: str | None = None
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
        self._select_task(task_id)
        self.page_detail.tkraise()

    # ---------- 构建：菜单 ----------
    def _build_menu(self) -> None:
        tk = self.tk
        menubar = tk.Menu(self.root)

        task_menu = tk.Menu(menubar, tearoff=0)
        task_menu.add_command(label="新建任务", command=lambda: self._run_kind("新建任务", "new"))
        task_menu.add_separator()
        task_menu.add_command(
            label="采集前截图", command=lambda: self._run_kind("采集前截图", "capture_before", self.current_task)
        )
        task_menu.add_command(
            label="采集后截图", command=lambda: self._run_kind("采集后截图", "capture_after", self.current_task)
        )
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
        self.new_btn = ttk.Button(bar, text="新建任务", command=lambda: self._run_kind("新建任务", "new"))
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
        columns = ("status", "net", "start", "finish", "description")
        self.task_tree = ttk.Treeview(frame, columns=columns, show="tree headings", height=18)
        self.task_tree.heading("#0", text="任务名")
        self.task_tree.heading("status", text="状态")
        self.task_tree.heading("net", text="净变化")
        self.task_tree.heading("start", text="开始时间")
        self.task_tree.heading("finish", text="完成时间")
        self.task_tree.heading("description", text="描述")
        self.task_tree.column("#0", width=260, stretch=True)
        self.task_tree.column("status", width=90, anchor="center")
        self.task_tree.column("net", width=140, anchor="center")
        self.task_tree.column("start", width=130, anchor="center")
        self.task_tree.column("finish", width=130, anchor="center")
        self.task_tree.column("description", width=220, stretch=True)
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

    # ---------- 构建：详情页（差异看板） ----------
    def _build_detail(self) -> None:
        ttk = self.ttk
        page = self.page_detail
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        self._build_detail_top()
        self._build_table()
        self._build_bottom()

    def _build_detail_top(self) -> None:
        tk = self.tk
        ttk = self.ttk
        top = ttk.Frame(self.page_detail, padding=(12, 10, 12, 4))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(2, weight=1)

        back = ttk.Button(top, text="← 返回任务列表", command=self._show_home)
        back.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.summary_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.summary_var, font=("", 11, "bold")).grid(
            row=0, column=2, sticky="w"
        )
        self.legend_var = tk.StringVar(value="增加 +N 绿色   减少 -N 红色   无法比较 橙色")
        ttk.Label(top, textvariable=self.legend_var, foreground=COLOR_MUTED).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 0)
        )

    def _build_table(self) -> None:
        tk = self.tk
        ttk = self.ttk
        frame = ttk.Frame(self.page_detail, padding=(12, 6, 12, 0))
        frame.grid(row=1, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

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
        # 核心数据列加宽且随窗口伸展；材料列收窄，状态列固定。
        self.tree.column("#0", width=150, stretch=False)
        self.tree.column("before", width=180, anchor="center", stretch=True)
        self.tree.column("after", width=180, anchor="center", stretch=True)
        self.tree.column("delta", width=140, anchor="center", stretch=True)
        self.tree.column("status", width=120, anchor="center")

        self.tree.tag_configure("increase", foreground=COLOR_INCREASE)
        self.tree.tag_configure("decrease", foreground=COLOR_DECREASE)
        self.tree.tag_configure("unmatched", foreground=COLOR_UNMATCHED)

        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_selected)
        # 双击 before/after 单元格就地编辑数字；变化列只读，由程序结算。
        self.tree.bind("<Double-Button-1>", self._on_cell_double_click)

    def _build_bottom(self) -> None:
        tk = self.tk
        ttk = self.ttk
        bottom = ttk.Frame(self.page_detail, padding=(12, 8, 12, 12))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(6, weight=1)

        self.delete_btn = ttk.Button(bottom, text="删除误识别", command=self._delete_material, state="disabled")
        self.delete_btn.grid(row=0, column=0, padx=(0, 4))
        self.add_btn = ttk.Button(bottom, text="补录材料", command=self._add_material)
        self.add_btn.grid(row=0, column=1, padx=4)
        self.save_btn = ttk.Button(bottom, text="保存修正", command=self._save_edits)
        self.save_btn.grid(row=0, column=2, padx=4)

        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(bottom, textvariable=self.status_var, foreground=COLOR_MUTED).grid(
            row=1, column=0, columnspan=7, sticky="w", pady=(8, 0)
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
                    row["finished_at"],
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
        self.view_btn.configure(state=self.tk.NORMAL if row and row["can_view"] and not busy else self.tk.DISABLED)
        self.delete_btn_home.configure(state=self.tk.NORMAL if row and not busy else self.tk.DISABLED)
        self.delete_all_btn.configure(state=self.tk.NORMAL if not busy else self.tk.DISABLED)

    def _view_selected(self) -> None:
        row = self._selected_task_row()
        if row and row["can_view"]:
            self._show_detail(row["task_id"])

    # ---------- 主页单元格双击：改名/改备注 ----------
    def _on_home_cell_double(self, event: Any) -> None:
        if self.task_tree.identify_region(event.x, event.y) != "cell":
            return
        column = self.task_tree.identify_column(event.x)
        field = {"#0": "name", "#5": "description"}.get(column)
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
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.tree.insert("", "end", text=message)
        self.summary_var.set("")
        self.delete_btn.configure(state="disabled")

    def _render_board(self) -> None:
        assert self.board is not None
        rows = self.board["rows"]
        for iid in self.tree.get_children():
            self.tree.delete(iid)

        for row in rows:
            material_id = row["material_id"]
            image = self._icon_image(row.get("icon", ""))
            if row["kind"] == "unmatched":
                tag = "unmatched"
                status = "无法比较"
            else:
                tag = "increase" if int(row.get("delta") or 0) > 0 else "decrease"
                status = "待复核" if row["status"] == "needs_review" else (
                    "已修正" if row["source"] == "user" else "已识别"
                )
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

        summary = (
            f"变化 {self.board['changed_count']} 项 · 无法比较 {self.board['unmatched_count']} 项"
            f" · 待复核 {self.board['review_count']} 项"
        )
        if self.board["corrected_count"]:
            summary += f" · 已修正 {self.board['corrected_count']} 项"
        self.summary_var.set(summary)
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

    # ---------- 编辑 ----------
    def _desired(self) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]] | None:
        if self.board is None:
            return None
        before = {key: dict(value) for key, value in self.board["desired_before"].items()}
        after = {key: dict(value) for key, value in self.board["desired_after"].items()}
        return before, after

    # Treeview 的数据列：#0=材料（图标+名称），#1/#2=可编辑数量，其余只读。
    _EDITABLE_COLUMNS = {"#1": "before", "#2": "after"}

    def _on_cell_double_click(self, event: Any) -> None:
        """双击 before/after 单元格就地编辑；其它列与空白区忽略。"""
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        column = self.tree.identify_column(event.x)
        field = self._EDITABLE_COLUMNS.get(column)
        if field is None:
            return
        iid = self.tree.identify_row(event.y)
        rows = self.board["rows"] if self.board else []
        row = next((item for item in rows if item["material_id"] == iid), None)
        if row is None:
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
        """校验并提交：只允许非负整数，变化量交给 apply_inline_quantity 重算。"""
        value = _int(raw, -1)
        if value < 0:
            return False
        desired = self._desired()
        if desired is None or self.board is None:
            return False
        before, after = desired
        material_id = row["material_id"]
        updated = apply_inline_quantity(row, field, value)
        # 同步可编辑快照，供保存时按 raw→desired 求差。
        target = before if field == "before" else after
        target.setdefault(material_id, {"quantity": value, "stack_count": 1})["quantity"] = value
        for index, item in enumerate(self.board["rows"]):
            if item["material_id"] == material_id:
                self.board["rows"][index] = updated
                break
        self._pending = (before, after)
        self._render_board()
        phase = "采集前" if field == "before" else "采集后"
        self.status_var.set(
            f"{row['display']} 的{phase}改为 {value}，变化已自动结算；点「保存修正」生效"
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
        self._pending = (before, after)
        self.status_var.set(f"已标记删除 {material_id}，点「保存修正」生效")

    def _add_material(self) -> None:
        desired = self._desired()
        if desired is None:
            return
        before, after = desired
        material_ids = sorted(self._known_material_ids())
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
            self._pending = (before, after)
            self.status_var.set(f"已补录 {material_id}（{phase_var.get().upper()}={qty}），点「保存修正」生效")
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
        return {item for item in ids if item}

    def _save_edits(self) -> None:
        """核对完成后确认：有修正先落盘，再写入最终确认；无修正视为核对无误直接确认。"""
        if not self.current_task or self.board is None:
            return
        pending = getattr(self, "_pending", None)
        applied_text = ""
        if pending is not None:
            before, after = pending
            result = save_board_edits(self.current_task, before, after)
            if not result.get("ok"):
                errors = result.get("errors", [])
                self.status_var.set("保存失败：" + "；".join(str(item) for item in errors))
                return
            self._pending = None
            applied_text = f"已保存 {len(result.get('applied', []))} 条修正；"
        # 保存成功或核对无误：都记为「用户已核对确认」，任务进入完成态。
        run_state.mark_confirmed(self.current_task)
        self._refresh_task_list()
        self._refresh_board()
        self.status_var.set(applied_text + "已确认完成；原始识别证据未改动")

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
            if item is DONE:
                self.proc = None
                self.proc_task = None
                self._set_busy(False)
                self._refresh_task_list()
                if self.current_task:
                    self._refresh_board()
                continue
            self._append_status(str(item))
        self.root.after(100, self._poll)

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
        if self.current_task:
            # 重新分析会让原确认失效：任务回到「进行中」，待用户重新核对再确认。
            run_state.clear_confirmation(self.current_task)
            self._run_kind("重新分析", "analyze", self.current_task)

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
