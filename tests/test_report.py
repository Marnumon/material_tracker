"""可读报告生成测试：纯函数 + HTML 转义 + 缺文件降级。"""

import os

import report
from modules import storage


def _write_payload(path, payload):
    storage.save_raw(
        {"schema_version": "0.1.0", "kind": "test", "payload": payload}, path
    )


def _analysis(tmp_path, result=None, before=None, after=None):
    os.makedirs(tmp_path, exist_ok=True)
    if result is not None:
        _write_payload(os.path.join(tmp_path, "comparison.json"), result)
    if before is not None:
        _write_payload(os.path.join(tmp_path, "before_snapshot.json"), before)
    if after is not None:
        _write_payload(os.path.join(tmp_path, "after_snapshot.json"), after)
    return str(tmp_path)


def _write_report_data(analysis_dir, final, before, after, corrections, raw):
    storage.save_raw(
        {
            "schema_version": "0.1.0",
            "kind": "report_data",
            "payload": {
                "task_id": "t1",
                "generated_at": "2026-12-12 22:00:00",
                "final": {"before": before, "after": after, "comparison": final},
                "raw": {"before": before, "after": after, "comparison": raw},
                "corrections": corrections,
            },
        },
        os.path.join(analysis_dir, "report_data.json"),
    )


def _result(unmatched=None):
    return {
        "task_id": "t1",
        "increased": [{"material_id": "蜂窝", "before": 100, "after": 130, "delta": 30}],
        "decreased": [{"material_id": "消失", "before": 7, "after": 0, "delta": -7}],
        "net": [],
        "unmatched": unmatched or [],
        "completeness": "needs_review",
        "failure_reason": "测试原因",
    }


def _snap(phase):
    return {
        "task_id": "t1",
        "phase": phase,
        "materials": {"蜂窝": {"material_id": "蜂窝", "quantity": 130, "stack_count": 1}},
        "completeness": "complete",
        "observation_ids": ["a", "b"],
        "ignored_stack_count": 2,
        "failure_reason": "",
        "resolution_notes": [],
    }


def test_build_html_contains_key_sections() -> None:
    html = report.build_html(
        "t1",
        _result(
            [
                {
                    "material_id": "黑晶琉璃",
                    "present_in": "before",
                    "quantity": 69574,
                    "reason": "识别退化",
                    "severity": "high",
                }
            ]
        ),
        _snap("before"),
        _snap("after"),
        "2026-01-01 00:00:00",
    )
    assert "<!DOCTYPE html>" in html
    assert "材料库存差值报告" in html
    assert "t1" in html
    assert "无法比较" in html
    assert "sev-high" in html
    assert "69,574" in html
    assert "两轮快照" in html
    assert "<script" not in html


def test_jump_row_is_flagged_in_diff_table() -> None:
    """数量突变项在增减表里整行标黄并附原因。"""
    result = _result()
    result["increased"] = [
        {
            "material_id": "睡铃",
            "before": 22818,
            "after": 77838,
            "delta": 55020,
            "status": "needs_review",
            "reason": "数量突变：22818 -> 77838（放大 3.4 倍），疑似末位误读，待人工复核",
        }
    ]
    html = report.build_html(
        "t1", result, _snap("before"), _snap("after"), "now"
    )
    assert 'class="jump"' in html
    assert "突变待核" in html
    assert "3.4 倍" in html
    assert "&lt;" not in html or "数量突变" in html  # 原因正常渲染


def test_build_html_escapes_material_name() -> None:
    """材料名含尖括号时被转义，不破坏 HTML 结构。"""
    html = report.build_html(
        "t1",
        _result(
            [
                {
                    "material_id": "<img src=x>",
                    "present_in": "after",
                    "quantity": 50,
                    "reason": "<script>",
                    "severity": "medium",
                }
            ]
        ),
        _snap("before"),
        _snap("after"),
        "now",
    )
    assert "&lt;img src=x&gt;" in html
    assert "<img src=x>" not in html
    assert "&lt;script&gt;" in html
    assert "<script>" not in html


def test_unmatched_sorted_by_severity_then_quantity() -> None:
    html = report.build_html(
        "t1",
        _result(
            [
                {"material_id": "低", "present_in": "before", "quantity": 1, "reason": "", "severity": "low"},
                {"material_id": "高小", "present_in": "before", "quantity": 100, "reason": "", "severity": "high"},
                {"material_id": "高大", "present_in": "before", "quantity": 9999, "reason": "", "severity": "high"},
            ]
        ),
        _snap("before"),
        _snap("after"),
        "now",
    )
    assert html.index("高大") < html.index("高小") < html.index(">低 ")


def test_build_html_shows_display_alias_with_stable_id() -> None:
    """配置别名时显示「别名（ID）」，增减表与无法比较表都可追溯稳定键。"""
    result = _result(
        [
            {
                "material_id": "wood",
                "present_in": "before",
                "quantity": 5,
                "reason": "",
                "severity": "high",
            }
        ]
    )
    result["increased"] = [
        {"material_id": "wood", "before": 1, "after": 2, "delta": 1}
    ]
    html = report.build_html(
        "t1",
        result,
        _snap("before"),
        _snap("after"),
        "now",
        names={"wood": "木材"},
    )
    assert html.count("木材（wood）") >= 2  # 增减表 + 无法比较表


def test_build_html_no_alias_shows_plain_id() -> None:
    """未配置别名时只显示 ID，不产生空的括号。"""
    html = report.build_html(
        "t1",
        _result(),
        _snap("before"),
        _snap("after"),
        "now",
        names={},
    )
    assert "蜂窝" in html
    assert "（）" not in html


def test_build_html_escapes_alias() -> None:
    """别名含尖括号时被转义。"""
    html = report.build_html(
        "t1",
        _result(),
        _snap("before"),
        _snap("after"),
        "now",
        names={"蜂窝": "<蜂>巢"},
    )
    assert "&lt;蜂&gt;巢（蜂窝）" in html
    assert "<蜂>巢" not in html


def test_generate_report_missing_json_returns_none(tmp_path) -> None:
    assert report.generate_report("t1", str(tmp_path)) is None


def test_generate_report_writes_html(tmp_path) -> None:
    directory = _analysis(tmp_path, _result(), _snap("before"), _snap("after"))
    path = report.generate_report("t1", directory)
    assert path is not None and os.path.isfile(path)
    assert "材料库存差值报告" in open(path, encoding="utf-8").read()


def test_build_html_marks_user_corrected_material_and_keeps_raw() -> None:
    """最终值带用户修正来源，同时保留原始识别汇总提示。"""
    final = _result()
    final["increased"] = [
        {"material_id": "wood", "before": 100, "after": 110, "delta": 10}
    ]
    before = _snap("before")
    before["materials"] = {
        "wood": {
            "material_id": "wood",
            "quantity": 110,
            "stack_count": 1,
            "source": "user",
            "original": {"quantity": 100},
        }
    }
    after = _snap("after")
    after["materials"] = {}
    corrections = {
        "applied": [
            {
                "id": "c1",
                "type": "set_material",
                "phase": "before",
                "material_id": "wood",
                "quantity": 110,
                "original": {"quantity": 100},
                "reason": "人工核对",
            }
        ],
        "skipped": [],
        "invalid": [],
    }

    html = report.build_html(
        "t1",
        final,
        before,
        after,
        "now",
        corrections=corrections,
        data_source="report_data",
        raw_comparison=_result(),
    )
    assert "统一 final 数据" in html
    assert "用户修正" in html
    assert "100 → 110" in html
    assert "人工核对" in html
    assert "原始识别保留" in html


def test_generate_report_prefers_report_data_final(tmp_path) -> None:
    """report.html 优先显示 report_data.json 的 final，而非原始 comparison。"""
    directory = _analysis(tmp_path, _result(), _snap("before"), _snap("after"))
    final = _result()
    final["increased"] = [
        {"material_id": "蜂窝", "before": 100, "after": 150, "delta": 50}
    ]
    final_before = _snap("before")
    final_before["materials"]["蜂窝"]["source"] = "user"
    final_before["materials"]["蜂窝"]["original"] = {"quantity": 100}
    corrections = {
        "applied": [
            {
                "id": "c1",
                "type": "set_material",
                "phase": "before",
                "material_id": "蜂窝",
                "quantity": 150,
                "original": {"quantity": 100},
                "reason": "用户改数",
            }
        ],
        "skipped": [],
        "invalid": [],
    }
    _write_report_data(
        directory, final, final_before, _snap("after"), corrections, _result()
    )

    path = report.generate_report("t1", directory)
    assert path is not None
    text = open(path, encoding="utf-8").read()
    assert "统一 final 数据" in text
    assert "用户修正" in text
    assert "100 → 150" in text
    assert "+50" in text
    assert "用户改数" in text


def test_generate_report_falls_back_when_report_data_corrupt(tmp_path) -> None:
    """report_data.json 损坏时回退三份原始 JSON，不中断报告生成。"""
    directory = _analysis(tmp_path, _result(), _snap("before"), _snap("after"))
    with open(os.path.join(directory, "report_data.json"), "w", encoding="utf-8") as fh:
        fh.write("{broken")

    path = report.generate_report("t1", directory)
    assert path is not None
    text = open(path, encoding="utf-8").read()
    assert "原始 JSON" in text
    assert "材料库存差值报告" in text


def test_main_missing_task_returns_2(monkeypatch) -> None:
    monkeypatch.setattr(report.task, "read_current_task_id", lambda: None)
    assert report.main([]) == 2
