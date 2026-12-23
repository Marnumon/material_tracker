"""MaterialTracker 轻量安装引导：选择目录并解压内嵌发布包。

- 不写注册表、不建开始菜单/桌面快捷方式（纯绿色安装）；
- 默认解压到 %LOCALAPPDATA%\\Programs\\MaterialTracker，可改任意可写目录；
- 解压内容与 release zip 完全一致（主程序、_internal、resources、Uninstall.exe）；
- 若目标已存在，仅覆盖程序文件，不删除已有 data/ 历史任务。
"""

from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import PurePosixPath

APP_DIR_NAME = "MaterialTracker"


def payload_path() -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "payload", "payload.zip")


def default_parent() -> str:
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local, "Programs")


def is_writable_dir(path: str) -> bool:
    try:
        with tempfile.NamedTemporaryFile(dir=path, prefix=".mt_write_test_", delete=True):
            return True
    except OSError:
        return False


def validate_archive(zf: zipfile.ZipFile) -> None:
    for info in zf.infolist():
        name = info.filename
        parts = PurePosixPath(name).parts
        if name.startswith("/") or ".." in parts or ":" in name:
            raise ValueError(f"发布包内存在非法路径：{name!r}")
        if not parts or parts[0] != APP_DIR_NAME:
            raise ValueError(f"发布包内存在非 {APP_DIR_NAME}/ 内容：{name!r}")


def install_to(parent: str, payload: str) -> str:
    os.makedirs(parent, exist_ok=True)
    if not is_writable_dir(parent):
        raise PermissionError(f"目标目录不可写：{parent}")
    with zipfile.ZipFile(payload) as zf:
        validate_archive(zf)
        zf.extractall(parent)
    target = os.path.join(parent, APP_DIR_NAME)
    if not os.path.isfile(os.path.join(target, "MaterialTracker.exe")):
        raise RuntimeError("安装后未找到 MaterialTracker.exe")
    return target


def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.title("MaterialTracker 安装")
    root.geometry("560x215")
    root.resizable(False, False)

    parent_var = tk.StringVar(value=default_parent())
    status_var = tk.StringVar(value="选择安装位置后点击「安装」。")

    frame = tk.Frame(root, padx=16, pady=14)
    frame.pack(fill="both", expand=True)

    tk.Label(frame, text="安装位置（将在该目录下创建 MaterialTracker 文件夹）：", anchor="w").pack(fill="x")
    row = tk.Frame(frame)
    row.pack(fill="x", pady=(6, 8))
    entry = tk.Entry(row, textvariable=parent_var)
    entry.pack(side="left", fill="x", expand=True)

    def browse() -> None:
        current = parent_var.get().strip() or default_parent()
        chosen = filedialog.askdirectory(initialdir=current, title="选择安装目录")
        if chosen:
            parent_var.set(chosen)

    tk.Button(row, text="浏览…", width=8, command=browse).pack(side="left", padx=(8, 0))

    def do_install() -> None:
        parent = os.path.expandvars(os.path.expanduser(parent_var.get().strip()))
        if not parent:
            messagebox.showerror("MaterialTracker 安装", "请先选择安装位置。")
            return
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("MaterialTracker 安装", f"无法创建目录：\n{parent}\n{exc}")
            return
        if not is_writable_dir(parent):
            messagebox.showerror("MaterialTracker 安装", f"该目录不可写，请更换其他位置：\n{parent}")
            return
        target = os.path.join(parent, APP_DIR_NAME)
        if os.path.isdir(target) and os.listdir(target):
            if not messagebox.askyesno(
                "目标目录已存在",
                f"{target} 已存在。\n\n"
                "继续将覆盖程序文件；已有的 data/ 历史任务会保留。是否继续？",
                icon="warning",
            ):
                return
        install_button.config(state="disabled")
        browse_button.config(state="disabled")
        status_var.set("正在安装…")
        root.update_idletasks()
        try:
            installed = install_to(parent, payload_path())
        except Exception as exc:  # noqa: BLE001
            status_var.set("安装失败。")
            install_button.config(state="normal")
            browse_button.config(state="normal")
            messagebox.showerror("MaterialTracker 安装失败", str(exc))
            return
        status_var.set("安装完成。")
        messagebox.showinfo(
            "MaterialTracker 安装完成",
            f"已安装到：\n{installed}\n\n"
            f"启动程序：{os.path.join(installed, 'MaterialTracker.exe')}\n"
            f"卸载方式：运行 {os.path.join(installed, 'Uninstall.exe')}（会删除整个 MaterialTracker 目录及全部数据）",
        )
        root.destroy()

    tk.Label(
        frame,
        text="绿色安装：不写注册表，不创建快捷方式；删除 MaterialTracker 整个文件夹即彻底移除。",
        anchor="w",
        fg="#555555",
    ).pack(fill="x", pady=(0, 8))

    buttons = tk.Frame(frame)
    buttons.pack(fill="x", pady=(6, 4))
    install_button = tk.Button(buttons, text="安装", width=12, command=do_install)
    install_button.pack(side="right")
    browse_button = tk.Button(buttons, text="取消", width=10, command=root.destroy)
    browse_button.pack(side="right", padx=(0, 8))

    tk.Label(frame, textvariable=status_var, anchor="w", fg="#555555").pack(fill="x", pady=(6, 0))
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    # 供构建后自动验收使用的静默命令行入口（正常双击仍进入 GUI）。
    if len(args) >= 2 and args[0] == "--install":
        try:
            install_to(args[1], payload_path())
            return 0
        except Exception:
            return 1
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
