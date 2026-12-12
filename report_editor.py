"""可编辑报告页：本地服务 + 自包含编辑页面。

用法（从项目根目录运行）：
    python edit_report.py                       # 编辑当前任务的报告
    python edit_report.py --task-id X           # 指定任务
    python edit_report.py --port 8765           # 指定端口
    python edit_report.py --no-browser          # 不自动打开浏览器

数据流：
    report_data.json（raw + final）
      → 编辑页展示 final，用户改数量/材料/增删
      → 提交「期望的最终快照」
      → 与 raw 求差生成 corrections
      → corrections.json（校验后落盘）
      → 重建 report_data.json 和 report.html

原则：
- 只改 corrections.json 及其派生产物；原始快照/差值 JSON 与截图一律不动。
- 修正只覆盖最终展示与差值结果，原始识别证据保留在 raw 里可追溯。
- 服务只绑定 127.0.0.1，页面无外部脚本/样式依赖。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import report
import report_data
from inventory import corrections, display_names, task
from modules import storage

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 1024 * 1024

_JS = r"""
(function () {
  var data = JSON.parse(document.getElementById('editor-data').textContent);
  var state = {
    before: Object.keys(data.final.before.materials || {}).map(function (id) {
      var m = data.final.before.materials[id];
      return {material_id: id, quantity: m.quantity, stack_count: m.stack_count, source: m.source || 'machine'};
    }),
    after: Object.keys(data.final.after.materials || {}).map(function (id) {
      var m = data.final.after.materials[id];
      return {material_id: id, quantity: m.quantity, stack_count: m.stack_count, source: m.source || 'machine'};
    })
  };

  function badge(row) {
    return row.source === 'user'
      ? '<span class="badge user">用户修正</span>'
      : '<span class="badge machine">机器识别</span>';
  }

  function render(phase) {
    var tbody = document.getElementById('rows-' + phase);
    tbody.innerHTML = '';
    if (!state[phase].length) {
      var empty = document.createElement('tr');
      empty.innerHTML = '<td colspan="5" class="empty">该轮无材料</td>';
      tbody.appendChild(empty);
    }
    state[phase].forEach(function (row, index) {
      var tr = document.createElement('tr');
      tr.innerHTML =
        '<td><input class="txt mid" data-index="' + index + '" value="' + esc(row.material_id) + '"></td>' +
        '<td><input class="num qty" type="number" min="0" step="1" data-index="' + index + '" value="' + row.quantity + '"></td>' +
        '<td><input class="num stack" type="number" min="0" step="1" data-index="' + index + '" value="' + row.stack_count + '"></td>' +
        '<td>' + badge(row) + '</td>' +
        '<td><button class="ghost danger" data-action="delete" data-index="' + index + '">删除</button></td>';
      tbody.appendChild(tr);
    });
    bindRows(phase);
  }

  function esc(value) {
    return String(value).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function bindRows(phase) {
    var root = document.getElementById('rows-' + phase);
    root.querySelectorAll('input.mid').forEach(function (el) {
      el.addEventListener('change', function () {
        state[phase][Number(el.dataset.index)].material_id = el.value.trim();
      });
    });
    root.querySelectorAll('input.qty').forEach(function (el) {
      el.addEventListener('change', function () {
        state[phase][Number(el.dataset.index)].quantity = el.value;
      });
    });
    root.querySelectorAll('input.stack').forEach(function (el) {
      el.addEventListener('change', function () {
        state[phase][Number(el.dataset.index)].stack_count = el.value;
      });
    });
    root.querySelectorAll('button[data-action="delete"]').forEach(function (el) {
      el.addEventListener('click', function () {
        state[phase].splice(Number(el.dataset.index), 1);
        render(phase);
      });
    });
  }

  function desired(phase) {
    var out = {};
    for (var i = 0; i < state[phase].length; i++) {
      var row = state[phase][i];
      if (!row.material_id) { return {error: phase + ' 第 ' + (i + 1) + ' 行材料 ID 不能为空'}; }
      if (out[row.material_id]) { return {error: '材料 ID 重复：' + row.material_id}; }
      out[row.material_id] = {quantity: row.quantity, stack_count: row.stack_count};
    }
    return {materials: out};
  }

  function setStatus(text, ok) {
    var el = document.getElementById('status');
    el.textContent = text;
    el.className = ok ? 'status ok' : 'status error';
  }

  function describe(result) {
    var parts = ['已应用 ' + result.applied.length + ' 条'];
    if (result.skipped.length) { parts.push('跳过 ' + result.skipped.length + ' 条'); }
    if (result.invalid.length) { parts.push('无效 ' + result.invalid.length + ' 条'); }
    parts.push('报告已重建');
    return parts.join(' · ');
  }

  function post(url, body, done) {
    fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    }).then(function (resp) { return resp.json(); })
      .then(function (result) { done(result); })
      .catch(function (err) { setStatus('请求失败：' + err, false); });
  }

  function collect() {
    var b = desired('before');
    if (b.error) { setStatus(b.error, false); return null; }
    var a = desired('after');
    if (a.error) { setStatus(a.error, false); return null; }
    return {before: b.materials, after: a.materials};
  }

  function init() {
    render('before');
    render('after');
    ['before', 'after'].forEach(function (phase) {
      document.getElementById('add-' + phase).addEventListener('click', function () {
        var mid = document.getElementById('new-id-' + phase).value.trim();
        var qty = document.getElementById('new-qty-' + phase).value;
        var stack = document.getElementById('new-stack-' + phase).value;
        if (!mid) { setStatus('请先填写材料 ID', false); return; }
        if (state[phase].some(function (r) { return r.material_id === mid; })) {
          setStatus('材料 ID 已存在：' + mid, false); return;
        }
        state[phase].push({material_id: mid, quantity: qty, stack_count: stack, source: 'user'});
        document.getElementById('new-id-' + phase).value = '';
        document.getElementById('new-qty-' + phase).value = '';
        render(phase);
      });
    });
    document.getElementById('save').addEventListener('click', function () {
      var body = collect();
      if (!body) { return; }
      post('/api/save', body, function (result) {
        if (!result.ok) { setStatus('保存失败：' + (result.error || '未知错误'), false); return; }
        setStatus(describe(result), true);
        location.reload();
      });
    });
    document.getElementById('reset').addEventListener('click', function () {
      if (!window.confirm('确定清除全部用户修正，恢复为机器识别结果吗？')) { return; }
      post('/api/reset', {}, function (result) {
        if (!result.ok) { setStatus('重置失败：' + (result.error || '未知错误'), false); return; }
        setStatus('已清除全部用户修正', true);
        location.reload();
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
"""

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 28px 20px 64px;
  font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  color: #1f2733; background: #f5f6f8; line-height: 1.6;
}
.wrap { max-width: 1080px; margin: 0 auto; }
h1 { font-size: 22px; margin: 0 0 4px; font-weight: 600; }
h2 { font-size: 17px; margin: 0 0 14px; font-weight: 600; }
.sub { color: #6b7280; font-size: 13px; margin: 0 0 18px; }
.card {
  background: #fff; border: 1px solid #e5e7eb; border-radius: 12px;
  padding: 20px 22px; margin-bottom: 18px;
}
.note {
  background: #e8f0fe; color: #174ea6; border-radius: 8px;
  padding: 10px 14px; font-size: 13px; margin-bottom: 14px;
}
.badge {
  display: inline-block; padding: 2px 9px; border-radius: 999px;
  font-size: 12px; font-weight: 600;
}
.badge.user { background: #e8f0fe; color: #1967d2; }
.badge.machine { background: #eef0f3; color: #5f6368; }
.bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 16px; }
button {
  font: inherit; cursor: pointer; border: 1px solid #1967d2; border-radius: 8px;
  background: #1967d2; color: #fff; padding: 7px 14px;
}
button.ghost { background: #fff; color: #1967d2; }
button.danger { border-color: #d93025; color: #b3261e; }
button:hover { opacity: .9; }
a { color: #1967d2; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 8px 8px; border-bottom: 1px solid #eef0f3; }
th { color: #6b7280; font-weight: 500; font-size: 13px; }
td.num, th.num { width: 120px; }
input.txt { width: 100%; padding: 6px 8px; border: 1px solid #d5d9df; border-radius: 6px; font: inherit; }
input.num { width: 100%; padding: 6px 8px; border: 1px solid #d5d9df; border-radius: 6px; font: inherit; text-align: right; }
.add-row { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 14px; align-items: center; }
.add-row input { padding: 6px 8px; border: 1px solid #d5d9df; border-radius: 6px; font: inherit; }
.add-row input.mid { width: 220px; }
.add-row input.qty, .add-row input.stack { width: 100px; text-align: right; }
.status { margin-top: 12px; font-size: 13px; padding: 8px 12px; border-radius: 8px; }
.status.ok { background: #e6f4ea; color: #137333; }
.status.error { background: #fdecea; color: #b3261e; }
.empty { color: #9aa0a6; font-size: 13px; padding: 8px 0; }
.reasons { color: #6b7280; font-size: 12px; margin: 8px 0 0; padding-left: 18px; }
.footer { color: #9aa0a6; font-size: 12px; text-align: center; margin-top: 28px; }
@media (max-width: 720px) {
  td.num, th.num { width: 80px; }
  .add-row input.mid { width: 160px; }
}
"""


def _e(value: Any) -> str:
    return html.escape(str(value))


def _as_int(value: Any, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    return default


def _normalize_desired(materials: Any, phase: str) -> tuple[dict[str, dict[str, int]] | None, list[str]]:
    """校验编辑页提交的期望快照；返回 (材料字典, 错误列表)。"""
    errors: list[str] = []
    if not isinstance(materials, dict):
        return None, [f"{phase} 必须是材料对象"]
    result: dict[str, dict[str, int]] = {}
    for key, value in materials.items():
        material_id = str(key).strip()
        if not material_id:
            errors.append(f"{phase} 存在空材料 ID")
            continue
        if not isinstance(value, dict):
            errors.append(f"{phase}/{material_id} 不是材料对象")
            continue
        quantity = _as_int(value.get("quantity"))
        stack_count = _as_int(value.get("stack_count", 1), 1)
        if quantity is None or quantity < 0:
            errors.append(f"{phase}/{material_id} 数量必须是非负整数")
            continue
        if stack_count is None or stack_count < 0:
            errors.append(f"{phase}/{material_id} 堆叠格必须是非负整数")
            continue
        result[material_id] = {"quantity": quantity, "stack_count": stack_count}
    return (None, errors) if errors else (result, [])


def corrections_from_desired(
    raw_materials: dict[str, Any],
    desired_materials: dict[str, dict[str, int]],
    phase: str,
    note: str = "",
) -> list[dict[str, Any]]:
    """由 raw → 期望快照求差生成修正列表；不修改任何输入。"""
    items: list[dict[str, Any]] = []
    suffix = f"；{note}" if note else ""

    for material_id in sorted(raw_materials):
        if material_id not in desired_materials:
            items.append(
                {
                    "type": corrections.TYPE_REMOVE_MATERIAL,
                    "phase": phase,
                    "material_id": material_id,
                    "reason": "编辑页删除" + suffix,
                    "note": note,
                }
            )
    for material_id in sorted(desired_materials):
        desired = desired_materials[material_id]
        raw = raw_materials.get(material_id)
        raw_quantity = _as_int(raw.get("quantity"), 0) if isinstance(raw, dict) else None
        raw_stack = _as_int(raw.get("stack_count", 1), 1) if isinstance(raw, dict) else None
        changed = (
            raw is None
            or raw_quantity != desired["quantity"]
            or raw_stack != desired["stack_count"]
        )
        if changed:
            items.append(
                {
                    "type": corrections.TYPE_SET_MATERIAL,
                    "phase": phase,
                    "material_id": material_id,
                    "quantity": desired["quantity"],
                    "stack_count": desired["stack_count"],
                    "reason": "编辑页修正" + suffix,
                    "note": note,
                }
            )
    return items


def save_edited_report(
    task_id: str,
    analysis_dir: str,
    desired_before: Any,
    desired_after: Any,
    note: str = "",
) -> dict[str, Any]:
    """保存编辑结果：校验 → 写 corrections → 重建 report_data 与报告。"""
    before_materials, before_errors = _normalize_desired(desired_before, "before")
    after_materials, after_errors = _normalize_desired(desired_after, "after")
    errors = before_errors + after_errors
    if errors:
        return {"ok": False, "errors": errors, "applied": [], "skipped": [], "invalid": []}

    report_envelope = report_data.build_report_data(task_id, analysis_dir)
    if report_envelope is None:
        return {
            "ok": False,
            "errors": ["缺少原始快照/差值结果，请先运行 analyze.py"],
            "applied": [],
            "skipped": [],
            "invalid": [],
        }
    raw = report_envelope["payload"]["raw"]
    raw_before = raw.get("before", {}).get("materials", {})
    raw_after = raw.get("after", {}).get("materials", {})

    items = corrections_from_desired(raw_before, before_materials, "before", note)
    items += corrections_from_desired(raw_after, after_materials, "after", note)

    corrections_path = corrections.save_corrections(task_id, analysis_dir, items)
    if not corrections_path:
        return {
            "ok": False,
            "errors": ["corrections.json 写入失败"],
            "applied": [],
            "skipped": [],
            "invalid": [],
        }
    data_path = report_data.save_report_data(task_id, analysis_dir)
    if not data_path:
        return {
            "ok": False,
            "errors": ["report_data.json 重建失败"],
            "applied": [],
            "skipped": [],
            "invalid": [],
        }
    report_path = report.generate_report(task_id, analysis_dir)
    if not report_path:
        return {
            "ok": False,
            "errors": ["report.html 重建失败"],
            "applied": [],
            "skipped": [],
            "invalid": [],
        }

    final_payload = report_data.build_report_data(task_id, analysis_dir)["payload"]
    fix = final_payload.get("corrections", {})
    return {
        "ok": True,
        "errors": [],
        "applied": fix.get("applied", []),
        "skipped": fix.get("skipped", []),
        "invalid": fix.get("invalid", []),
        "corrections_path": corrections_path,
        "report_data_path": data_path,
        "report_path": report_path,
    }


def reset_report_corrections(task_id: str, analysis_dir: str) -> dict[str, Any]:
    """清除全部用户修正并重建报告。"""
    path = corrections.save_corrections(task_id, analysis_dir, [])
    if not path:
        return {"ok": False, "errors": ["corrections.json 写入失败"]}
    data_path = report_data.save_report_data(task_id, analysis_dir)
    report_path = report.generate_report(task_id, analysis_dir)
    if not data_path or not report_path:
        return {"ok": False, "errors": ["报告产物重建失败"]}
    return {
        "ok": True,
        "errors": [],
        "corrections_path": path,
        "report_data_path": data_path,
        "report_path": report_path,
        "applied": [],
        "skipped": [],
        "invalid": [],
    }


def _json_for_script(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _reasons_html(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    lines = "".join(
        "<li>" + _e(item.get("reason", item.get("item", "无效修正"))) + "</li>"
        for item in items
    )
    return f'<ul class="reasons">{lines}</ul>'


def build_editor_html(task_id: str, payload: dict[str, Any]) -> str:
    """生成自包含编辑页；数据以 JSON script 内联，无外部依赖。"""
    data = {
        "task_id": task_id,
        "raw": {
            "before": {"materials": payload.get("raw", {}).get("before", {}).get("materials", {})},
            "after": {"materials": payload.get("raw", {}).get("after", {}).get("materials", {})},
        },
        "final": {
            "before": {"materials": payload.get("final", {}).get("before", {}).get("materials", {})},
            "after": {"materials": payload.get("final", {}).get("after", {}).get("materials", {})},
        },
        "corrections": payload.get("corrections", {}),
    }
    fix = payload.get("corrections", {})
    applied = fix.get("applied", [])
    skipped = fix.get("skipped", [])
    invalid = fix.get("invalid", [])
    summary = (
        f"当前用户修正：已应用 {len(applied)} 条，跳过 {len(skipped)} 条，无效 {len(invalid)} 条。"
    )
    detail = _reasons_html(skipped) + _reasons_html(invalid)

    aliases = display_names.load()
    alias_items = [
        f"<li>{_e(key)} → {_e(value)}</li>"
        for key, value in sorted(aliases.items())
    ]
    alias_card = ""
    if alias_items:
        alias_card = f"""
  <div class="card">
    <h2>材料显示名 <span class="sub" style="display:inline">· 只读，来自 material_names.json</span></h2>
    <div class="note">下方编辑使用稳定材料 ID；显示名只影响只读报告，改这里请直接编辑 material_names.json。</div>
    <ul class="reasons">{''.join(alias_items)}</ul>
  </div>
  """

    def phase_block(phase: str, title: str) -> str:
        return f"""
    <div class="card">
      <h2>{_e(title)}</h2>
      <table>
        <thead><tr><th>材料 ID</th><th class="num">数量</th><th class="num">堆叠格</th><th>来源</th><th>操作</th></tr></thead>
        <tbody id="rows-{phase}"></tbody>
      </table>
      <div class="add-row">
        <input class="mid" id="new-id-{phase}" placeholder="材料 ID">
        <input class="qty" id="new-qty-{phase}" type="number" min="0" step="1" placeholder="数量">
        <input class="stack" id="new-stack-{phase}" type="number" min="0" step="1" value="1" placeholder="堆叠格">
        <button class="ghost" id="add-{phase}">补录材料</button>
      </div>
    </div>
    """

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>编辑报告 · {_e(task_id)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>编辑库存报告 · {_e(task_id)}</h1>
    <div class="sub">修改后点「保存修正」，程序会校验并重建 report_data.json 与 report.html。</div>
    <div class="note">用户修正只覆盖最终展示与差值结果；原始识别证据会保留在 raw 数据中，可随时重置恢复。</div>
    <div class="bar">
      <button id="save">保存修正并重建报告</button>
      <button class="ghost" id="reset">重置为机器识别</button>
      <a href="/report.html" target="_blank">查看只读报告</a>
    </div>
    <div id="status" class="status" style="display:none"></div>
    <div class="sub" style="margin:10px 0 0">{_e(summary)}</div>
    {detail}
  </div>
  {alias_card}
  {phase_block('before', 'BEFORE 快照')}
  {phase_block('after', 'AFTER 快照')}
  <div class="footer">服务仅监听本机 127.0.0.1；关闭窗口或按 Ctrl+C 停止编辑服务。</div>
</div>
<script type="application/json" id="editor-data">{_json_for_script(data)}</script>
<script>{_JS}</script>
</body>
</html>"""


def make_handler(task_id: str, analysis_dir: str) -> type[BaseHTTPRequestHandler]:
    """创建绑定任务的处理类；避免全局变量，便于测试多个任务。"""
    analysis_dir = os.path.abspath(analysis_dir)

    class EditorHandler(BaseHTTPRequestHandler):
        server_version = "MaterialTrackerEditor/1.0"

        def _send(self, code: int, body: str | bytes, content_type: str) -> None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            self._send(code, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

        def _read_json(self) -> tuple[dict[str, Any] | None, str]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                return None, "请求体为空或超过大小限制"
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None, "请求体不是合法 JSON"
            return (body, "") if isinstance(body, dict) else (None, "请求体必须是 JSON 对象")

        def do_GET(self) -> None:  # noqa: N802 - http.server 约定
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                data = report_data.build_report_data(task_id, analysis_dir)
                if data is None:
                    self._send(503, "报告数据缺失，请先运行 analyze.py", "text/plain; charset=utf-8")
                    return
                self._send(200, build_editor_html(task_id, data["payload"]), "text/html; charset=utf-8")
                return
            if path == "/report.html":
                report_path = os.path.join(analysis_dir, "report.html")
                if not os.path.isfile(report_path):
                    self._send(404, "report.html 不存在", "text/plain; charset=utf-8")
                    return
                with open(report_path, "rb") as handle:
                    self._send(200, handle.read(), "text/html; charset=utf-8")
                return
            if path == "/api/data":
                data = report_data.build_report_data(task_id, analysis_dir)
                if data is None:
                    self._send_json(404, {"ok": False, "error": "报告数据缺失"})
                    return
                self._send_json(200, data["payload"])
                return
            self._send(404, "未找到页面", "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802 - http.server 约定
            path = urlparse(self.path).path
            body, error = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": error})
                return
            if path == "/api/save":
                result = save_edited_report(
                    task_id,
                    analysis_dir,
                    body.get("before"),
                    body.get("after"),
                    str(body.get("note", "")),
                )
            elif path == "/api/reset":
                result = reset_report_corrections(task_id, analysis_dir)
            else:
                self._send_json(404, {"ok": False, "error": "未找到接口"})
                return
            self._send_json(200 if result.get("ok") else 400, result)

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

    return EditorHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="打开可编辑的库存报告页")
    parser.add_argument("--task-id", default=None, help="任务 ID（默认当前任务）")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听地址（默认 {DEFAULT_HOST}）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"端口（默认 {DEFAULT_PORT}）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    return parser.parse_args(argv)


def resolve(task_id: str | None) -> tuple[str, str]:
    task_id = task_id or task.read_current_task_id()
    if not task_id:
        raise ValueError("未指定 --task-id，且没有当前任务")
    if not task.is_valid_task_id(task_id):
        raise ValueError(f"非法 --task-id：{task_id!r}")
    analysis_dir = os.path.join(task.task_directory(task_id), "analysis")
    if not os.path.isfile(os.path.join(analysis_dir, "before_snapshot.json")):
        raise ValueError(f"{analysis_dir} 缺少分析结果，请先运行 analyze.py")
    return task_id, analysis_dir


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        task_id, analysis_dir = resolve(args.task_id)
    except ValueError as exc:
        print(f"[edit] 参数错误：{exc}")
        return 2

    data = report_data.build_report_data(task_id, analysis_dir)
    if data is None:
        print("[edit] 报告数据构建失败，请先运行 analyze.py")
        return 1

    handler = make_handler(task_id, analysis_dir)
    try:
        server = ThreadingHTTPServer((args.host, args.port), handler)
    except OSError as exc:
        print(f"[edit] 无法监听 {args.host}:{args.port}：{exc}")
        return 1

    url = f"http://{args.host}:{server.server_port}/"
    print(f"[edit] 编辑页：{url}")
    print("[edit] 按 Ctrl+C 停止服务")
    if not args.no_browser:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[edit] 服务已停止")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
