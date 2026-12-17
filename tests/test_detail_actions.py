"""详情页分析按钮与自动保存相关纯逻辑测试（不创建 GUI 窗口）。"""

from __future__ import annotations

import os

import desktop
from inventory import corrections, task


def test_capture_button_label() -> None:
    assert desktop.capture_button_label(False) == "开始截图"
    assert desktop.capture_button_label(True) == "结束截图"


def test_finish_capture_hotkey_sends_ctrl_alt_enter(monkeypatch) -> None:
    from pynput import keyboard

    events: list[str] = []

    class FakeController:
        def press(self, key: object) -> None:
            events.append("press:" + str(key))

        def release(self, key: object) -> None:
            events.append("release:" + str(key))

    monkeypatch.setattr(keyboard, "Controller", FakeController)
    desktop.finish_capture_hotkey()
    assert events == [
        "press:" + str(keyboard.Key.ctrl),
        "press:" + str(keyboard.Key.alt),
        "press:" + str(keyboard.Key.enter),
        "release:" + str(keyboard.Key.enter),
        "release:" + str(keyboard.Key.alt),
        "release:" + str(keyboard.Key.ctrl),
    ]


def test_other_capture_phase() -> None:
    assert desktop.other_capture_phase(task.PHASE_BEFORE) == task.PHASE_AFTER
    assert desktop.other_capture_phase(task.PHASE_AFTER) == task.PHASE_BEFORE


def test_stop_capture_process_terminates_and_writes_manifest(tmp_path, monkeypatch) -> None:
    """结束截图：终止运行中的子进程并补写该轮 manifest；已退出则不动。"""
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desktop.manifest,
        "write_manifest",
        lambda tid, ph, d: written.append((tid, ph)) or d,
    )
    monkeypatch.setattr(
        desktop.task,
        "round_directory",
        lambda tid, ph: str(tmp_path / tid / ph),
    )

    class FakeProc:
        def __init__(self, running: bool) -> None:
            self.running = running
            self.terminated = False

        def poll(self):
            return None if self.running else 0

        def terminate(self) -> None:
            self.terminated = True
            self.running = False

        def wait(self, timeout=None):
            return 0

    running = FakeProc(True)
    assert desktop.stop_capture_process(running, "t1", task.PHASE_BEFORE) is True
    assert running.terminated is True
    assert written == [("t1", task.PHASE_BEFORE)]

    exited = FakeProc(False)
    assert desktop.stop_capture_process(exited, "t1", task.PHASE_AFTER) is False
    assert written == [("t1", task.PHASE_BEFORE)]  # 已退出进程不补写


def test_any_capture_running() -> None:
    class FakeProc:
        def __init__(self, running: bool) -> None:
            self.running = running

        def poll(self):
            return None if self.running else 0

    app = object.__new__(desktop.DesktopApp)
    app.capture_procs = {
        "before": FakeProc(False),
        "after": FakeProc(True),
    }
    assert app._any_capture_running() is True
    app.capture_procs["after"] = FakeProc(False)
    assert app._any_capture_running() is False


def test_analysis_button_spec_before_report(monkeypatch) -> None:
    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    monkeypatch.setattr(desktop, "has_report", lambda _tid: False)
    spec = desktop.analysis_button_spec("t1")
    assert spec["text"] == "开始分析"
    assert spec["enabled"] is True


def test_analysis_button_spec_after_report(monkeypatch) -> None:
    """已出报告时按钮变「重新分析」，仍可点击，无需回到看板/菜单。"""
    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    monkeypatch.setattr(desktop, "has_report", lambda _tid: True)
    spec = desktop.analysis_button_spec("t1")
    assert spec["text"] == "重新分析"
    assert spec["enabled"] is True


def test_analysis_button_spec_requires_both_rounds_ready(monkeypatch) -> None:
    """两轮都就绪（有截图或声明空背包）才可用；单侧截图不再自动放行。"""
    monkeypatch.setattr(
        desktop,
        "phase_frames",
        lambda _tid, ph: [] if ph == task.PHASE_AFTER else ["frame.png"],
    )
    monkeypatch.setattr(desktop, "has_report", lambda _tid: False)
    # 只有采集前有截图、采集后既无截图也未声明 -> 不可用（回退自动推断）。
    monkeypatch.setattr(desktop.empty_backpack, "is_declared", lambda *_a: False)
    assert desktop.analysis_button_spec("t1")["enabled"] is False

    # 采集后声明空背包 -> 两轮就绪，可用。
    monkeypatch.setattr(
        desktop.empty_backpack, "is_declared",
        lambda _tid, ph: ph == task.PHASE_AFTER,
    )
    assert desktop.analysis_button_spec("t1")["enabled"] is True

    # 两轮都没有截图、也没声明则无从分析。
    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: [])
    monkeypatch.setattr(desktop.empty_backpack, "is_declared", lambda *_a: False)
    assert desktop.analysis_button_spec("t1")["enabled"] is False

    monkeypatch.setattr(desktop, "phase_frames", lambda _tid, _ph: ["frame.png"])
    busy = desktop.analysis_button_spec("t1", busy=True)
    assert busy["text"] == "分析中"
    assert busy["enabled"] is False


def test_candidate_material_ids_exclude_existing_and_follow_inventory_order() -> None:
    candidates = desktop.candidate_material_ids(
        {"喵喵草", "已有材料", "向阳花"}, {"已有材料"}
    )
    assert candidates == ["向阳花", "喵喵草"]


def test_clear_old_corrections_keeps_raw_evidence(tmp_path, monkeypatch) -> None:
    """重新分析清掉旧修正，但原始识别证据文件不被改动。"""
    analysis_dir = str(tmp_path / "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    monkeypatch.setattr(
        desktop, "paths_for_task", lambda _tid: {"analysis_dir": analysis_dir}
    )
    assert corrections.save_corrections(
        "t1",
        analysis_dir,
        [{"type": "set_material", "phase": "after", "material_id": "向阳花", "quantity": 7}],
    )
    assert len(corrections.load_corrections(analysis_dir)["payload"]["corrections"]) == 1

    raw_path = os.path.join(analysis_dir, "before_snapshot.json")
    raw_bytes = b'{"schema_version":1,"kind":"raw","payload":{}}'
    with open(raw_path, "wb") as handle:
        handle.write(raw_bytes)

    assert desktop.clear_old_corrections("t1") is True
    assert corrections.load_corrections(analysis_dir)["payload"]["corrections"] == []
    with open(raw_path, "rb") as handle:
        assert handle.read() == raw_bytes
