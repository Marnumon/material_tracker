"""简洁桌面入口：把现有命令行链路包成一个本地窗口。

使用标准库 tkinter，不引入额外 GUI 依赖。业务能力仍由 run.py / main.py /
analyze.py / report.py / report_editor.py / history.py 提供；本模块只负责：
- 显示当前任务与流程状态；
- 在后台线程执行长任务并把输出实时显示在日志区；
- 打开报告、编辑页与历史页。

用法：
    python desktop.py
    python desktop.py --check    # 只检查环境与当前任务，不打开窗口
"""

from __future__ import annotations

import argparse
import contextlib
import os
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Any, Callable

import analyze
import history
import main as capture_cli
import report
import run
from inventory import manifest, run_state, task

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DONE = object()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="材料统计器桌面入口")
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


def status_text(task_id: str | None = None) -> str:
    """生成可显示的任务状态摘要；没有任务时给出明确提示。"""
    current = task_id or task.read_current_task_id()
    if not current:
        return "当前没有任务；请先点击“一键开始/继续”或采集 BEFORE。"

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


def launch_editor(task_id: str) -> int:
    """单独启动编辑服务进程，避免阻塞桌面窗口；返回子进程 PID。"""
    process = subprocess.Popen(
        [
            sys.executable,
            os.path.join(PROJECT_ROOT, "edit_report.py"),
            "--task-id",
            task_id,
        ],
        cwd=PROJECT_ROOT,
    )
    return process.pid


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


class DesktopApp:
    """桌面窗口：状态区 + 操作按钮 + 日志区。"""

    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.root = tk.Tk()
        self.root.title("材料统计器")
        self.root.geometry("820x600")
        self.root.minsize(720, 520)

        self.output: "queue.Queue[Any]" = queue.Queue()
        self.busy = False
        self.action_buttons: list[Any] = []

        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(3, weight=1)

        status_frame = ttk.LabelFrame(self.root, text="当前状态", padding=10)
        status_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))

        self.status_var = tk.StringVar()
        status_label = ttk.Label(
            status_frame,
            textvariable=self.status_var,
            justify="left",
            anchor="nw",
        )
        status_label.pack(fill="x")

        action_frame = ttk.LabelFrame(self.root, text="操作", padding=10)
        action_frame.grid(row=1, column=0, sticky="ew", padx=12, pady=6)
        for column in range(2):
            action_frame.columnconfigure(column, weight=1)

        actions = [
            ("一键开始/继续", lambda: self._start("一键流程", run.main, ())),
            ("新任务一键", lambda: self._start("新任务一键流程", run.main, (["--restart"],))),
            ("采集 BEFORE", lambda: self._start("采集 BEFORE", capture_cli.main, (["--phase", "before"],))),
            ("采集 AFTER", lambda: self._start("采集 AFTER", capture_cli.main, (["--phase", "after"],))),
            ("分析（重跑识别）", self._analyze),
            ("仅重新生成报告", self._rebuild_report),
            ("刷新历史页", lambda: self._start("刷新历史页", history.generate_history, ())),
            ("打开报告", lambda: self._open_path("report")),
            ("编辑报告", self._edit_report),
            ("打开历史页", lambda: self._open_path("history")),
            ("刷新状态", self._refresh_status),
        ]
        for index, (text, command) in enumerate(actions):
            button = ttk.Button(action_frame, text=text, command=command)
            button.grid(
                row=index // 2,
                column=index % 2,
                sticky="ew",
                padx=4,
                pady=4,
            )
            if text in {
                "一键开始/继续",
                "新任务一键",
                "采集 BEFORE",
                "采集 AFTER",
                "分析（重跑识别）",
                "仅重新生成报告",
                "刷新历史页",
            }:
                self.action_buttons.append(button)

        log_frame = ttk.LabelFrame(self.root, text="运行日志", padding=10)
        log_frame.grid(row=3, column=0, sticky="nsew", padx=12, pady=(6, 12))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log = tk.Text(log_frame, wrap="word", height=16)
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self._refresh_status()
        self._append_log("桌面入口已就绪。长任务会在后台运行，日志显示在这里。\n")
        self.root.after(100, self._poll)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = self.tk.DISABLED if busy else self.tk.NORMAL
        for button in self.action_buttons:
            button.configure(state=state)

    def _append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self) -> None:
        while True:
            try:
                item = self.output.get_nowait()
            except queue.Empty:
                break
            if item is DONE:
                self._set_busy(False)
                self._refresh_status()
                continue
            self._append_log(str(item))
        self.root.after(100, self._poll)

    def _refresh_status(self) -> None:
        self.status_var.set(status_text())

    def _current_task(self) -> str | None:
        task_id = task.read_current_task_id()
        if not task_id:
            self._append_log("[UI] 当前没有任务，请先运行一键流程或采集 BEFORE。\n")
            return None
        return task_id

    def _start(self, label: str, func: Callable[..., Any], args: tuple[Any, ...]) -> None:
        if self.busy:
            self._append_log("[UI] 已有任务在运行，请等待完成。\n")
            return
        self._set_busy(True)
        threading.Thread(
            target=execute,
            args=(label, func, args, self.output),
            daemon=True,
        ).start()

    def _analyze(self) -> None:
        task_id = self._current_task()
        if task_id:
            self._start("分析", analyze.main, (["--task-id", task_id],))

    def _rebuild_report(self) -> None:
        task_id = self._current_task()
        if not task_id:
            return
        analysis_dir = paths_for_task(task_id)["analysis_dir"]

        def build() -> str | None:
            return report.generate_report(task_id, analysis_dir)

        self._start("重新生成报告", build, ())

    def _open_path(self, key: str) -> None:
        task_id = self._current_task()
        if not task_id:
            return
        path = paths_for_task(task_id)[key]
        if not open_in_browser(path):
            self._append_log(f"[UI] 文件不存在：{path}\n")

    def _edit_report(self) -> None:
        task_id = self._current_task()
        if not task_id:
            return
        try:
            pid = launch_editor(task_id)
            self._append_log(f"[UI] 编辑服务已启动（PID {pid}），浏览器会打开编辑页。\n")
        except OSError as exc:
            self._append_log(f"[UI] 编辑服务启动失败：{exc}\n")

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
