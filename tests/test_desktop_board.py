"""看板数据层测试：只测纯逻辑，不创建 GUI 窗口。"""

from __future__ import annotations

import os

import desktop
from inventory import manual_rows
from models.schema import SCHEMA_VERSION
from modules import storage


def _write_envelope(path: str, payload: dict) -> None:
    storage.save_raw(
        {"schema_version": SCHEMA_VERSION, "kind": "test", "payload": payload}, path
    )


def _make_analysis(
    root: str,
    task_id: str = "t1",
    with_report_data: bool = False,
    names: dict[str, str] | None = None,
) -> str:
    analysis_dir = os.path.join(root, task_id, "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    before = {
        "task_id": task_id,
        "phase": "before",
        "completeness": "complete",
        "materials": {
            "伞伞菌": {"material_id": "伞伞菌", "quantity": 100, "stack_count": 1},
            "向阳花": {"material_id": "向阳花", "quantity": 200, "stack_count": 1},
        },
    }
    after = {
        "task_id": task_id,
        "phase": "after",
        "completeness": "needs_review",
        "materials": {
            "伞伞菌": {"material_id": "伞伞菌", "quantity": 130, "stack_count": 1},
            "喵喵草": {"material_id": "喵喵草", "quantity": 50, "stack_count": 1},
        },
    }
    comparison = {
        "task_id": task_id,
        "net": [
            {
                "material_id": "伞伞菌",
                "before": 100,
                "after": 130,
                "delta": 30,
                "status": "needs_review",
                "reason": "",
            }
        ],
        "increased": [],
        "decreased": [],
        "unmatched": [
            {
                "material_id": "向阳花",
                "present_in": "before",
                "quantity": 200,
                "reason": "AFTER 快照 needs_review，不当 0",
                "severity": "high",
            }
        ],
        "completeness": "needs_review",
    }
    _write_envelope(os.path.join(analysis_dir, "before_snapshot.json"), before)
    _write_envelope(os.path.join(analysis_dir, "after_snapshot.json"), after)
    _write_envelope(os.path.join(analysis_dir, "comparison.json"), comparison)
    if with_report_data:
        _write_envelope(
            os.path.join(analysis_dir, "report_data.json"),
            {
                "task_id": task_id,
                "generated_at": "2026-12-12 23:00:00",
                "final": {"before": before, "after": after, "comparison": comparison},
                "corrections": {
                    "applied": [
                        {"id": "c1", "material_id": "伞伞菌", "type": "set_material", "phase": "after"}
                    ],
                    "skipped": [],
                    "invalid": [],
                },
            },
        )
    return analysis_dir


def test_material_icon_path_prefers_icon_dir_and_supports_webp(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(desktop, "PROJECT_ROOT", str(tmp_path))
    icons = tmp_path / "resources" / "material_icons"
    icons.mkdir(parents=True)
    (icons / "伞伞菌.webp").write_bytes(b"webp")
    template = tmp_path / "resources" / "templates"
    template.mkdir(parents=True)
    (template / "伞伞菌.png").write_bytes(b"png")

    # 图标目录里的 webp 优先于模板图
    assert desktop.material_icon_path("伞伞菌") == str(icons / "伞伞菌.webp")
    # 图标目录缺失时回退模板图
    (template / "喵喵草.png").write_bytes(b"png")
    assert desktop.material_icon_path("喵喵草") == str(template / "喵喵草.png")
    assert desktop.material_icon_path("不存在的材料") == ""


def test_material_icon_path_rejects_traversal(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(desktop, "PROJECT_ROOT", str(tmp_path))
    assert desktop.material_icon_path("..") == ""
    assert desktop.material_icon_path("../secret") == ""


def test_load_board_falls_back_to_raw_and_marks_unmatched(tmp_path) -> None:
    analysis_dir = _make_analysis(str(tmp_path))
    board = desktop.load_board("t1", analysis_dir, names={"伞伞菌": "小雨伞"})
    assert board is not None
    assert board["source"] == "raw"
    changed = [row for row in board["rows"] if row["kind"] == "changed"]
    unmatched = [row for row in board["rows"] if row["kind"] == "unmatched"]
    assert len(changed) == 1
    assert changed[0]["display"] == "小雨伞"
    assert changed[0]["delta"] == 30
    assert len(unmatched) == 1
    assert unmatched[0]["before"] == 200
    assert unmatched[0]["after"] is None
    assert unmatched[0]["delta"] is None
    assert board["unmatched_count"] == 1
    assert board["review_count"] >= 1


def test_load_board_prefers_report_data_and_marks_corrected(tmp_path) -> None:
    analysis_dir = _make_analysis(str(tmp_path), with_report_data=True)
    board = desktop.load_board("t1", analysis_dir, names={})
    assert board is not None
    assert board["source"] == "report_data"
    assert board["corrected_count"] == 1
    changed = next(row for row in board["rows"] if row["kind"] == "changed")
    assert changed["source"] == "user"


def test_load_board_missing_analysis(tmp_path) -> None:
    assert desktop.load_board("t1", str(tmp_path / "none")) is None


def test_load_board_marks_explicit_confirmations_only(tmp_path) -> None:
    analysis_dir = _make_analysis(str(tmp_path), "t_confirm")
    # 只确认「向阳花」（unmatched），「伞伞菌」（changed）保持待确认。
    from inventory import material_confirmations

    material_confirmations.save_confirmations(
        "t_confirm", analysis_dir, ["向阳花", "不存在的材料"]
    )
    board = desktop.load_board("t_confirm", analysis_dir)
    assert board is not None
    by_id = {row["material_id"]: row for row in board["rows"]}
    assert by_id["向阳花"]["confirmed"] is True
    assert by_id["伞伞菌"]["confirmed"] is False
    assert desktop.material_status_label(by_id["向阳花"]) == "已确认"
    assert desktop.material_status_label(by_id["伞伞菌"]) == "待确认"
    # 无效 id 不会出现在看板里（只是记录里多一项，不影响展示与判定）。
    assert "不存在的材料" not in by_id
    assert desktop.board_all_confirmed(board) is False


def test_load_board_rows_follow_inventory_order(tmp_path) -> None:
    """看板行按背包顺序从上到下，而非按变化量大小。"""
    task_id = "t-order"
    analysis_dir = os.path.join(str(tmp_path), task_id, "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    # 按变化量绝对值从大到小倒序写入，混入名单外材料与改名映射。
    material_ids = ["紫莲刚玉", "喵喵草", "星霜花", "向阳花", "伞伞菌", "骨片"]
    before = {"task_id": task_id, "phase": "before", "completeness": "complete", "materials": {}}
    after = {"task_id": task_id, "phase": "after", "completeness": "complete", "materials": {}}
    net = []
    for index, material_id in enumerate(material_ids):
        before["materials"][material_id] = {
            "material_id": material_id, "quantity": 100, "stack_count": 1,
        }
        after["materials"][material_id] = {
            "material_id": material_id, "quantity": 100 + (len(material_ids) - index), "stack_count": 1,
        }
        net.append({
            "material_id": material_id,
            "before": 100,
            "after": 100 + (len(material_ids) - index),
            "delta": len(material_ids) - index,
            "status": "ok",
            "reason": "",
        })
    comparison = {"task_id": task_id, "net": net, "unmatched": [], "completeness": "complete"}
    _write_envelope(os.path.join(analysis_dir, "before_snapshot.json"), before)
    _write_envelope(os.path.join(analysis_dir, "after_snapshot.json"), after)
    _write_envelope(os.path.join(analysis_dir, "comparison.json"), comparison)

    board = desktop.load_board(task_id, analysis_dir, names={"向阳花": "ZZZ 改名"})
    assert board is not None
    assert [row["material_id"] for row in board["rows"]] == [
        "向阳花", "喵喵草", "伞伞菌", "星霜花", "骨片", "紫莲刚玉",
    ]


def test_format_delta_and_color() -> None:
    assert desktop.format_delta({"kind": "changed", "delta": 30}) == "+30"
    assert desktop.format_delta({"kind": "changed", "delta": -5}) == "-5"
    assert desktop.format_delta({"kind": "unmatched", "delta": None}) == "—"
    assert desktop.row_color({"kind": "changed", "delta": 30}) == desktop.COLOR_INCREASE
    assert desktop.row_color({"kind": "changed", "delta": -5}) == desktop.COLOR_DECREASE
    assert desktop.row_color({"kind": "unmatched", "delta": None}) == desktop.COLOR_UNMATCHED


def test_apply_inline_quantity_recomputes_delta() -> None:
    row = {
        "material_id": "伞伞菌", "before": 100, "after": 130, "delta": 30,
        "kind": "changed", "source": "machine", "status": "ok",
    }
    changed = desktop.apply_inline_quantity(row, "before", 80)
    assert changed["delta"] == 50  # 变化由程序按 after-before 重算
    assert changed["kind"] == "changed" and changed["source"] == "user"
    assert row["delta"] == 30  # 原行不被原地修改

    # 补齐 unmatched 的另一侧后转为 changed，变化照常结算
    unmatched = {
        "material_id": "向阳花", "before": 200, "after": None, "delta": None,
        "kind": "unmatched", "source": "machine", "status": "needs_review",
    }
    filled = desktop.apply_inline_quantity(unmatched, "after", 50)
    assert filled["delta"] == -150 and filled["kind"] == "changed"


def test_apply_inline_quantity_rejects_invalid() -> None:
    row = {"material_id": "x", "before": 1, "after": 2, "delta": 1, "kind": "changed"}
    for column, value in (("before", -1), ("delta", 5), ("before", True), ("after", "x")):
        try:
            desktop.apply_inline_quantity(row, column, value)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝：列={column} 值={value!r}")


def test_format_count_groups_by_thousands() -> None:
    assert desktop.format_count(0) == "0"
    assert desktop.format_count(999) == "999"
    assert desktop.format_count(1000) == "1,000"
    assert desktop.format_count(1000000) == "1,000,000"
    assert desktop.format_count(-52869) == "-52,869"


def test_format_delta_uses_grouped_count() -> None:
    assert desktop.format_delta({"kind": "changed", "delta": 1000000}) == "+1,000,000"
    assert desktop.format_delta({"kind": "changed", "delta": -220299}) == "-220,299"
    assert desktop.format_delta({"kind": "unmatched", "delta": None}) == "—"


def test_manual_row_surfaces_unchanged_material_without_changing_quantity(tmp_path) -> None:
    analysis_dir = _make_analysis(str(tmp_path), "t-manual")
    # 覆盖成一份前后数量相同、comparison 里没有条目的材料。
    material = {"material_id": "海珊瑚", "quantity": 318, "stack_count": 1}
    _write_envelope(
        os.path.join(analysis_dir, "before_snapshot.json"),
        {"task_id": "t-manual", "phase": "before", "materials": {"海珊瑚": material}},
    )
    _write_envelope(
        os.path.join(analysis_dir, "after_snapshot.json"),
        {"task_id": "t-manual", "phase": "after", "materials": {"海珊瑚": material}},
    )
    _write_envelope(
        os.path.join(analysis_dir, "comparison.json"),
        {"task_id": "t-manual", "net": [], "unmatched": []},
    )
    assert manual_rows.save_manual_rows("t1", analysis_dir, {"海珊瑚"})
    assert manual_rows.load_manual_rows(analysis_dir) == {"海珊瑚"}

    board = desktop.load_board("t1", analysis_dir)
    assert board is not None
    assert [row["material_id"] for row in board["rows"]] == ["海珊瑚"]
    row = board["rows"][0]
    assert (row["before"], row["after"], row["delta"]) == (318, 318, 0)
    assert row["source"] == "user"


def test_list_board_tasks_sorted_desc(tmp_path, monkeypatch) -> None:
    _make_analysis(str(tmp_path), "t1")
    _make_analysis(str(tmp_path), "t3")
    _make_analysis(str(tmp_path), "t2")
    tasks = desktop.list_board_tasks(str(tmp_path))
    assert [item["task_id"] for item in tasks] == ["t3", "t2", "t1"]
