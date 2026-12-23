"""构建 MaterialTracker 发布包。

用法（项目根目录）：
    python packaging/build_release.py            # 跑测试 + 完整构建
    python packaging/build_release.py --skip-tests

产物（release/）：
    MaterialTracker-v<version>-win64.zip
    MaterialTracker-v<version>-win64-setup.exe
    SHA256SUMS.txt

源代码目录中不产生需提交的产物：build/、dist/、release/ 均在 .gitignore 中。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
VERSION = (PACKAGING / "version.txt").read_text(encoding="utf-8").strip()
APP_NAME = "MaterialTracker"
BUILD = ROOT / "build"
DIST = ROOT / "dist"
RELEASE = ROOT / "release"
ZIP_NAME = f"{APP_NAME}-v{VERSION}-win64.zip"
SETUP_NAME = f"{APP_NAME}-v{VERSION}-win64-setup.exe"

# 明确不进入发布的开发/测试依赖（即使被某些钩子间接拉入也排除）。
EXCLUDED_MODULES = [
    "pytest",
    "_pytest",
    "pluggy",
    "iniconfig",
    "py",
    "pip",
    "setuptools",
    "pkg_resources",
    "wheel",
    "tkinter.test",
    "numpy.distutils",
    "numpy.f2py",
    "numpy.testing",
    "ssl",
]


def build_env() -> dict[str, str]:
    """构建子进程环境：优先当前虚拟环境的 Library/bin。

    conda 环境下 PATH 可能先指向 base 环境，导致 PyInstaller 绑定
    base 的旧版 tcl/tk DLL（与当前 env 的 Tcl 数据目录版本不一致，
    打包后 tkinter 启动报 version conflict）。这里把当前解释器所属
    环境的目录提到最前，保证收集到的运行库与数据版本一致。
    """
    env = os.environ.copy()
    prefix = pathlib.Path(sys.prefix)
    preferred = [
        str(prefix / "Library" / "bin"),
        str(prefix),
        str(prefix / "Scripts"),
        str(prefix / "DLLs"),
    ]
    env["PATH"] = os.pathsep.join(preferred + [env.get("PATH", "")])
    return env


def run(cmd: list[str], *, cwd: pathlib.Path = ROOT) -> None:
    print("$", " ".join(str(part) for part in cmd))
    subprocess.run(cmd, cwd=str(cwd), env=build_env(), check=True)


def path_size(path: pathlib.Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_app() -> pathlib.Path:
    shutil.rmtree(DIST / APP_NAME, ignore_errors=True)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        APP_NAME,
        "--distpath",
        str(DIST),
        "--workpath",
        str(BUILD / "pyinstaller-app"),
        "--specpath",
        str(BUILD / "spec-app"),
        "--paths",
        str(ROOT),
        "--icon",
        str(ROOT / "resources" / "app_icon.ico"),
        "--collect-all",
        "wgc_python",
    ]
    for module in EXCLUDED_MODULES:
        cmd += ["--exclude-module", module]
    cmd.append(str(ROOT / "app_main.py"))
    run(cmd)
    app_dir = DIST / APP_NAME
    if not (app_dir / f"{APP_NAME}.exe").is_file():
        raise RuntimeError("主程序构建失败：未找到可执行文件")
    return app_dir


def prune_app(app_dir: pathlib.Path) -> list[str]:
    """清理用不到的臃肿文件，返回说明列表。"""
    removed: list[str] = []
    internal = app_dir / "_internal"
    # 代码只用 imread/imdecode/imwrite 等图像接口，视频解码库用不到（约 40MB）。
    patterns = (
        "**/opencv_videoio_ffmpeg*.dll",
        "**/opencv_videoio_ffmpeg*.dll.*",
    )
    for pattern in patterns:
        for item in internal.glob(pattern):
            try:
                size = item.stat().st_size
                item.unlink()
                removed.append(f"删除 {item.relative_to(app_dir)}（{size / 1e6:.1f}MB）")
            except OSError:
                pass
    # 仅使用 png/jpg/bmp 常见截图格式；Pillow 的 AVIF 插件（约 8MB）用不到。
    for item in (internal / "PIL").glob("_avif*.pyd"):
        try:
            size = item.stat().st_size
            item.unlink()
            removed.append(f"删除 {item.relative_to(app_dir)}（{size / 1e6:.1f}MB）")
        except OSError:
            pass
    return removed


def copy_resources(app_dir: pathlib.Path) -> None:
    target = app_dir / "resources"
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(ROOT / "resources", target)


def build_uninstaller(app_dir: pathlib.Path) -> None:
    out_dir = BUILD / "tools-dist"
    shutil.rmtree(out_dir, ignore_errors=True)
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--windowed",
            "--name",
            "Uninstall",
            "--distpath",
            str(out_dir),
            "--workpath",
            str(BUILD / "pyinstaller-uninstall"),
            "--specpath",
            str(BUILD / "spec-uninstall"),
            "--icon",
            str(ROOT / "resources" / "app_icon.ico"),
            "--exclude-module",
            "pytest",
            "--exclude-module",
            "_pytest",
            str(PACKAGING / "uninstaller.py"),
        ]
    )
    shutil.copy2(out_dir / "Uninstall.exe", app_dir / "Uninstall.exe")


def validate_app(app_dir: pathlib.Path) -> None:
    errors: list[str] = []
    for required in (
        app_dir / f"{APP_NAME}.exe",
        app_dir / "Uninstall.exe",
        app_dir / "_internal",
        app_dir / "resources" / "app_icon.ico",
    ):
        if not required.exists():
            errors.append(f"缺少必要项：{required}")
    templates = list((app_dir / "resources" / "templates").glob("*.png"))
    icons = list((app_dir / "resources" / "material_icons").glob("*.png"))
    if len(templates) != 41 or len(icons) != 41:
        errors.append(f"资源不完整：templates={len(templates)} material_icons={len(icons)}")
    for forbidden in ("data", "tests", "pytest.ini", ".workbuddy", ".idea"):
        if (app_dir / forbidden).exists():
            errors.append(f"发布目录不应包含：{forbidden}")
    py_files = [
        str(p.relative_to(app_dir))
        for p in app_dir.rglob("*.py")
        if "_internal" not in p.relative_to(app_dir).parts
    ]
    if py_files:
        errors.append(f"发布目录不应包含项目源码 .py：{py_files[:5]}")
    leaked = [
        str(p.relative_to(app_dir))
        for p in app_dir.rglob("*")
        if p.name.lower().startswith(("pytest", "_pytest", "pyinstaller"))
    ]
    if leaked:
        errors.append(f"发布目录包含开发/构建工具残留：{leaked[:5]}")
    ffmpeg = list(app_dir.rglob("opencv_videoio_ffmpeg*"))
    if ffmpeg:
        errors.append(f"未清理视频解码库：{[str(p) for p in ffmpeg]}")
    # conda 环境里 PATH 可能混入 base 的旧版 Tcl/Tk；校验与当前环境一致，避免启动时报版本冲突。
    env_bin = pathlib.Path(sys.prefix) / "Library" / "bin"
    for dll in ("tcl86t.dll", "tk86t.dll"):
        source = env_bin / dll
        built = app_dir / "_internal" / dll
        if source.is_file() and built.is_file() and sha256_file(source) != sha256_file(built):
            errors.append(f"{dll} 与当前环境的版本不一致（可能导致 tkinter 启动失败）")
    if errors:
        raise RuntimeError("发布目录检查失败：\n  - " + "\n  - ".join(errors))


def report_sizes(app_dir: pathlib.Path) -> None:
    internal = app_dir / "_internal"
    print("\n=== 发布目录体积（未压缩） ===")
    rows: list[tuple[int, str]] = []
    if internal.is_dir():
        for child in internal.iterdir():
            rows.append((path_size(child), child.name))
    total = path_size(app_dir)
    for size, name in sorted(rows, reverse=True)[:15]:
        print(f"  {size / 1e6:8.1f} MB  _internal/{name}")
    others = total - path_size(internal) - path_size(app_dir / "resources")
    print(f"  {others / 1e6:8.1f} MB  主程序与其余文件")
    print(f"  {path_size(app_dir / 'resources') / 1e6:8.1f} MB  resources/")
    print(f"  合计约 {total / 1e6:.1f} MB（{total / (1024 * 1024):.1f} MiB）")


def make_zip(app_dir: pathlib.Path) -> pathlib.Path:
    RELEASE.mkdir(exist_ok=True)
    zip_path = RELEASE / ZIP_NAME
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for item in sorted(app_dir.rglob("*")):
            relative = item.relative_to(DIST)
            if relative.parts and relative.parts[0] == "data":
                continue
            if item.is_dir():
                continue
            zf.write(item, relative.as_posix())
    return zip_path


def build_setup(zip_path: pathlib.Path) -> pathlib.Path:
    payload_dir = BUILD / "setup"
    shutil.rmtree(payload_dir, ignore_errors=True)
    payload_dir.mkdir(parents=True)
    payload_zip = payload_dir / "payload.zip"
    shutil.copy2(zip_path, payload_zip)
    out_dir = BUILD / "setup-dist"
    shutil.rmtree(out_dir, ignore_errors=True)
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--windowed",
            "--name",
            SETUP_NAME,
            "--distpath",
            str(out_dir),
            "--workpath",
            str(BUILD / "pyinstaller-setup"),
            "--specpath",
            str(BUILD / "spec-setup"),
            "--icon",
            str(ROOT / "resources" / "app_icon.ico"),
            "--add-data",
            f"{payload_zip};payload",
            "--exclude-module",
            "pytest",
            "--exclude-module",
            "_pytest",
            str(PACKAGING / "setup_app.py"),
        ]
    )
    setup_out = RELEASE / SETUP_NAME
    shutil.copy2(out_dir / SETUP_NAME, setup_out)
    return setup_out


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 MaterialTracker 发布包")
    parser.add_argument("--skip-tests", action="store_true", help="跳过构建前的全量 pytest")
    args = parser.parse_args()

    if not args.skip_tests:
        run([sys.executable, "-m", "pytest", "-q"])

    print(f"\n=== 构建 {APP_NAME} v{VERSION} ===")
    app_dir = build_app()
    for note in prune_app(app_dir):
        print(note)
    copy_resources(app_dir)
    build_uninstaller(app_dir)
    validate_app(app_dir)
    report_sizes(app_dir)

    zip_path = make_zip(app_dir)
    print(f"\n已生成 {zip_path.relative_to(ROOT)}（{zip_path.stat().st_size / 1e6:.1f} MB）")
    setup_path = build_setup(zip_path)
    print(f"已生成 {setup_path.relative_to(ROOT)}（{setup_path.stat().st_size / 1e6:.1f} MB）")

    sums = RELEASE / "SHA256SUMS.txt"
    lines = [
        f"{sha256_file(zip_path)}  {zip_path.name}",
        f"{sha256_file(setup_path)}  {setup_path.name}",
    ]
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已生成 {sums.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
