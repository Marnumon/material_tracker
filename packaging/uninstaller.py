"""MaterialTracker 卸载器：确认后删除整个程序目录（含 data/ 全部历史数据）。

运行位置：MaterialTracker/Uninstall.exe（由构建脚本放入发布目录）。
流程：
1. 弹出确认框，明确告知会删除整个 MaterialTracker 目录及全部数据；
2. 若主程序仍在运行，提示并结束 MaterialTracker.exe；
3. 把自身复制到系统临时目录，以 --cleanup 重新启动；
4. 原进程退出，临时副本递归删除整个 MaterialTracker 目录；
5. 临时副本再通过 cmd 延迟删除自己。

注意：只允许删除名称为 MaterialTracker 且包含主程序/运行库的目录，
避免误删其他路径。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time

APP_DIR_NAME = "MaterialTracker"
MAIN_EXE = "MaterialTracker.exe"


def _messagebox():
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    return root, messagebox


def _is_our_app_dir(path: str) -> bool:
    if os.path.basename(os.path.normpath(path)) != APP_DIR_NAME:
        return False
    return os.path.isfile(os.path.join(path, MAIN_EXE)) or os.path.isdir(
        os.path.join(path, "_internal")
    )


def _main_process_running() -> bool:
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {MAIN_EXE}", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return False
    return MAIN_EXE.lower() in (result.stdout or "").lower()


def _kill_main_process() -> None:
    try:
        subprocess.run(
            ["taskkill", "/IM", MAIN_EXE, "/F"],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        pass


def _wait_pid_exit(pid: int, timeout_ms: int = 10000) -> None:
    """等待指定进程退出（Windows 同步句柄）。"""
    if pid <= 0:
        return
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return
    try:
        kernel32.WaitForSingleObject(handle, int(timeout_ms))
    finally:
        kernel32.CloseHandle(handle)


def _remove_tree(path: str, attempts: int = 24) -> OSError | None:
    last: OSError | None = None
    for _ in range(attempts):
        try:
            shutil.rmtree(path)
            return None
        except FileNotFoundError:
            return None
        except OSError as exc:
            last = exc
            time.sleep(0.25)
    return last


def _schedule_self_delete(tmp_exe: str) -> None:
    """退出后由独立 cmd 删除临时副本；带重试，避免文件句柄或杀软扫描延迟释放。

    使用 shell=True 传完整命令行，避免 list2cmdline 对内层引号的二次转义
    导致 del 找不到文件；最多重试约 30 秒。
    """
    cmd = (
        f'ping -n 2 127.0.0.1 >nul & '
        f'for /L %i in (1,1,40) do @(if exist "{tmp_exe}" '
        f'(del /f /q "{tmp_exe}" >nul 2>&1 & ping -n 2 127.0.0.1 >nul))'
    )
    try:
        subprocess.Popen(
            cmd,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        pass


def _run_cleanup(app_dir: str, parent_pid: int, silent: bool = False) -> int:
    if not _is_our_app_dir(app_dir):
        return 1
    _wait_pid_exit(parent_pid)
    _kill_main_process()
    root = None
    messagebox = None
    if not silent:
        try:
            root, messagebox = _messagebox()
        except Exception:
            messagebox = None
    error = _remove_tree(app_dir)
    if error is not None:
        if not silent:
            text = (
                "卸载未能完成：部分文件仍被占用或无权限删除。\n\n"
                f"残留目录：{app_dir}\n错误：{error}\n\n"
                "请关闭占用该目录的程序（资源管理器/杀毒软件）后手动删除该目录。"
            )
            if messagebox is not None:
                messagebox.showerror("MaterialTracker 卸载失败", text)
            else:
                print(text, file=sys.stderr)
        return 1
    if not silent and messagebox is not None:
        messagebox.showinfo(
            "MaterialTracker 已卸载",
            "已删除整个 MaterialTracker 目录，包括全部历史任务、截图与报告。",
        )
    if root is not None:
        try:
            root.destroy()
        except Exception:
            pass
    _schedule_self_delete(os.path.abspath(sys.executable))
    return 0


def _run_interactive() -> int:
    app_dir = os.path.dirname(os.path.abspath(sys.executable))
    if not _is_our_app_dir(app_dir):
        root, messagebox = _messagebox()
        messagebox.showerror(
            "MaterialTracker 卸载",
            f"无法确定程序目录：{app_dir}\n请从 MaterialTracker 文件夹内的 Uninstall.exe 运行。",
        )
        root.destroy()
        return 1

    root, messagebox = _messagebox()
    if not messagebox.askyesno(
        "卸载 MaterialTracker",
        "将删除整个 MaterialTracker 目录：\n"
        f"{app_dir}\n\n"
        "包括程序、全部历史任务、截图、分析结果与确认记录，且无法恢复。\n"
        "确定要卸载吗？",
        icon="warning",
    ):
        root.destroy()
        return 0

    if _main_process_running():
        if not messagebox.askyesno(
            "MaterialTracker 正在运行",
            "检测到 MaterialTracker 仍在运行，是否结束它并继续卸载？",
            icon="warning",
        ):
            root.destroy()
            return 0
        _kill_main_process()
        time.sleep(0.5)

    temp_dir = tempfile.gettempdir()
    temp_exe = os.path.join(temp_dir, f"MaterialTracker_uninstall_{os.getpid()}.exe")
    try:
        shutil.copy2(os.path.abspath(sys.executable), temp_exe)
    except OSError as exc:
        messagebox.showerror("MaterialTracker 卸载失败", f"无法准备卸载程序：{exc}")
        root.destroy()
        return 1
    root.destroy()

    creationflags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    try:
        subprocess.Popen(
            [temp_exe, "--cleanup", app_dir, str(os.getpid())],
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError as exc:
        _messagebox()[1].showerror("MaterialTracker 卸载失败", f"无法启动卸载进程：{exc}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 3 and args[0] == "--cleanup":
        return _run_cleanup(args[1], int(args[2]), "--silent" in args[3:])
    return _run_interactive()


if __name__ == "__main__":
    sys.exit(main())
