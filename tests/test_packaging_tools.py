"""打包工具纯逻辑测试：安装器解压校验与卸载器目录保护。"""

from __future__ import annotations

import importlib.util
import pathlib
import zipfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_payload(path: pathlib.Path, entries: dict[str, bytes]) -> pathlib.Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_install_to_extracts_and_keeps_existing_data(tmp_path) -> None:
    setup_app = _load("mt_setup_app", "packaging/setup_app.py")
    payload = _make_payload(
        tmp_path / "payload.zip",
        {
            "MaterialTracker/MaterialTracker.exe": b"exe",
            "MaterialTracker/resources/a.png": b"png",
        },
    )
    parent = tmp_path / "Programs"
    keep = parent / "MaterialTracker" / "data" / "tasks" / "keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("old task", encoding="utf-8")

    installed = setup_app.install_to(str(parent), str(payload))

    assert installed == str(parent / "MaterialTracker")
    assert (parent / "MaterialTracker" / "MaterialTracker.exe").read_bytes() == b"exe"
    assert (parent / "MaterialTracker" / "resources" / "a.png").read_bytes() == b"png"
    assert keep.read_text(encoding="utf-8") == "old task"


def test_validate_archive_rejects_traversal_and_foreign_root(tmp_path) -> None:
    setup_app = _load("mt_setup_app2", "packaging/setup_app.py")
    bad = _make_payload(tmp_path / "bad.zip", {"MaterialTracker/../evil.txt": b"x"})
    with zipfile.ZipFile(bad) as zf:
        with pytest.raises(ValueError):
            setup_app.validate_archive(zf)
    foreign = _make_payload(tmp_path / "foreign.zip", {"Other/a.txt": b"x"})
    with zipfile.ZipFile(foreign) as zf:
        with pytest.raises(ValueError):
            setup_app.validate_archive(zf)


def test_uninstaller_only_accepts_material_tracker_app_dir(tmp_path) -> None:
    uninstaller = _load("mt_uninstaller", "packaging/uninstaller.py")
    good = tmp_path / "MaterialTracker"
    good.mkdir()
    assert not uninstaller._is_our_app_dir(str(good))  # 空目录也拒绝
    (good / "MaterialTracker.exe").write_text("", encoding="utf-8")
    assert uninstaller._is_our_app_dir(str(good))

    other = tmp_path / "Other"
    other.mkdir()
    (other / "MaterialTracker.exe").write_text("", encoding="utf-8")
    assert not uninstaller._is_our_app_dir(str(other))

    no_exe = tmp_path / "x" / "MaterialTracker"
    (no_exe / "_internal").mkdir(parents=True)
    assert uninstaller._is_our_app_dir(str(no_exe))
