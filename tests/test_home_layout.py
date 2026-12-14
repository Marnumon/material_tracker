"""主页布局纯逻辑测试：任务名映射移除、描述列宽与横向滚动条自适应。"""

from __future__ import annotations

import desktop


def test_home_button_vertical_padding() -> None:
    assert desktop.HOME_BUTTON_PAD_Y == 8


def test_description_column_width_empty_has_base_width() -> None:
    # 描述全空也给出基础宽度，保证最小窗口下仍有横向滑动量。
    assert desktop.description_column_width([]) == desktop.DESC_MIN_WIDTH
    assert desktop.description_column_width(["", ""]) == desktop.DESC_MIN_WIDTH


def test_description_column_width_grows_with_long_text() -> None:
    short = desktop.description_column_width(["短"])
    long_ascii = desktop.description_column_width(["a" * 100])
    long_cjk = desktop.description_column_width(["描" * 60])
    assert long_ascii > short
    # 中文按双宽字符估算，增长更快。
    assert long_cjk >= long_ascii
    # 但有上限，不会无限增长。
    assert long_ascii <= desktop.DESC_MAX_WIDTH
    assert long_cjk <= desktop.DESC_MAX_WIDTH


def test_description_column_width_capped() -> None:
    assert desktop.description_column_width(["x" * 10000]) == desktop.DESC_MAX_WIDTH


def test_needs_horizontal_scrollbar() -> None:
    # 表格总宽 > 可视宽度才显示；窗口够大则隐藏。
    assert desktop.needs_horizontal_scrollbar(900, 800) is True
    assert desktop.needs_horizontal_scrollbar(800, 800) is False
    assert desktop.needs_horizontal_scrollbar(700, 900) is False


def test_task_name_is_raw_id_in_build_rows(tmp_path, monkeypatch) -> None:
    """任务名直接用原始 task_id，不再映射成可读时间/别名。"""
    from inventory import task

    monkeypatch.setattr(task, "TASKS_DIR", str(tmp_path))
    (tmp_path / "20261213_133312").mkdir()
    rows = desktop.build_task_rows(
        str(tmp_path),
        summaries=[{"task_id": "20261213_133312"}],
        notes={},
        state_loader=lambda _tid: None,
        has_frames=lambda _tid, _phase: False,
    )
    assert rows[0]["name"] == "20261213_133312"
