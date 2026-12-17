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


def test_empty_round_missing_side_shows_zero_only_after_confirm(tmp_path) -> None:
    """空背包轮次：采集前快照无材料，comparison 已按 0 算 delta。

    材料行的「采集前」列在确认前保持 None（展示为「—」），用户确认后用
    comparison 里的权威值 0 展示；delta 始终按 0 计算，不受确认影响。
    """
    task_id = "t_empty"
    analysis_dir = os.path.join(str(tmp_path), task_id, "analysis")
    os.makedirs(analysis_dir, exist_ok=True)
    before = {
        "task_id": task_id,
        "phase": "before",
        "completeness": "complete",
        "materials": {},
        "empty_round": True,
    }
    after = {
        "task_id": task_id,
        "phase": "after",
        "completeness": "complete",
        "materials": {
            "黑晶琉璃": {"material_id": "黑晶琉璃", "quantity": 13031, "stack_count": 1}
        },
    }
    comparison = {
        "task_id": task_id,
        "net": [
            {
                "material_id": "黑晶琉璃",
                "before": 0,
                "after": 13031,
                "delta": 13031,
                "status": "ok",
                "reason": "",
            }
        ],
        "increased": [],
        "decreased": [],
        "unmatched": [],
        "completeness": "complete",
    }
    _write_envelope(os.path.join(analysis_dir, "before_snapshot.json"), before)
    _write_envelope(os.path.join(analysis_dir, "after_snapshot.json"), after)
    _write_envelope(os.path.join(analysis_dir, "comparison.json"), comparison)

    # 确认前：采集前缺失侧保持 None（展示为「—」），delta 已按 0 算对。
    board = desktop.load_board(task_id, analysis_dir)
    assert board is not None
    row = next(r for r in board["rows"] if r["material_id"] == "黑晶琉璃")
    assert row["before"] is None
    assert row["after"] == 13031
    assert row["delta"] == 13031

    # 确认后：采集前缺失侧用 comparison 的权威值 0 展示。
    from inventory import material_confirmations

    material_confirmations.save_confirmations(task_id, analysis_dir, ["黑晶琉璃"])
    board = desktop.load_board(task_id, analysis_dir)
    assert board is not None
    row = next(r for r in board["rows"] if r["material_id"] == "黑晶琉璃")
    assert row["before"] == 0
    assert row["after"] == 13031
    assert row["delta"] == 13031
    assert desktop.format_count(row["before"]) == "0"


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


def test_zero_fill_missing_sides_fills_only_unmatched_rows() -> None:
    """确认时把 unmatched 缺失侧补 0，changed 行不动；返回被补 0 的 id。"""
    rows = [
        {"material_id": "雪菇", "kind": "unmatched", "before": 27403, "after": None},
        {"material_id": "幽幽草", "kind": "unmatched", "before": None, "after": 41422},
        {"material_id": "蜂窝", "kind": "changed", "before": 100, "after": 130, "delta": 30},
    ]
    desired_before = {
        "雪菇": {"quantity": 27403, "stack_count": 1},
        "蜂窝": {"quantity": 100, "stack_count": 1},
    }
    desired_after = {
        "幽幽草": {"quantity": 41422, "stack_count": 1},
        "蜂窝": {"quantity": 130, "stack_count": 1},
    }

    before, after, filled = desktop.zero_fill_missing_sides(
        rows, ["雪菇", "幽幽草", "蜂窝"], desired_before, desired_after
    )

    assert filled == {"雪菇", "幽幽草"}
    assert after["雪菇"] == {"quantity": 0, "stack_count": 0}
    assert before["幽幽草"] == {"quantity": 0, "stack_count": 0}
    # changed 行两侧保持原值，未被覆盖。
    assert before["蜂窝"] == {"quantity": 100, "stack_count": 1}
    assert after["蜂窝"] == {"quantity": 130, "stack_count": 1}
    # 原始入参未被修改。
    assert "雪菇" not in desired_after
    assert "幽幽草" not in desired_before


def test_zero_fill_missing_sides_ignores_already_filled() -> None:
    rows = [
        {"material_id": "A", "kind": "unmatched", "before": None, "after": 5},
        {"material_id": "B", "kind": "unmatched", "before": None, "after": 7},
    ]
    before, after, filled = desktop.zero_fill_missing_sides(
        rows, ["A", "B"],
        {"B": {"quantity": 9, "stack_count": 1}},  # B 缺失侧已有值，不覆盖
        {"A": {"quantity": 5, "stack_count": 1}, "B": {"quantity": 7, "stack_count": 1}},
    )
    assert filled == {"A"}
    assert before["A"] == {"quantity": 0, "stack_count": 0}
    assert before["B"]["quantity"] == 9


def test_format_count_groups_by_thousands() -> None:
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


def test_modify_material_quantities_updates_both_sides() -> None:
    before = {"伞伞菌": {"quantity": 100, "stack_count": 1}}
    after = {"伞伞菌": {"quantity": 130, "stack_count": 1}}
    new_before, new_after = desktop.modify_material_quantities(
        before, after, "伞伞菌", "120", "150"
    )
    assert new_before["伞伞菌"]["quantity"] == 120
    assert new_after["伞伞菌"]["quantity"] == 150
    # 入参未被改动
    assert before["伞伞菌"]["quantity"] == 100
    assert after["伞伞菌"]["quantity"] == 130


def test_modify_material_quantities_blank_keeps_original() -> None:
    """留空表示保持原值，不清空也不当 0；缺失侧留空则不新增。"""
    before = {"伞伞菌": {"quantity": 100, "stack_count": 1}}
    after: dict[str, dict[str, int]] = {}
    new_before, new_after = desktop.modify_material_quantities(
        before, after, "伞伞菌", "", "80"
    )
    assert new_before["伞伞菌"]["quantity"] == 100  # 采集前留空保持原值
    assert new_after["伞伞菌"]["quantity"] == 80    # 采集后填写则补入


def test_modify_material_quantities_rejects_invalid() -> None:
    for before_raw, after_raw in (("-1", "5"), ("x", "5"), ("", ""), ("3.5", "5")):
        try:
            desktop.modify_material_quantities({}, {}, "伞伞菌", before_raw, after_raw)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝：{before_raw!r}/{after_raw!r}")
