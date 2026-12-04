"""Lightweight zero-dependency Web UI for testing the 2D Floor Plan Generator."""

from __future__ import annotations

import json
import threading
import uuid
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import cairosvg

from floorplan_gen.dataset_adapter import load_entry_by_id
from floorplan_gen.exporter import FloorPlanPipeline, PipelineResult
from floorplan_gen.input_parser import build_spec_from_prompt
from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.solver import SolverError
from floorplan_gen.units import format_imperial, units_to_sqft
from floorplan_gen.validation import ValidationGateError

_MAX_CACHED_PLANS = 32
_RESULT_CACHE: OrderedDict[str, PipelineResult] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _store_plan_result(result: PipelineResult) -> str:
    """Store a pipeline result under a unique plan_id and bound cache size."""
    plan_id = uuid.uuid4().hex[:12]
    with _CACHE_LOCK:
        _RESULT_CACHE[plan_id] = result
        while len(_RESULT_CACHE) > _MAX_CACHED_PLANS:
            _RESULT_CACHE.popitem(last=False)
    return plan_id


def _get_plan_result(plan_id: str | None = None) -> PipelineResult | None:
    """Return a cached plan by ID, or the most recent plan when plan_id is omitted."""
    with _CACHE_LOCK:
        if plan_id is not None:
            return _RESULT_CACHE.get(plan_id)
        if not _RESULT_CACHE:
            return None
        latest_key = next(reversed(_RESULT_CACHE))
        return _RESULT_CACHE[latest_key]


def get_ui_config_payload() -> dict[str, Any]:
    """Return config-driven presets and dataset availability for the UI."""
    catalog = RoomCatalog.from_file()
    try:
        dataset_available = catalog.resolve_default_dataset_path().exists()
    except Exception:
        dataset_available = False
    return {
        "ok": True,
        "dataset_available": dataset_available,
        "prompt_presets": [p.model_dump(mode="json") for p in catalog.ui.prompt_presets],
        "dataset_preset_ids": list(catalog.ui.dataset_preset_ids) if dataset_available else [],
    }


def generate_plan_payload(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Run FloorPlanPipeline from a UI request dict and return (http_status, json_body)."""
    mode = payload.get("mode", "prompt")
    show_tags = bool(payload.get("show_tags", True))
    flex = bool(payload.get("flex", False))
    dataset_path = payload.get("dataset_path")
    open_sides = payload.get("open_sides")
    catalog = RoomCatalog.from_file()

    try:
        if mode == "dataset":
            entry_id = str(payload.get("dataset_id", "")).strip()
            if not entry_id:
                return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Please select a dataset ID."}
            spec = load_entry_by_id(
                entry_id,
                dataset_path=dataset_path,
                allow_dimension_flex=flex,
                catalog=catalog,
                open_sides=open_sides,
            )
        else:
            plot_dim = str(payload.get("plot", "")).strip()
            rooms_txt = str(payload.get("rooms", "")).strip()
            title = str(payload.get("title", "")).strip() or None
            if not plot_dim or not rooms_txt:
                return HTTPStatus.BAD_REQUEST, {
                    "ok": False,
                    "error": "Please enter both Plot Dimensions and Room Names (for example: plot '25x50' and rooms '2 bedrooms, kitchen, lobby, toilet, porch').",
                }
            spec = build_spec_from_prompt(
                plot_dimensions=plot_dim,
                rooms_text=rooms_txt,
                open_sides=open_sides,
                title=title,
                spec_id="ui_plan",
                catalog=catalog,
            )

        pipeline = FloorPlanPipeline(timeout_seconds=catalog.ui.timeout_seconds)
        result = pipeline.run(spec, show_tags=show_tags)
        plan_id = _store_plan_result(result)

        svg_str = result.svg_drawing.as_svg()
        rooms_table = [
            {
                "id": r.id,
                "type": r.type.value,
                "category": r.category.value,
                "width": format_imperial(r.width),
                "length": format_imperial(r.length),
                "sqft": round(units_to_sqft(r.width, r.length), 1),
                "zones": [z.value for z in r.zones],
            }
            for r in result.layout.rooms
        ]

        return HTTPStatus.OK, {
            "ok": True,
            "plan_id": plan_id,
            "spec_id": spec.id,
            "open_sides": [s.value for s in spec.open_sides],
            "plot_label": f"{format_imperial(spec.width, compact=True)} × {format_imperial(spec.length, compact=True)}",
            "wall_count": len(result.artifacts.model.walls),
            "door_count": len(result.artifacts.model.doors),
            "window_count": len(result.artifacts.model.windows),
            "rooms": rooms_table,
            "warnings": result.warnings,
            "svg": svg_str,
        }
    except SolverError as exc:
        return HTTPStatus.UNPROCESSABLE_ENTITY, {
            "ok": False,
            "error": str(exc),
            "code": exc.code,
            "suggestions": list(exc.suggestions),
        }
    except ValidationGateError as exc:
        return HTTPStatus.UNPROCESSABLE_ENTITY, {
            "ok": False,
            "error": str(exc),
            "issues": [i.model_dump() for i in exc.report.issues],
        }
    except Exception as exc:
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}


def export_plan_bytes(plan_id: str | None, fmt: str) -> tuple[bytes, str, str]:
    """Serialize a cached floor plan into (bytes, mime_type, filename)."""
    result = _get_plan_result(plan_id)
    if result is None:
        raise LookupError("Floor plan not found or expired. Generate a plan first.")

    catalog = RoomCatalog.from_file()
    fmt_low = fmt.lower()
    stem = result.spec.id or "floorplan"
    svg_str = result.svg_drawing.as_svg()
    svg_bytes = svg_str.encode("utf-8")

    if fmt_low == "svg":
        return svg_bytes, "image/svg+xml", f"{stem}.svg"
    if fmt_low == "png":
        png_bytes = cairosvg.svg2png(
            bytestring=svg_bytes,
            background_color=catalog.style.paper_color,
            scale=catalog.style.png_scale,
        )
        return png_bytes, "image/png", f"{stem}.png"
    if fmt_low == "pdf":
        pdf_bytes = cairosvg.svg2pdf(bytestring=svg_bytes)
        return pdf_bytes, "application/pdf", f"{stem}.pdf"
    if fmt_low == "dxf":
        from io import StringIO
        from floorplan_gen.renderer_dxf import DXFRenderer

        doc = DXFRenderer(style=catalog.style).build_document(result.artifacts, symbols=result.symbols)
        buf = StringIO()
        doc.write(buf)
        return buf.getvalue().encode("utf-8"), "application/dxf", f"{stem}.dxf"

    raise ValueError(f"Unsupported format: {fmt}")


def export_latest_bytes(fmt: str) -> tuple[bytes, str, str]:
    """Backward-compatible helper exporting the most recently generated plan."""
    return export_plan_bytes(None, fmt)


_HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>2D Architectural CAD Floor Plan Generator</title>
  <style>
    :root {
      --bg: #f3f5f8;
      --panel: #ffffff;
      --border: #dce2ea;
      --text: #1b2430;
      --muted: #5a6778;
      --accent: #1d4ed8;
      --accent-hover: #1e40af;
      --warn-bg: #fffbeb;
      --warn-border: #f59e0b;
      --err-bg: #fef2f2;
      --err-border: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
    }
    header {
      background: #111827;
      color: #fff;
      padding: 14px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 2px solid #2563eb;
    }
    header h1 { margin: 0; font-size: 17px; font-weight: 600; letter-spacing: 0.2px; }
    header span { font-size: 12px; color: #9ca3af; }
    .layout {
      display: grid;
      grid-template-columns: 390px 1fr;
      gap: 18px;
      padding: 18px;
      max-width: 1560px;
      margin: 0 auto;
    }
    @media (max-width: 980px) {
      .layout { grid-template-columns: 1fr; }
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }
    label {
      display: block;
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
      margin: 12px 0 5px;
      text-transform: uppercase;
      letter-spacing: 0.4px;
    }
    input[type="text"], select, textarea {
      width: 100%;
      padding: 9px 11px;
      border: 1px solid #cbd5e1;
      border-radius: 7px;
      font-size: 14px;
      font-family: inherit;
      color: var(--text);
      background: #fff;
    }
    textarea { min-height: 82px; resize: vertical; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 8px;
    }
    .chip {
      border: 1px solid #cbd5e1;
      background: #f8fafc;
      color: #334155;
      border-radius: 999px;
      padding: 4px 10px;
      font-size: 12px;
      cursor: pointer;
    }
    .chip:hover { background: #e2e8f0; }
    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border: none;
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s;
    }
    .btn-primary {
      width: 100%;
      background: var(--accent);
      color: #fff;
      margin-top: 14px;
    }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-primary:disabled { opacity: 0.6; cursor: wait; }
    .btn-outline {
      background: #fff;
      color: var(--text);
      border: 1px solid #cbd5e1;
      font-size: 12px;
      padding: 6px 10px;
    }
    .btn-outline:hover { background: #f1f5f9; }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--border);
    }
    .canvas-wrap {
      background: #fafafa;
      border: 1px solid var(--border);
      border-radius: 8px;
      min-height: 620px;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: auto;
      padding: 14px;
    }
    .canvas-wrap svg {
      max-width: 100%;
      height: auto;
      background: #fff;
      box-shadow: 0 2px 12px rgba(0,0,0,0.08);
    }
    .notice {
      margin-top: 12px;
      padding: 10px 12px;
      border-radius: 7px;
      font-size: 13px;
      display: none;
    }
    .notice.error { display: block; background: var(--err-bg); border: 1px solid var(--err-border); color: #991b1b; }
    .notice.warn { display: block; background: var(--warn-bg); border: 1px solid var(--warn-border); color: #92400e; }
    table { width: 100%; border-collapse: collapse; margin-top: 14px; font-size: 13px; }
    th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); }
    th { font-size: 11px; text-transform: uppercase; color: var(--muted); }
    .checks { display: flex; gap: 14px; margin-top: 10px; font-size: 13px; color: var(--muted); }
    .checks label { margin: 0; text-transform: none; font-weight: 500; display: flex; align-items: center; gap: 6px; cursor: pointer; }
  </style>
</head>
<body>
  <header>
    <h1>Non-ML 2D Architectural Floor Plan Generator</h1>
    <span>Half-Inch Integer Model · OR-Tools CP-SAT · Shapely · SVG/CAD</span>
  </header>

  <div class="layout">
    <aside class="card">
      <label>Quick Presets</label>
      <div id="presetChips" class="chips"></div>

      <label for="plotInput">Plot Dimensions (ft or WxL)</label>
      <input id="plotInput" type="text" value="25x50" placeholder="e.g. 25x50 or 30'-0&quot; x 40'-0&quot;" />

      <label>Open Exterior Sides (Road / Setback Light)</label>
      <div class="checks" id="openSidesGroup">
        <label><input type="checkbox" name="openSide" value="front" checked /> Front</label>
        <label><input type="checkbox" name="openSide" value="rear" /> Rear</label>
        <label><input type="checkbox" name="openSide" value="left" /> Left</label>
        <label><input type="checkbox" name="openSide" value="right" /> Right</label>
      </div>

      <label for="roomsInput">Room Names (comma-separated)</label>
      <textarea id="roomsInput">2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch</textarea>

      <label>Click to Append Room</label>
      <div class="chips">
        <button class="chip" onclick="addRoom('bedroom')">+ Bedroom</button>
        <button class="chip" onclick="addRoom('kitchen')">+ Kitchen</button>
        <button class="chip" onclick="addRoom('drawing room')">+ Drg.Room</button>
        <button class="chip" onclick="addRoom('lobby')">+ Lobby</button>
        <button class="chip" onclick="addRoom('hall')">+ Hall</button>
        <button class="chip" onclick="addRoom('dining')">+ Dining</button>
        <button class="chip" onclick="addRoom('toilet')">+ Toilet</button>
        <button class="chip" onclick="addRoom('bath')">+ Bath</button>
        <button class="chip" onclick="addRoom('store')">+ Store</button>
        <button class="chip" onclick="addRoom('pooja')">+ Pooja</button>
        <button class="chip" onclick="addRoom('ots')">+ O.T.S.</button>
        <button class="chip" onclick="addRoom('porch')">+ Porch</button>
        <button class="chip" onclick="addRoom('verandah')">+ Verandah</button>
        <button class="chip" onclick="addRoom('staircase')">+ Staircase</button>
      </div>

      <div class="checks">
        <label><input id="tagsCheck" type="checkbox" checked /> Door/Window Tags (D1/W/V)</label>
      </div>

      <button id="genBtn" class="btn btn-primary" onclick="generatePrompt()">Generate 2D Floor Plan</button>
      <div id="statusBox" class="notice"></div>
    </aside>

    <main class="card">
      <div class="toolbar">
        <div id="metaSummary" style="font-size:13px;color:var(--muted);">Ready — click <b>Generate 2D Floor Plan</b> or select a preset.</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-outline" onclick="downloadFmt('png')">Download PNG</button>
          <button class="btn btn-outline" onclick="downloadFmt('svg')">Download SVG</button>
          <button class="btn btn-outline" onclick="downloadFmt('pdf')">Download PDF</button>
          <button class="btn btn-outline" onclick="downloadFmt('dxf')">Download DXF</button>
        </div>
      </div>

      <div id="canvasWrap" class="canvas-wrap">
        <div style="color:#94a3b8;font-size:14px;">Your generated 2D CAD floor plan will appear here.</div>
      </div>

      <table id="roomTable" style="display:none;">
        <thead>
          <tr><th>Room ID</th><th>Type</th><th>Category</th><th>Zones</th><th>Clear Size</th><th>Area (sq.ft)</th></tr>
        </thead>
        <tbody></tbody>
      </table>
    </main>
  </div>

  <script>
    let currentPlanId = null;

    function addRoom(name) {
      const el = document.getElementById('roomsInput');
      const cur = el.value.trim();
      el.value = cur ? cur + ', ' + name : name;
    }

    function getSelectedOpenSides() {
      return Array.from(document.querySelectorAll('input[name="openSide"]:checked')).map(el => el.value);
    }

    function setSelectedOpenSides(sides) {
      const set = new Set(sides && sides.length ? sides : ['front']);
      document.querySelectorAll('input[name="openSide"]').forEach(el => {
        el.checked = set.has(el.value);
      });
    }

    function loadPromptPreset(plot, rooms, openSides) {
      document.getElementById('plotInput').value = plot;
      document.getElementById('roomsInput').value = rooms;
      setSelectedOpenSides(openSides);
      generatePrompt();
    }

    async function loadConfigPresets() {
      const wrap = document.getElementById('presetChips');
      try {
        const res = await fetch('/api/config');
        const cfg = await res.json();
        wrap.innerHTML = '';
        (cfg.prompt_presets || []).forEach(p => {
          const btn = document.createElement('button');
          btn.className = 'chip';
          btn.textContent = p.label;
          btn.onclick = () => loadPromptPreset(p.plot, p.rooms, p.open_sides || ['front']);
          wrap.appendChild(btn);
        });
        if (cfg.dataset_available) {
          (cfg.dataset_preset_ids || []).forEach(id => {
            const btn = document.createElement('button');
            btn.className = 'chip';
            btn.textContent = 'Ref #' + id;
            btn.onclick = () => runDataset(id);
            wrap.appendChild(btn);
          });
        }
      } catch (_err) {
        // Non-fatal fallback: existing form defaults still work
      }
    }

    async function runDataset(id) {
      await callGenerate({
        mode: 'dataset',
        dataset_id: id,
        flex: true,
        open_sides: getSelectedOpenSides(),
        show_tags: document.getElementById('tagsCheck').checked,
      });
    }

    async function generatePrompt() {
      await callGenerate({
        mode: 'prompt',
        plot: document.getElementById('plotInput').value,
        rooms: document.getElementById('roomsInput').value,
        open_sides: getSelectedOpenSides(),
        show_tags: document.getElementById('tagsCheck').checked,
      });
    }

    async function callGenerate(body) {
      const btn = document.getElementById('genBtn');
      const statusBox = document.getElementById('statusBox');
      btn.disabled = true;
      btn.textContent = 'Solving & Drafting CAD...';
      statusBox.className = 'notice';
      statusBox.textContent = '';

      try {
        const res = await fetch('/api/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const data = await res.json();
        if (!data.ok) {
          statusBox.className = 'notice error';
          statusBox.textContent = data.error || 'Generation failed.';
          const actions = data.suggestions || [];
          if (actions.length > 0) {
            const bar = document.createElement('div');
            bar.className = 'chips';
            bar.style.marginTop = '8px';
            if (actions.includes('add_ots')) {
              const otsBtn = document.createElement('button');
              otsBtn.className = 'chip';
              otsBtn.textContent = '+ Add O.T.S. & Retry';
              otsBtn.onclick = () => {
                const el = document.getElementById('roomsInput');
                if (!/\bots\b/i.test(el.value)) {
                  addRoom('ots');
                }
                generatePrompt();
              };
              bar.appendChild(otsBtn);
            }
            if (actions.includes('enable_rear')) {
              const rearBtn = document.createElement('button');
              rearBtn.className = 'chip';
              rearBtn.textContent = 'Check Rear Open & Retry';
              rearBtn.onclick = () => {
                const cb = document.querySelector('input[name="openSide"][value="rear"]');
                if (cb) cb.checked = true;
                generatePrompt();
              };
              bar.appendChild(rearBtn);
            }
            statusBox.appendChild(bar);
          }
          return;
        }
        currentPlanId = data.plan_id || null;
        document.getElementById('canvasWrap').innerHTML = data.svg;
        const openLabel = (data.open_sides || []).join(', ');
        document.getElementById('metaSummary').innerHTML =
          `<b>${data.plot_label}</b> (open: ${openLabel}) · ${data.rooms.length} rooms · ${data.wall_count} walls · ${data.door_count} doors · ${data.window_count} windows`;

        if (data.warnings && data.warnings.length > 0) {
          statusBox.className = 'notice warn';
          statusBox.innerHTML = '<b>Warnings:</b><br>' + data.warnings.map(w => '• ' + w).join('<br>');
        }

        const tbody = document.querySelector('#roomTable tbody');
        tbody.innerHTML = data.rooms.map(r =>
          `<tr><td><code>${r.id}</code></td><td>${r.type}</td><td>${r.category}</td><td>${(r.zones || []).join(', ')}</td><td>${r.width} × ${r.length}</td><td>${r.sqft}</td></tr>`
        ).join('');
        document.getElementById('roomTable').style.display = 'table';
      } catch (err) {
        statusBox.className = 'notice error';
        statusBox.textContent = 'Request failed: ' + err;
      } finally {
        btn.disabled = false;
        btn.textContent = 'Generate 2D Floor Plan';
      }
    }

    function downloadFmt(fmt) {
      if (!currentPlanId) {
        window.location.href = '/api/export/' + fmt;
        return;
      }
      window.location.href = '/api/export/' + encodeURIComponent(currentPlanId) + '/' + fmt;
    }

    window.addEventListener('DOMContentLoaded', async () => {
      await loadConfigPresets();
      await generatePrompt();
    });
  </script>
</body>
</html>
"""


class FloorPlanRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the testing UI and /api/config, /api/generate, /api/export endpoints."""

    def do_GET(self) -> None:
        if self.path == "/" or self.path == "/index.html":
            body = _HTML_PAGE.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/api/config":
            self._send_json(HTTPStatus.OK, get_ui_config_payload())
            return

        if self.path.startswith("/api/export/"):
            tail = self.path.split("/api/export/", 1)[1].strip("/")
            parts = [p for p in tail.split("/") if p]
            try:
                if len(parts) == 2:
                    plan_id, fmt = parts
                elif len(parts) == 1:
                    plan_id, fmt = None, parts[0]
                else:
                    raise ValueError(f"Invalid export path: {self.path}")
                content, mime, filename = export_plan_bytes(plan_id, fmt)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except LookupError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def do_POST(self) -> None:
        if self.path == "/api/generate":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON body."})
                return
            status, body = generate_plan_payload(payload)
            self._send_json(status, body)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy per-request stderr spam during normal UI usage
        return


def serve_ui(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the local testing Web UI server."""
    server = ThreadingHTTPServer((host, port), FloorPlanRequestHandler)
    print(f"Floor Plan Generator UI running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down UI server.")
    finally:
        server.server_close()
