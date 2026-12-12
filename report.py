"""把 analyze.py 的结果转成可直接阅读的 HTML 报告。

用法（从项目根目录运行）：
    python report.py                            # 报告当前任务
    python report.py --task-id 20261212_163000  # 指定任务
    python report.py --task-id X --output DIR   # 自定义输出目录

优先读取 data/tasks/<task_id>/analysis/report_data.json 的 final 数据；
若该文件缺失或损坏，回退到三个原始 JSON。生成自包含 report.html：
内联 CSS、无外部依赖、离线可看。只读 JSON，不修改分析结果。

展示重点：
- 最终展示使用 report_data.json 的 final 数据，原始识别结果仍保留在页面里；
  用户修正项会标注来源，修正记录单独列出，可追溯原始值。
- 无法比较的材料（需人工复核）是最强视觉焦点，按 high/medium/low 分级；
  这些项没有被当成 0，不计入增减。
- 增加/减少用数字色区分（增加红、减少绿，符合中文阅读习惯）。
- 快照完整性与消解说明提供可审计上下文。
"""

from __future__ import annotations

import argparse
import html
import os
import sys
from typing import Any

from inventory import display_names, task
from modules import storage

SEVERITY_LABEL = {"high": "高", "medium": "中", "low": "低"}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
COMPLETENESS_LABEL = {
    "complete": "完整",
    "needs_review": "待复核",
    "incomplete": "不完整",
}

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 32px 20px 64px;
  font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  color: #1f2733; background: #f5f6f8; line-height: 1.6;
}
.wrap { max-width: 1080px; margin: 0 auto; }
h1 { font-size: 24px; margin: 0 0 4px; font-weight: 600; }
h2 { font-size: 17px; margin: 0 0 14px; font-weight: 600; }
.sub { color: #6b7280; font-size: 13px; margin: 0 0 24px; }
.card {
  background: #fff; border: 1px solid #e5e7eb; border-radius: 12px;
  padding: 20px 22px; margin-bottom: 18px;
}
.badge {
  display: inline-block; padding: 2px 9px; border-radius: 999px;
  font-size: 12px; font-weight: 600; margin-right: 8px;
}
.badge.complete { background: #e6f4ea; color: #137333; }
.badge.needs_review { background: #fef3e0; color: #a86400; }
.badge.incomplete { background: #fdecea; color: #b3261e; }
.badge.high { background: #fdecea; color: #b3261e; }
.badge.medium { background: #fef3e0; color: #a86400; }
.badge.low { background: #eef0f3; color: #5f6368; }
.badge.user { background: #e8f0fe; color: #1967d2; }
.badge.machine { background: #eef0f3; color: #5f6368; }
.badge.final { background: #e6f4ea; color: #137333; }
.origins { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.metrics { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
.metric {
  background: #fff; border: 1px solid #e5e7eb; border-radius: 12px;
  padding: 16px 18px;
}
.metric .label { color: #6b7280; font-size: 13px; }
.metric .value { font-size: 30px; font-weight: 600; margin-top: 4px; }
.metric.alert { border-color: #f3b8b3; background: #fff7f6; }
.metric.alert .value { color: #b3261e; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid #eef0f3; }
th { color: #6b7280; font-weight: 500; font-size: 13px; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
tr.sev-high td:first-child { border-left: 4px solid #d93025; }
tr.sev-medium td:first-child { border-left: 4px solid #e5a100; }
tr.sev-low td:first-child { border-left: 4px solid #c4c7c5; }
tr.jump td:first-child { border-left: 4px solid #e5a100; background: #fffdf5; }
.jump-reason { color: #a86400; font-size: 12px; margin-top: 3px; }
tr:last-child td { border-bottom: none; }
.up { color: #b3261e; font-weight: 600; }
.down { color: #137333; font-weight: 600; }
.reason { color: #6b7280; font-size: 12px; }
.note {
  background: #fef3e0; color: #7a4b00; border-radius: 8px;
  padding: 10px 14px; font-size: 13px; margin-bottom: 14px;
}
.snaps { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
.snap h3 { margin: 0 0 10px; font-size: 15px; font-weight: 600; }
.snap .row { display: flex; justify-content: space-between; padding: 5px 0; font-size: 14px; }
.snap .row span:first-child { color: #6b7280; }
.snap .fail { color: #b3261e; font-size: 12px; margin-top: 10px; }
.snap .res { color: #6b7280; font-size: 12px; margin-top: 8px; }
.empty { color: #9aa0a6; font-size: 13px; padding: 8px 0; }
.footer { color: #9aa0a6; font-size: 12px; text-align: center; margin-top: 28px; }
@media (max-width: 720px) {
  .metrics { grid-template-columns: repeat(2, 1fr); }
  .snaps { grid-template-columns: 1fr; }
}
"""


def _e(value: Any) -> str:
    """HTML 转义，避免材料名/原因里的特殊字符破坏结构。"""
    return html.escape(str(value))


def _fmt(value: int) -> str:
    return f"{int(value):,}"


def _completeness_badge(value: str) -> str:
    key = value if value in COMPLETENESS_LABEL else "incomplete"
    return (
        f'<span class="badge {key}">{_e(COMPLETENESS_LABEL[key])}</span>'
    )


def _source_badge(source: str) -> str:
    key = "user" if source == "user" else "machine"
    label = "用户修正" if key == "user" else "机器识别"
    return f'<span class="badge {key}">{label}</span>'


def _data_source_badge(data_source: str) -> str:
    if data_source == "report_data":
        return '<span class="badge final">统一 final 数据</span>'
    return '<span class="badge machine">原始 JSON</span>'


def _material_sources(
    before: dict[str, Any],
    after: dict[str, Any],
    applied: list[dict[str, Any]] | None,
) -> dict[str, str]:
    """标记材料最终值是否来自用户修正；原始快照不带 source 时视为机器识别。"""
    sources: dict[str, str] = {}
    for snap in (before, after):
        materials = snap.get("materials", {})
        if not isinstance(materials, dict):
            continue
        for material_id, value in materials.items():
            if isinstance(value, dict) and value.get("source") == "user":
                sources[str(material_id)] = "user"
    for item in applied or []:
        if not isinstance(item, dict):
            continue
        material_id = item.get("material_id")
        if material_id:
            sources[str(material_id)] = "user"
    return sources


def _raw_comparison_note(
    raw: dict[str, Any] | None,
    final: dict[str, Any],
) -> str:
    """原始识别证据保留提示；无修正时 raw 与 final 相同，不显示。"""
    if not isinstance(raw, dict) or not raw or raw == final:
        return ""
    increased = len(raw.get("increased", []))
    decreased = len(raw.get("decreased", []))
    unmatched = len(raw.get("unmatched", []))
    return (
        '<div class="note">原始识别保留：增加 '
        f"{increased} / 减少 {decreased} / 无法比较 {unmatched}"
        "；下方差值表展示的是用户修正后的最终结果。</div>"
    )


def _metrics_html(result: dict[str, Any]) -> str:
    increased = len(result.get("increased", []))
    decreased = len(result.get("decreased", []))
    net = len(result.get("net", []))
    unmatched = result.get("unmatched", [])
    high_count = sum(1 for u in unmatched if u.get("severity") == "high")
    alert = " alert" if high_count else ""
    return f"""
    <div class="metrics">
      <div class="metric"><div class="label">增加</div><div class="value up">+{increased}</div></div>
      <div class="metric"><div class="label">减少</div><div class="value down">-{decreased}</div></div>
      <div class="metric"><div class="label">净变化</div><div class="value">{net}</div></div>
      <div class="metric{alert}"><div class="label">无法比较（需复核）</div><div class="value">{len(unmatched)}</div></div>
    </div>
    """


def _unmatched_html(
    result: dict[str, Any],
    sources: dict[str, str] | None = None,
    names: dict[str, str] | None = None,
) -> str:
    items = list(result.get("unmatched", []))
    items.sort(
        key=lambda u: (
            SEVERITY_ORDER.get(u.get("severity", "low"), 9),
            -int(u.get("quantity", 0)),
        )
    )
    if not items:
        return """
        <div class="card">
          <h2>无法比较 <span class="sub" style="display:inline">· 需人工复核，未计入增减</span></h2>
          <div class="empty">无。所有材料都能可靠比较。</div>
        </div>
        """
    rows = []
    for item in items:
        severity = item.get("severity", "low")
        if severity not in SEVERITY_LABEL:
            severity = "low"
        side = "BEFORE" if item.get("present_in") == "before" else "AFTER"
        material_id = str(item.get("material_id", ""))
        source = (sources or {}).get(material_id, "machine")
        rows.append(
            f'<tr class="sev-{severity}">'
            f'<td><span class="badge {severity}">{SEVERITY_LABEL[severity]}</span></td>'
            f"<td>{_e(display_names.display_with_id(material_id, names))} {_source_badge(source)}</td>"
            f"<td>仅 {side}</td>"
            f"<td class='num'>{_fmt(item.get('quantity', 0))}</td>"
            f"<td class='reason'>{_e(item.get('reason', ''))}</td>"
            "</tr>"
        )
    return f"""
    <div class="card">
      <h2>无法比较 <span class="sub" style="display:inline">· 需人工复核，未计入增减</span></h2>
      <div class="note">这些材料只在一轮快照中出现，且该轮快照含待复核项。
        它们的「消失」可能是识别退化而非真实归零，因此没有被当作 0，也未计入增减。</div>
      <table>
        <thead><tr><th>级别</th><th>材料</th><th>所在侧</th><th class="num">数量</th><th>说明</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
    """


def _diff_table(
    items: list[dict[str, Any]],
    label: str,
    up: bool,
    sources: dict[str, str] | None = None,
    names: dict[str, str] | None = None,
) -> str:
    if not items:
        return (
            f'<h2>{label}</h2><div class="empty">无</div>'
        )
    rows = []
    for item in items:
        delta = int(item.get("delta", 0))
        cls = "up" if up else "down"
        sign = "+" if up else ""
        reason = item.get("reason", "")
        # 数量突变（疑似 OCR 误读）的行整行标黄，并附原因，避免被当成真实变化采信。
        row_cls = ' class="jump"' if reason else ""
        flag = ' <span class="badge needs_review">突变待核</span>' if reason else ""
        reason_cell = (
            f'<div class="jump-reason">⚠ {_e(reason)}</div>' if reason else ""
        )
        material_id = str(item.get("material_id", ""))
        source = (sources or {}).get(material_id, "machine")
        rows.append(
            f"<tr{row_cls}><td>{_e(display_names.display_with_id(material_id, names))} {_source_badge(source)}{flag}{reason_cell}</td>"
            f"<td class='num'>{_fmt(item.get('before', 0))}</td>"
            f"<td class='num'>{_fmt(item.get('after', 0))}</td>"
            f"<td class='num {cls}'>{sign}{_fmt(delta)}</td></tr>"
        )
    return f"""
    <h2>{label} <span class="sub" style="display:inline">· {len(items)} 项</span></h2>
    <table>
      <thead><tr><th>材料</th><th class="num">BEFORE</th><th class="num">AFTER</th><th class="num">变化</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
    """


def _corrections_html(
    corrections: dict[str, Any] | None,
    names: dict[str, str] | None = None,
) -> str:
    """单独列出用户修正、跳过项与无效项，保证最终展示可追溯。"""
    data = corrections or {}
    applied = data.get("applied", []) or []
    skipped = data.get("skipped", []) or []
    invalid = data.get("invalid", []) or []
    if not any((applied, skipped, invalid)):
        return """
        <div class="card">
          <h2>修正记录</h2>
          <div class="empty">无用户修正；当前展示值全部来自机器识别。</div>
        </div>
        """

    rows: list[str] = []
    for item in applied:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type", ""))
        phase = str(item.get("phase", ""))
        material_id = str(item.get("material_id", ""))
        material_label = display_names.display_with_id(material_id, names)
        if kind == "set_material":
            original = item.get("original")
            if isinstance(original, dict) and original.get("quantity") is not None:
                original_text = _fmt(original.get("quantity", 0))
            else:
                original_text = "未识别"
            detail = (
                f"阶段 {phase} · {material_label}："
                f"{original_text} → {_fmt(item.get('quantity', 0))}"
            )
        elif kind == "remove_material":
            detail = f"阶段 {phase} · {material_label}：已删除"
        else:
            detail = f"阶段 {phase} · {material_label}：{kind}"
        rows.append(
            f"<tr><td>{_source_badge('user')}</td><td>{_e(detail)}</td>"
            f'<td class="reason">{_e(item.get("reason", ""))}</td></tr>'
        )

    for item in skipped:
        if not isinstance(item, dict):
            continue
        detail = (
            f"阶段 {item.get('phase', '')} · {item.get('material_id', '')}："
            "修正未应用"
        )
        rows.append(
            '<tr><td><span class="badge needs_review">已跳过</span></td>'
            f"<td>{_e(detail)}</td>"
            f'<td class="reason">{_e(item.get("reason", ""))}</td></tr>'
        )

    for item in invalid:
        if not isinstance(item, dict):
            continue
        detail = f"第 {item.get('index', '')} 项修正无效"
        rows.append(
            '<tr><td><span class="badge high">无效</span></td>'
            f"<td>{_e(detail)}</td>"
            f'<td class="reason">{_e(item.get("reason", ""))}</td></tr>'
        )

    return f"""
    <div class="card">
      <h2>修正记录 <span class="sub" style="display:inline">· 用户修正只覆盖最终展示，原始识别证据保留</span></h2>
      <table>
        <thead><tr><th>状态</th><th>修正内容</th><th>原因</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
    """


def _snapshots_html(before: dict[str, Any], after: dict[str, Any]) -> str:
    def block(snap: dict[str, Any], title: str) -> str:
        materials = snap.get("materials", {})
        total = sum(
            int(m.get("quantity", 0)) for m in materials.values() if isinstance(m, dict)
        )
        fail = snap.get("failure_reason", "")
        fail_html = (
            f'<div class="fail">未解析：{_e(fail)}</div>' if fail else ""
        )
        notes = snap.get("resolution_notes", []) or []
        notes_html = (
            '<div class="res">已消解残缺观察：<br>'
            + "<br>".join("· " + _e(n) for n in notes[:8])
            + ("<br>…" if len(notes) > 8 else "")
            + "</div>"
            if notes
            else ""
        )
        return f"""
        <div class="snap">
          <h3>{_e(title)} {_completeness_badge(snap.get('completeness', 'incomplete'))}</h3>
          <div class="row"><span>材料种类</span><b>{len(materials)}</b></div>
          <div class="row"><span>材料总量</span><b>{_fmt(total)}</b></div>
          <div class="row"><span>非采集物格</span><b>{snap.get('ignored_stack_count', 0)}</b></div>
          <div class="row"><span>观察数</span><b>{len(snap.get('observation_ids', []))}</b></div>
          {fail_html}{notes_html}
        </div>
        """

    return f"""
    <div class="card">
      <h2>两轮快照</h2>
      <div class="snaps">
        {block(before, 'BEFORE')}
        {block(after, 'AFTER')}
      </div>
    </div>
    """


def build_html(
    task_id: str,
    result: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    generated_at: str,
    *,
    corrections: dict[str, Any] | None = None,
    data_source: str = "raw",
    raw_comparison: dict[str, Any] | None = None,
    names: dict[str, str] | None = None,
) -> str:
    """纯函数：由报告数据 payload 生成完整 HTML 字符串。"""
    fix_data = corrections or {}
    applied = fix_data.get("applied", []) or []
    sources = _material_sources(before, after, applied)
    identity_badge = _source_badge("user" if applied else "machine")
    source_badge = _data_source_badge(data_source)
    footer_source = (
        "report_data.json（final + raw + corrections）"
        if data_source == "report_data"
        else "analysis/before_snapshot.json · after_snapshot.json · comparison.json"
    )
    document = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>库存差值报告 · {_e(task_id)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1 style="margin:0 0 6px;font-size:20px;font-weight:600">材料库存差值报告</h1>
    <div class="sub">任务 {_e(task_id)} · 生成于 {_e(generated_at)}</div>
    <div class="origins">
      数据源 {source_badge}
      识别来源 {identity_badge}
      差值 {_completeness_badge(result.get('completeness', 'incomplete'))}
      BEFORE {_completeness_badge(before.get('completeness', 'incomplete'))}
      AFTER {_completeness_badge(after.get('completeness', 'incomplete'))}
    </div>
  </div>
  {_raw_comparison_note(raw_comparison, result)}
  {_metrics_html(result)}
  {_unmatched_html(result, sources, names)}
  <div class="card">
    {_diff_table(result.get('increased', []), '增加', True, sources, names)}
    <div style="height:14px"></div>
    {_diff_table(result.get('decreased', []), '减少', False, sources, names)}
  </div>
  {_corrections_html(fix_data, names)}
  {_snapshots_html(before, after)}
  <div class="footer">数据源：{_e(footer_source)}</div>
</div>
</body>
</html>"""
    return document


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成可读 HTML 库存差值报告")
    parser.add_argument(
        "--task-id", default=None, help="任务 ID（默认读取 current_task.json）"
    )
    parser.add_argument("--output-dir", default=None, help="覆盖报告输出目录")
    return parser.parse_args(argv)


def resolve_paths(args: argparse.Namespace) -> tuple[str, str]:
    """解析 task_id 与分析目录，失败时抛 ValueError。"""
    task_id = args.task_id or task.read_current_task_id()
    if not task_id:
        raise ValueError("未指定 --task-id，且没有当前任务")
    if not task.is_valid_task_id(task_id):
        raise ValueError(f"非法 --task-id：{task_id!r}")
    analysis_dir = args.output_dir or os.path.join(
        task.task_directory(task_id), "analysis"
    )
    return task_id, analysis_dir


def _load_payload(path: str) -> dict[str, Any] | None:
    """读取 envelope 的 payload；文件缺失或损坏返回 None。"""
    data = storage.load_json(path)
    if not isinstance(data, dict) or "payload" not in data:
        return None
    payload = data["payload"]
    return payload if isinstance(payload, dict) else None


def _load_report_data_payload(path: str) -> dict[str, Any] | None:
    """读取 report_data.json；结构不完整时返回 None，调用方回退原始 JSON。"""
    payload = _load_payload(path)
    if payload is None:
        return None
    final = payload.get("final")
    if not isinstance(final, dict):
        return None
    result = final.get("comparison")
    before = final.get("before")
    after = final.get("after")
    if not all(isinstance(item, dict) for item in (result, before, after)):
        return None
    return payload


def generate_report(task_id: str, analysis_dir: str) -> str | None:
    """生成报告，返回 HTML 路径；无可用数据时返回 None。"""
    report_payload = _load_report_data_payload(
        os.path.join(analysis_dir, "report_data.json")
    )
    if report_payload is not None:
        final = report_payload["final"]
        result = final["comparison"]
        before = final["before"]
        after = final["after"]
        corrections = report_payload.get("corrections")
        if not isinstance(corrections, dict):
            corrections = None
        raw = report_payload.get("raw")
        raw_comparison = raw.get("comparison") if isinstance(raw, dict) else None
        data_source = "report_data"
    else:
        result = _load_payload(os.path.join(analysis_dir, "comparison.json"))
        before = _load_payload(os.path.join(analysis_dir, "before_snapshot.json"))
        after = _load_payload(os.path.join(analysis_dir, "after_snapshot.json"))
        corrections = None
        raw_comparison = None
        data_source = "raw"
        if result is None or before is None or after is None:
            return None

    from datetime import datetime

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    names = display_names.load()
    document = build_html(
        task_id,
        result,
        before,
        after,
        generated_at,
        corrections=corrections,
        data_source=data_source,
        raw_comparison=raw_comparison,
        names=names,
    )
    path = os.path.join(analysis_dir, "report.html")
    try:
        os.makedirs(analysis_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(document)
    except OSError as exc:
        print(f"[report] 写入失败：{path}（{exc}）")
        return None
    return path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        task_id, analysis_dir = resolve_paths(args)
    except ValueError as exc:
        print(f"[report] 参数错误：{exc}")
        return 2

    path = generate_report(task_id, analysis_dir)
    if path is None:
        print(
            f"[report] 无法生成：{analysis_dir} 下缺少可用报告数据"
            "（report_data.json 或 comparison/before/after JSON），"
            "或目录不可写。请先运行 analyze.py。"
        )
        return 1
    print(f"[report] 已生成：{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
