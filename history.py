"""历史任务汇总与跨任务趋势页。

读取 data/tasks/<task_id>/analysis/ 下的分析结果：
- 优先使用 report_data.json 的 final（包含用户修正后的最终数据）；
- 没有 report_data.json 时回退原始 before/after/comparison JSON；
- 缺少分析结果的目录直接跳过，不改动任何原始证据。

产出 data/history/ 下的 history_data.json 与自包含 report.html。
"""

from __future__ import annotations

import argparse
import html
import os
import sys
from datetime import datetime
from typing import Any

from inventory import display_names, excluded_materials, task
from models.schema import SCHEMA_VERSION
from modules import storage

HISTORY_KIND = "history"
DEFAULT_TASKS_DIR = task.TASKS_DIR
DEFAULT_OUTPUT_DIR = os.path.join("data", "history")
HISTORY_DATA_FILENAME = "history_data.json"
HISTORY_HTML_FILENAME = "report.html"


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return default


def _payload(path: str) -> dict[str, Any] | None:
    data = storage.load_json(path)
    if not isinstance(data, dict):
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


def _material_quantities(payload: dict[str, Any]) -> dict[str, int]:
    """汇总快照数量；展示层排除名单内的材料不计入，原始 JSON 不改。"""
    result: dict[str, int] = {}
    raw = payload.get("materials", {})
    if not isinstance(raw, dict):
        return result
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        material_id = str(value.get("material_id") or key)
        if excluded_materials.is_excluded(material_id):
            continue
        result[material_id] = _int(value.get("quantity", 0))
    return result


def _sum_quantities(materials: dict[str, int]) -> int:
    return sum(materials.values())


def _file_timestamp(path: str) -> str:
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return ""


def _read_analysis(
    analysis_dir: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, dict[str, Any] | None] | None:
    """读取一份分析结果，返回 before/after/comparison、来源与 report_data。"""
    report_payload = _payload(os.path.join(analysis_dir, "report_data.json"))
    if isinstance(report_payload, dict) and isinstance(report_payload.get("final"), dict):
        final = report_payload["final"]
        before = final.get("before")
        after = final.get("after")
        comparison = final.get("comparison")
        if all(isinstance(item, dict) for item in (before, after, comparison)):
            return before, after, comparison, "report_data", report_payload

    before = _payload(os.path.join(analysis_dir, "before_snapshot.json"))
    after = _payload(os.path.join(analysis_dir, "after_snapshot.json"))
    comparison = _payload(os.path.join(analysis_dir, "comparison.json"))
    if all(isinstance(item, dict) for item in (before, after, comparison)):
        return before, after, comparison, "raw", None
    return None


def _summarize_task(task_id: str, analysis_dir: str) -> dict[str, Any] | None:
    loaded = _read_analysis(analysis_dir)
    if loaded is None:
        return None
    before, after, comparison, source, report_payload = loaded

    before_materials = _material_quantities(before)
    after_materials = _material_quantities(after)
    before_total = _sum_quantities(before_materials)
    after_total = _sum_quantities(after_materials)

    corrections = report_payload.get("corrections", {}) if report_payload else {}
    applied = corrections.get("applied", []) if isinstance(corrections, dict) else []
    correction_count = len(applied) if isinstance(applied, list) else 0

    comparison_path = os.path.join(analysis_dir, "comparison.json")
    generated_at = ""
    if report_payload and isinstance(report_payload.get("generated_at"), str):
        generated_at = report_payload["generated_at"]
    if not generated_at:
        generated_at = _file_timestamp(comparison_path)
    if not generated_at:
        generated_at = _file_timestamp(analysis_dir)

    report_path = os.path.join(analysis_dir, "report.html")
    increased = excluded_materials.filter_rows(comparison.get("increased", []) or [])
    decreased = excluded_materials.filter_rows(comparison.get("decreased", []) or [])
    unmatched = excluded_materials.filter_rows(comparison.get("unmatched", []) or [])
    return {
        "task_id": task_id,
        "generated_at": generated_at,
        "source": source,
        "analysis_dir": analysis_dir,
        "report_path": report_path if os.path.isfile(report_path) else "",
        "completeness": str(comparison.get("completeness", "unknown")),
        "before_total": before_total,
        "after_total": after_total,
        "net_delta": after_total - before_total,
        "material_count": len(set(before_materials) | set(after_materials)),
        "changed_count": len(increased) + len(decreased),
        "unmatched_count": len(unmatched),
        "correction_count": correction_count,
        "materials": {"before": before_materials, "after": after_materials},
    }


def collect_tasks(tasks_dir: str | None = None) -> list[dict[str, Any]]:
    """扫描任务目录，按 task_id 升序返回可汇总的任务。"""
    root = tasks_dir or DEFAULT_TASKS_DIR
    if not os.path.isdir(root):
        return []
    tasks: list[dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        if not task.is_valid_task_id(name):
            continue
        analysis_dir = os.path.join(root, name, "analysis")
        if not os.path.isdir(analysis_dir):
            continue
        summary = _summarize_task(name, analysis_dir)
        if summary is not None:
            tasks.append(summary)
    return tasks


def collect_materials(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """生成材料跨任务序列；缺失的一侧记为 None，不把缺失当作 0。"""
    rows: dict[str, dict[str, Any]] = {}
    for item in tasks:
        before = item.get("materials", {}).get("before", {})
        after = item.get("materials", {}).get("after", {})
        if not isinstance(before, dict):
            before = {}
        if not isinstance(after, dict):
            after = {}
        for material_id in set(before) | set(after):
            row = rows.setdefault(
                str(material_id), {"material_id": str(material_id), "tasks": {}}
            )
            b = before.get(material_id)
            a = after.get(material_id)
            row["tasks"][item["task_id"]] = {
                "before": b,
                "after": a,
                "delta": a - b if b is not None and a is not None else None,
            }
    result = sorted(
        rows.values(),
        key=lambda row: (-len(row["tasks"]), str(row["material_id"])),
    )
    return result


def _trend_svg(tasks: list[dict[str, Any]]) -> str:
    """用内联 SVG 画净变化折线；不依赖外部 JS。"""
    if not tasks:
        return '<div class="empty">暂无任务数据</div>'
    values = [_int(item.get("net_delta", 0)) for item in tasks]
    width, height, pad = 680, 180, 42
    vmax = max(max(values), 0)
    vmin = min(min(values), 0)
    span = max(vmax - vmin, 1)
    x_min, x_max = pad, width - pad
    y_min, y_max = pad, height - pad

    def point(index: int, value: int) -> tuple[float, float]:
        x = x_min if len(values) == 1 else x_min + (x_max - x_min) * index / (len(values) - 1)
        y = y_min + (vmax - value) / span * (y_max - y_min)
        return x, y

    zero_y = y_min + (vmax - 0) / span * (y_max - y_min)
    points = " ".join(f"{point(i, value)[0]:.1f},{point(i, value)[1]:.1f}" for i, value in enumerate(values))
    dots: list[str] = []
    for index, value in enumerate(values):
        x, y = point(index, value)
        color = "#c0392b" if value > 0 else "#16855b" if value < 0 else "#7f8c8d"
        dots.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}">'
            f"<title>{_e(tasks[index]['task_id'])}: {value:+d}</title></circle>"
        )
    first_label = _e(tasks[0]["task_id"])
    last_label = _e(tasks[-1]["task_id"])
    return f"""
<svg class="trend" viewBox="0 0 {width} {height}" role="img" aria-label="任务净变化趋势">
  <line x1="{x_min}" y1="{zero_y:.1f}" x2="{x_max}" y2="{zero_y:.1f}" stroke="#dfe6e9" stroke-width="1"/>
  <polyline points="{points}" fill="none" stroke="#34495e" stroke-width="2"/>
  {''.join(dots)}
  <text x="{x_min}" y="{height - 10}" font-size="11" fill="#7f8c8d">{first_label}</text>
  <text x="{x_max}" y="{height - 10}" font-size="11" fill="#7f8c8d" text-anchor="end">{last_label}</text>
</svg>"""


def _delta_html(value: int | None) -> str:
    if value is None:
        return '<span class="muted">缺失</span>'
    cls = "up" if value > 0 else "down" if value < 0 else "flat"
    sign = "+" if value > 0 else ""
    return f'<span class="{cls}">{sign}{value}</span>'


def build_html(
    tasks: list[dict[str, Any]],
    materials: list[dict[str, Any]],
    generated_at: str,
    names: dict[str, str] | None = None,
    output_dir: str = ".",
) -> str:
    """生成自包含历史页；tasks 按时间升序传入。"""
    tasks = list(tasks)
    names = names or {}
    latest = tasks[-1]["net_delta"] if tasks else 0
    total_delta = sum(_int(item.get("net_delta", 0)) for item in tasks)
    incomplete = sum(1 for item in tasks if item.get("completeness") != "complete")

    task_rows: list[str] = []
    for item in reversed(tasks):
        report_path = item.get("report_path", "")
        if report_path:
            href = os.path.relpath(
                os.path.abspath(report_path), os.path.abspath(output_dir)
            ).replace(os.sep, "/")
            report_cell = f'<a href="{_e(href)}">打开报告</a>'
        else:
            report_cell = '<span class="muted">无报告</span>'
        source = "已修正" if item.get("source") == "report_data" else "原始"
        task_rows.append(
            "<tr>"
            f"<td>{_e(item['task_id'])}</td>"
            f"<td class='num'>{_e(item['generated_at'])}</td>"
            f"<td class='num'>{_int(item.get('before_total'))}</td>"
            f"<td class='num'>{_int(item.get('after_total'))}</td>"
            f"<td class='num'>{_delta_html(_int(item.get('net_delta')))}</td>"
            f"<td class='num'>{_int(item.get('changed_count'))}</td>"
            f"<td class='num'>{_int(item.get('unmatched_count'))}</td>"
            f"<td class='num'>{_int(item.get('correction_count'))}</td>"
            f"<td>{_e(item.get('completeness', 'unknown'))} · {source}</td>"
            f"<td>{report_cell}</td>"
            "</tr>"
        )

    task_ids = [item["task_id"] for item in tasks]
    material_rows: list[str] = []
    for row in materials:
        material_id = row["material_id"]
        label = display_names.display_with_id(material_id, names)
        cells: list[str] = []
        for task_id in task_ids:
            value = row["tasks"].get(task_id)
            if value is None:
                cells.append("<td class='num muted'>—</td>")
                continue
            before = value.get("before")
            after = value.get("after")
            before_text = "缺失" if before is None else str(before)
            after_text = "缺失" if after is None else str(after)
            cells.append(
                f"<td class='num'>{_e(before_text)} → {_e(after_text)} "
                f"{_delta_html(value.get('delta'))}</td>"
            )
        material_rows.append(
            "<tr>"
            f"<td>{_e(label)}</td>"
            + "".join(cells)
            + "</tr>"
        )

    task_header = "".join(f"<th>{_e(item)}</th>" for item in task_ids)
    empty_table = '<tr><td colspan="10" class="muted">暂无可汇总的任务</td></tr>'
    material_colspan = max(1, len(task_ids) + 1)
    empty_material = (
        f'<tr><td colspan="{material_colspan}" class="muted">暂无材料记录</td></tr>'
    )
    css = """
body{margin:0;background:#f5f7fa;color:#2c3e50;font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1100px;margin:28px auto;padding:0 18px}
.card{background:#fff;border:1px solid #e8edf2;border-radius:10px;padding:18px 20px;margin-bottom:16px}
h1{font-size:22px;margin:0 0 6px}h2{font-size:17px;margin:0 0 12px}
.sub,.muted{color:#7f8c8d}.metrics{display:flex;gap:12px;flex-wrap:wrap;margin-top:14px}
.metric{background:#f8fafc;border:1px solid #eef2f6;border-radius:8px;padding:10px 14px;min-width:120px}
.metric b{display:block;font-size:20px;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{padding:8px 10px;border-bottom:1px solid #edf1f5;text-align:left;vertical-align:top}
th{background:#f8fafc;color:#576574;font-weight:600;white-space:nowrap}.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
a{color:#2471a3;text-decoration:none}a:hover{text-decoration:underline}
.up{color:#c0392b;font-weight:600}.down{color:#16855b;font-weight:600}.flat{color:#7f8c8d}
.trend{width:100%;height:auto;display:block}.empty{padding:28px;text-align:center;color:#7f8c8d}
.footer{color:#95a5a6;font-size:12px;text-align:center;padding:10px 0 24px}
"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>历史任务与趋势</title>
<style>{css}</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>历史任务与趋势</h1>
    <div class="sub">生成于 {_e(generated_at)} · 只读汇总，不修改任何原始截图或分析证据</div>
    <div class="metrics">
      <div class="metric">任务数<b>{len(tasks)}</b></div>
      <div class="metric">最近一次净变化<b>{_delta_html(latest)}</b></div>
      <div class="metric">累计净变化<b>{_delta_html(total_delta)}</b></div>
      <div class="metric">非完整任务<b>{incomplete}</b></div>
    </div>
  </div>
  <div class="card">
    <h2>库存净变化趋势</h2>
    {_trend_svg(tasks)}
  </div>
  <div class="card">
    <h2>任务列表</h2>
    <table>
      <thead><tr><th>任务</th><th>时间</th><th>BEFORE 总量</th><th>AFTER 总量</th><th>净变化</th><th>变化材料</th><th>无法比较</th><th>用户修正</th><th>状态</th><th>报告</th></tr></thead>
      <tbody>{''.join(task_rows) or empty_table}</tbody>
    </table>
  </div>
  <div class="card">
    <h2>材料跨任务序列</h2>
    <table>
      <thead><tr><th>材料</th>{task_header}</tr></thead>
      <tbody>{''.join(material_rows) or empty_material}</tbody>
    </table>
  </div>
  <div class="footer">数据源：report_data.json（优先）或 before/after/comparison.json；红色为增加，绿色为减少。</div>
</div>
</body>
</html>"""


def generate_history(
    tasks_dir: str | None = None,
    output_dir: str | None = None,
    names_path: str | None = None,
) -> str | None:
    """生成历史数据与 HTML，返回 HTML 路径；失败返回 None。"""
    root = tasks_dir or DEFAULT_TASKS_DIR
    target_dir = output_dir or DEFAULT_OUTPUT_DIR
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tasks = collect_tasks(root)
    materials = collect_materials(tasks)
    names = display_names.load(names_path)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": HISTORY_KIND,
        "payload": {
            "generated_at": generated_at,
            "tasks": tasks,
            "materials": materials,
        },
    }
    os.makedirs(target_dir, exist_ok=True)
    data_path = os.path.join(target_dir, HISTORY_DATA_FILENAME)
    if not storage.save_raw(payload, data_path):
        return None

    document = build_html(
        tasks,
        materials,
        generated_at,
        names=names,
        output_dir=target_dir,
    )
    path = os.path.join(target_dir, HISTORY_HTML_FILENAME)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(document)
    except OSError as exc:
        print(f"[history] 写入失败：{path}（{exc}）")
        return None
    return path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成历史任务与趋势页")
    parser.add_argument("--tasks-dir", default=DEFAULT_TASKS_DIR, help="任务根目录")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="历史页输出目录")
    parser.add_argument("--names", default=None, help="覆盖材料显示名字典路径")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    path = generate_history(args.tasks_dir, args.output_dir, args.names)
    if path is None:
        print("[history] 生成失败，请检查输出目录权限")
        return 1
    print(f"[history] 已生成历史页：{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
