"""运行时路径解析：统一源码运行与打包（PyInstaller onedir）两种形态。

- 源码运行：根目录 = 本文件所在项目根；
- 打包运行：根目录 = 可执行文件所在目录（MaterialTracker/），
  数据写在程序旁的 data/，模板与图标从程序旁的 resources/ 读取；
  若外部 resources/ 缺失，再回退到打包内置目录。
"""

from __future__ import annotations

import os
import sys

APP_NAME = "MaterialTracker"


def is_frozen() -> bool:
    """当前是否运行在 PyInstaller 打包后的可执行文件中。"""
    return bool(getattr(sys, "frozen", False))


def app_root() -> str:
    """应用根目录：打包态取 exe 所在目录，源码态取项目根。"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def data_dir() -> str:
    """可写数据目录：程序根目录下的 data/。"""
    return os.path.join(app_root(), "data")


def tasks_dir() -> str:
    """任务目录：data/tasks。"""
    return os.path.join(data_dir(), "tasks")


def bundled_dir() -> str:
    """PyInstaller 解包目录（onefile 为临时目录，onedir 为 _internal）；源码态为项目根。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return os.path.abspath(meipass)
    return app_root()


def resources_dir() -> str:
    """资源目录：优先程序旁外置的 resources/，缺失时回退到内置目录。"""
    external = os.path.join(app_root(), "resources")
    if os.path.isdir(external):
        return external
    return os.path.join(bundled_dir(), "resources")


def templates_dir() -> str:
    """材料模板目录。"""
    return os.path.join(resources_dir(), "templates")
