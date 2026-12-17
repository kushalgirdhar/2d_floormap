"""Standalone CAD Studio Web UI for genFloormap (zero dependency on src/floorplan_gen)."""

from __future__ import annotations

import argparse
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse
import uuid

import cairosvg

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from cad_render import DXFRenderer, FloorPlanPipeline, PipelineResult
from models import (
    ValidationGateError,
    format_imperial,
    units_to_inches,
    units_to_sqft,
)
from rules import ArchitecturalRulesEngine, RoomCatalog, build_spec_from_prompt
from solver import SolverError

_MAX_CACHED_PLANS = 24
_PLAN_CACHE: OrderedDict[str, tuple[PipelineResult, dict[str, Any]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _store_plan(result: PipelineResult, summary: dict[str, Any]) -> str:
    """Save a generated plan in a bounded thread-safe LRU cache."""
    plan_id = uuid.uuid4().hex[:12]
    with _CACHE_LOCK:
        _PLAN_CACHE[plan_id] = (result, summary)
        while len(_PLAN_CACHE) > _MAX_CACHED_PLANS:
            _PLAN_CACHE.popitem(last=False)
    return plan_id


def _get_plan(plan_id: str | None) -> tuple[PipelineResult, dict[str, Any]] | None:
    """Return cached (PipelineResult, summary) by plan_id or most recent."""
    with _CACHE_LOCK:
        if plan_id:
            return _PLAN_CACHE.get(plan_id)
        if not _PLAN_CACHE:
            return None
        latest_key = next(reversed(_PLAN_CACHE))
        return _PLAN_CACHE[latest_key]


def _build_plan_summary(result: PipelineResult, elapsed_sec: float) -> dict[str, Any]:
    """Serialize solved layout details in genFloormap's structured JSON format."""
    layout = result.layout
    geom = result.artifacts.model
    rooms_out: list[dict[str, Any]] = []
    for room in layout.rooms:
        area_sqft = sum(units_to_sqft(rc.width, rc.length) for rc in room.all_rects)
        rooms_out.append(
            {
                "id": room.id,
                "type": room.type.value,
                "category": room.category.value,
                "label": room.label.replace("\n", " "),
                "x_inches": round(units_to_inches(room.x), 2),
                "y_inches": round(units_to_inches(room.y), 2),
                "width_inches": round(units_to_inches(room.width), 2),
                "length_inches": round(units_to_inches(room.length), 2),
                "area_sqft": round(area_sqft, 2),
                "rects": [
                    {
                        "x_inches": round(units_to_inches(rc.x), 2),
                        "y_inches": round(units_to_inches(rc.y), 2),
                        "width_inches": round(units_to_inches(rc.width), 2),
                        "length_inches": round(units_to_inches(rc.length), 2),
                    }
                    for rc in room.all_rects
                ],
            }
        )
    fill_pct = round(
        100.0
        * sum(rc.width * rc.length for r in layout.rooms for rc in r.all_rects)
        / max(1, layout.plot_width * layout.plot_length),
        1,
    )
    return {
        "ok": True,
        "plot": f"{format_imperial(layout.plot_width, compact=True)} × {format_imperial(layout.plot_length, compact=True)}",
        "area_sqft": round(units_to_sqft(layout.plot_width, layout.plot_length), 2),
        "utilization_pct": fill_pct,
        "elapsed_sec": round(elapsed_sec, 2),
        "open_sides": [s.value for s in layout.open_sides],
        "counts": {
            "rooms": len(layout.rooms),
            "walls": len(geom.walls),
            "doors": len(geom.doors),
            "windows": len(geom.windows),
        },
        "rooms": rooms_out,
        "warnings": result.warnings,
    }


def generate_studio_plan(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Run genFloormap pipeline from a Studio UI JSON payload."""
    plot_dim = str(payload.get("plot", "")).strip()
    rooms_txt = str(payload.get("rooms", "")).strip()
    title = str(payload.get("title", "")).strip() or None
    open_sides = payload.get("open_sides") or ["front"]
    show_tags = bool(payload.get("show_tags", True))
    show_outer_dims = bool(payload.get("show_outer_dimensions", False))
    timeout = payload.get("timeout")

    if not plot_dim or not rooms_txt:
        return HTTPStatus.BAD_REQUEST, {
            "ok": False,
            "error": "Enter both a plot size (e.g. 35x55) and room list.",
        }

    try:
        t0 = time.monotonic()
        catalog = RoomCatalog.from_file()
        catalog.style.show_outer_dimensions = show_outer_dims
        engine = ArchitecturalRulesEngine(catalog=catalog)
        spec = build_spec_from_prompt(
            plot_dim,
            rooms_txt,
            open_sides=open_sides,
            title=title,
            catalog=catalog,
        )
        t_lim = float(timeout) if timeout is not None else catalog.solver_config.timeout_seconds
        pipeline = FloorPlanPipeline(rules_engine=engine, timeout_seconds=t_lim)
        result = pipeline.run(spec, show_tags=show_tags)
        elapsed = time.monotonic() - t0
    except ValidationGateError as exc:
        return HTTPStatus.UNPROCESSABLE_ENTITY, {
            "ok": False,
            "error": str(exc),
            "issues": [
                {"code": i.code, "message": i.message, "room_ids": i.room_ids}
                for i in exc.report.errors
            ],
        }
    except (SolverError, ValueError) as exc:
        return HTTPStatus.UNPROCESSABLE_ENTITY, {"ok": False, "error": str(exc)}
    except Exception as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    summary = _build_plan_summary(result, elapsed)
    plan_id = _store_plan(result, summary)
    summary["plan_id"] = plan_id
    summary["svg"] = result.svg_drawing.as_svg()
    return HTTPStatus.OK, summary


def export_studio_bytes(plan_id: str | None, fmt: str) -> tuple[int, bytes, str, str]:
    """Export a cached plan into png, svg, pdf, dxf, or json bytes."""
    cached = _get_plan(plan_id)
    if cached is None:
        return HTTPStatus.NOT_FOUND, b'{"ok":false,"error":"Plan not found or expired."}', "application/json", "error.json"

    result, summary = cached
    fmt = fmt.lower().strip()
    stem = f"genfloormap_{plan_id or 'plan'}"

    if fmt == "svg":
        return HTTPStatus.OK, result.svg_drawing.as_svg().encode("utf-8"), "image/svg+xml", f"{stem}.svg"
    if fmt == "png":
        png = cairosvg.svg2png(bytestring=result.svg_drawing.as_svg().encode("utf-8"))
        return HTTPStatus.OK, png, "image/png", f"{stem}.png"
    if fmt == "pdf":
        pdf = cairosvg.svg2pdf(bytestring=result.svg_drawing.as_svg().encode("utf-8"))
        return HTTPStatus.OK, pdf, "application/pdf", f"{stem}.pdf"
    if fmt == "dxf":
        with tempfile.TemporaryDirectory() as tmpdir:
            dxf_path = Path(tmpdir) / f"{stem}.dxf"
            DXFRenderer(style=RoomCatalog.from_file().style).export(
                result.artifacts, path=dxf_path, symbols=result.symbols
            )
            return HTTPStatus.OK, dxf_path.read_bytes(), "application/dxf", f"{stem}.dxf"
    if fmt == "json":
        clean_json = {k: v for k, v in summary.items() if k != "svg"}
        return (
            HTTPStatus.OK,
            json.dumps(clean_json, indent=2, ensure_ascii=False).encode("utf-8"),
            "application/json",
            f"{stem}.json",
        )
    return HTTPStatus.BAD_REQUEST, b'{"ok":false,"error":"Unsupported format."}', "application/json", "error.json"


_STUDIO_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>genFloormap Studio</title>
  <style>
    :root {
      --dock-bg: #0f172a;
      --dock-card: #1e293b;
      --dock-border: #334155;
      --dock-text: #f1f5f9;
      --dock-muted: #94a3b8;
      --accent: #38bdf8;
      --accent-strong: #0284c7;
      --paper-bg: #f1f5f9;
      --surface: #ffffff;
      --ink: #0f172a;
      --border: #cbd5e1;
      --warn-bg: #fef3c7;
      --warn-fg: #92400e;
      --err-bg: #fee2e2;
      --err-fg: #991b1b;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--paper-bg);
      color: var(--ink);
      height: 100vh;
      overflow: hidden;
      display: grid;
      grid-template-columns: 380px 1fr;
    }
    /* Left Studio Dock */
    .dock {
      background: var(--dock-bg);
      color: var(--dock-text);
      border-right: 1px solid var(--dock-border);
      display: flex;
      flex-direction: column;
      height: 100vh;
      overflow-y: auto;
      padding: 18px;
      gap: 14px;
    }
    .brand {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--dock-border);
    }
    .brand h1 {
      margin: 0;
      font-size: 17px;
      font-weight: 700;
      letter-spacing: -0.02em;
    }
    .brand span {
      font-size: 11px;
      padding: 3px 8px;
      border-radius: 999px;
      background: rgba(56, 189, 248, 0.15);
      color: var(--accent);
      font-weight: 600;
    }
    .section {
      background: var(--dock-card);
      border: 1px solid var(--dock-border);
      border-radius: 10px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 9px;
    }
    .sec-title {
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--dock-muted);
    }
    label { font-size: 12px; color: #cbd5e1; font-weight: 500; }
    input[type="text"], textarea {
      width: 100%;
      background: #0f172a;
      color: var(--dock-text);
      border: 1px solid var(--dock-border);
      border-radius: 7px;
      padding: 8px 10px;
      font-size: 13px;
      font-family: inherit;
      outline: none;
    }
    input[type="text"]:focus, textarea:focus { border-color: var(--accent); }
    textarea { resize: vertical; min-height: 68px; line-height: 1.4; }
    .presets {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .chip-btn {
      background: #0f172a;
      color: #cbd5e1;
      border: 1px solid var(--dock-border);
      border-radius: 6px;
      padding: 4px 8px;
      font-size: 11.5px;
      cursor: pointer;
    }
    .chip-btn:hover { border-color: var(--accent); color: #fff; }
    /* Compass Open Sides */
    .compass {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 6px;
      max-width: 240px;
      margin: 2px auto 0;
    }
    .side-pill {
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      padding: 6px 8px;
      border-radius: 7px;
      border: 1px solid var(--dock-border);
      background: #0f172a;
      font-size: 12px;
      cursor: pointer;
      user-select: none;
    }
    .side-pill.active {
      background: rgba(56, 189, 248, 0.2);
      border-color: var(--accent);
      color: #fff;
      font-weight: 600;
    }
    .compass-center {
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 10px;
      color: var(--dock-muted);
      border: 1px dashed var(--dock-border);
      border-radius: 7px;
    }
    /* Room Counter Grid */
    .room-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 6px;
    }
    .room-stepper {
      display: flex;
      align-items: center;
      justify-content: space-between;
      background: #0f172a;
      border: 1px solid var(--dock-border);
      border-radius: 7px;
      padding: 4px 6px;
      font-size: 11.5px;
    }
    .stepper-btns { display: flex; align-items: center; gap: 4px; }
    .stepper-btns button {
      width: 20px; height: 20px;
      border-radius: 4px;
      border: 1px solid var(--dock-border);
      background: #1e293b;
      color: #e2e8f0;
      cursor: pointer;
      font-weight: 700;
      line-height: 1;
      padding: 0;
    }
    .stepper-btns button:hover { border-color: var(--accent); }
    .stepper-val { min-width: 14px; text-align: center; font-weight: 600; color: var(--accent); }
    .toggles { display: flex; flex-direction: column; gap: 7px; }
    .toggle-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 12px;
      color: #cbd5e1;
      cursor: pointer;
    }
    .gen-btn {
      width: 100%;
      padding: 11px 14px;
      border-radius: 8px;
      border: none;
      background: linear-gradient(135deg, #38bdf8, #0284c7);
      color: #fff;
      font-weight: 700;
      font-size: 14px;
      cursor: pointer;
      transition: opacity 0.15s;
    }
    .gen-btn:disabled { opacity: 0.55; cursor: wait; }
    .history-list { display: flex; flex-direction: column; gap: 5px; }
    .hist-item {
      background: #0f172a;
      border: 1px solid var(--dock-border);
      border-radius: 6px;
      padding: 6px 8px;
      font-size: 11.5px;
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      color: #cbd5e1;
    }
    .hist-item:hover { border-color: var(--accent); }

    /* Right Workspace */
    .workspace {
      display: grid;
      grid-template-rows: 52px 1fr 220px;
      height: 100vh;
      overflow: hidden;
    }
    .toolbar {
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 16px;
      gap: 12px;
    }
    .tb-group { display: flex; align-items: center; gap: 6px; }
    .tb-btn {
      background: #fff;
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 5px 10px;
      font-size: 12px;
      font-weight: 600;
      color: var(--ink);
      cursor: pointer;
    }
    .tb-btn:hover { background: #f8fafc; border-color: #94a3b8; }
    .tb-btn:disabled { opacity: 0.4; cursor: default; }
    .stats-pill {
      font-size: 12px;
      color: #475569;
      background: #f1f5f9;
      padding: 4px 10px;
      border-radius: 999px;
      font-weight: 500;
    }
    .canvas-wrap {
      position: relative;
      overflow: hidden;
      background-color: #e2e8f0;
      display: flex;
      align-items: center;
      justify-content: center;
      cursor: grab;
    }
    .canvas-wrap.grid-on {
      background-image:
        linear-gradient(to right, rgba(148, 163, 184, 0.25) 1px, transparent 1px),
        linear-gradient(to bottom, rgba(148, 163, 184, 0.25) 1px, transparent 1px);
      background-size: 24px 24px;
    }
    .canvas-wrap:active { cursor: grabbing; }
    #svgStage {
      transform-origin: center center;
      transition: transform 0.05s linear;
      box-shadow: 0 14px 36px rgba(15, 23, 42, 0.14);
      background: #fff;
      border-radius: 4px;
    }
    #svgStage svg { display: block; max-width: none; max-height: none; }
    .empty-msg {
      color: #475569;
      font-size: 14px;
      text-align: center;
      max-width: 360px;
      line-height: 1.5;
    }
    .status-banner {
      position: absolute;
      top: 12px;
      left: 50%;
      transform: translateX(-50%);
      padding: 8px 14px;
      border-radius: 8px;
      font-size: 12.5px;
      font-weight: 600;
      z-index: 10;
      display: none;
      box-shadow: 0 4px 14px rgba(0,0,0,0.12);
    }
    .status-banner.err { display: block; background: var(--err-bg); color: var(--err-fg); }

    /* Bottom Inspector Drawer */
    .inspector {
      background: var(--surface);
      border-top: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .tabs {
      display: flex;
      border-bottom: 1px solid var(--border);
      padding: 0 14px;
      gap: 4px;
      background: #f8fafc;
    }
    .tab-btn {
      border: none;
      background: none;
      padding: 8px 12px;
      font-size: 12px;
      font-weight: 600;
      color: #64748b;
      cursor: pointer;
      border-bottom: 2px solid transparent;
    }
    .tab-btn.active { color: var(--accent-strong); border-bottom-color: var(--accent-strong); }
    .tab-body { flex: 1; overflow: auto; padding: 10px 16px; font-size: 12.5px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 5px 8px; border-bottom: 1px solid #e2e8f0; }
    th { font-size: 11px; text-transform: uppercase; color: #64748b; }
    pre { margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; }
    .warn-item {
      background: var(--warn-bg);
      color: var(--warn-fg);
      padding: 6px 10px;
      border-radius: 6px;
      margin-bottom: 6px;
      font-size: 12px;
    }
    @media (max-width: 900px) {
      body { grid-template-columns: 1fr; height: auto; overflow: auto; }
      .dock { height: auto; }
      .workspace { height: 85vh; }
    }
  </style>
</head>
<body>
  <aside class="dock">
    <div class="brand">
      <h1>genFloormap Studio</h1>
      <span>Standalone</span>
    </div>

    <div class="section">
      <div class="sec-title">1. Plot Size</div>
      <input id="plotInput" type="text" value="35x55" placeholder="e.g. 30x40 or 25x50" />
      <div class="presets">
        <button class="chip-btn" onclick="setPlot('20x30')">20x30</button>
        <button class="chip-btn" onclick="setPlot('25x50')">25x50</button>
        <button class="chip-btn" onclick="setPlot('30x40')">30x40</button>
        <button class="chip-btn" onclick="setPlot('35x55')">35x55</button>
        <button class="chip-btn" onclick="setPlot('40x60')">40x60</button>
        <button class="chip-btn" onclick="setPlot('50x40')">50x40</button>
      </div>
    </div>

    <div class="section">
      <div class="sec-title">2. Quick Room Builder</div>
      <div class="room-grid" id="roomSteppers"></div>
      <label for="roomsInput">Room Prompt (editable directly)</label>
      <textarea id="roomsInput">2 bedrooms, living room, dining room, kitchen, lobby, store, pooja, 2 toilets, ots, stairs, porch</textarea>
    </div>

    <div class="section">
      <div class="sec-title">3. Open Plot Sides</div>
      <div class="compass">
        <div></div>
        <div class="side-pill" data-side="rear" onclick="toggleSide(this)">Rear</div>
        <div></div>
        <div class="side-pill" data-side="left" onclick="toggleSide(this)">Left</div>
        <div class="compass-center">PLOT</div>
        <div class="side-pill" data-side="right" onclick="toggleSide(this)">Right</div>
        <div></div>
        <div class="side-pill active" data-side="front" onclick="toggleSide(this)">Front</div>
        <div></div>
      </div>
    </div>

    <div class="section">
      <div class="sec-title">4. Display &amp; Title</div>
      <input id="titleInput" type="text" placeholder="Optional drawing title" />
      <div class="toggles">
        <label class="toggle-row">
          <span>Show Door/Window Tags (D1, W, V)</span>
          <input id="showTags" type="checkbox" checked />
        </label>
        <label class="toggle-row">
          <span>Show Outer Plot Dimensions</span>
          <input id="showOuterDims" type="checkbox" />
        </label>
      </div>
    </div>

    <button id="genBtn" class="gen-btn" onclick="generatePlan()">Generate Floor Plan</button>

    <div class="section" id="historySec" style="display:none;">
      <div class="sec-title">Recent Plans</div>
      <div class="history-list" id="historyList"></div>
    </div>
  </aside>

  <main class="workspace">
    <div class="toolbar">
      <div class="tb-group">
        <button class="tb-btn" onclick="zoomBy(0.85)">-</button>
        <button class="tb-btn" onclick="resetView()">Fit</button>
        <button class="tb-btn" onclick="zoomBy(1.18)">+</button>
        <button class="tb-btn" onclick="toggleGrid()">Grid</button>
        <span class="stats-pill" id="statsPill">Ready</span>
      </div>
      <div class="tb-group">
        <button class="tb-btn export-btn" disabled onclick="downloadPlan('png')">PNG</button>
        <button class="tb-btn export-btn" disabled onclick="downloadPlan('svg')">SVG</button>
        <button class="tb-btn export-btn" disabled onclick="downloadPlan('pdf')">PDF</button>
        <button class="tb-btn export-btn" disabled onclick="downloadPlan('dxf')">DXF</button>
        <button class="tb-btn export-btn" disabled onclick="downloadPlan('json')">JSON</button>
      </div>
    </div>

    <div class="canvas-wrap grid-on" id="canvasWrap">
      <div class="status-banner" id="errBanner"></div>
      <div id="svgStage">
        <div class="empty-msg" style="padding: 40px;">
          Configure plot dimensions &amp; rooms on the left and click <b>Generate Floor Plan</b> (or press <b>Ctrl+Enter</b>).
        </div>
      </div>
    </div>

    <section class="inspector">
      <div class="tabs">
        <button class="tab-btn active" onclick="switchTab('rooms', this)">Room Schedule</button>
        <button class="tab-btn" onclick="switchTab('warnings', this)">Warnings (<span id="warnCount">0</span>)</button>
        <button class="tab-btn" onclick="switchTab('json', this)">JSON Output</button>
      </div>
      <div class="tab-body" id="tabRooms">No plan generated yet.</div>
      <div class="tab-body" id="tabWarnings" style="display:none;">No warnings.</div>
      <div class="tab-body" id="tabJson" style="display:none;"><pre>{}</pre></div>
    </section>
  </main>

  <script>
    const ROOM_DEFS = [
      { key: "bedroom", singular: "bedroom", plural: "bedrooms", label: "Bedroom", def: 2 },
      { key: "living room", singular: "living room", plural: "living rooms", label: "Living", def: 1 },
      { key: "dining room", singular: "dining room", plural: "dining rooms", label: "Dining", def: 1 },
      { key: "lobby", singular: "lobby", plural: "lobbies", label: "Lobby", def: 1 },
      { key: "kitchen", singular: "kitchen", plural: "kitchens", label: "Kitchen", def: 1 },
      { key: "toilet", singular: "toilet", plural: "toilets", label: "Toilet", def: 2 },
      { key: "store", singular: "store", plural: "stores", label: "Store", def: 1 },
      { key: "puja", singular: "pooja", plural: "poojas", label: "Pooja", def: 1 },
      { key: "ots", singular: "ots", plural: "ots", label: "O.T.S.", def: 1 },
      { key: "stairs", singular: "stairs", plural: "stairs", label: "Stairs", def: 1 },
      { key: "porch", singular: "porch", plural: "porches", label: "Porch", def: 1 },
    ];
    const counts = Object.fromEntries(ROOM_DEFS.map(r => [r.key, r.def]));
    let currentPlanId = null;
    let zoom = 1.0, panX = 0, panY = 0, dragging = false, startX = 0, startY = 0;
    const history = [];

    function renderSteppers() {
      const box = document.getElementById("roomSteppers");
      box.innerHTML = ROOM_DEFS.map(r => `
        <div class="room-stepper">
          <span>${r.label}</span>
          <div class="stepper-btns">
            <button onclick="stepRoom('${r.key}', -1)">-</button>
            <span class="stepper-val" id="cnt_${r.key}">${counts[r.key]}</span>
            <button onclick="stepRoom('${r.key}', 1)">+</button>
          </div>
        </div>
      `).join("");
    }

    function stepRoom(key, delta) {
      counts[key] = Math.max(0, Math.min(8, (counts[key] || 0) + delta));
      document.getElementById("cnt_" + key).textContent = counts[key];
      const parts = [];
      for (const r of ROOM_DEFS) {
        const c = counts[r.key] || 0;
        if (c === 1) parts.push(r.singular);
        else if (c > 1) parts.push(`${c} ${r.plural}`);
      }
      document.getElementById("roomsInput").value = parts.join(", ");
    }

    function setPlot(val) { document.getElementById("plotInput").value = val; }
    function toggleSide(el) { el.classList.toggle("active"); }

    function activeSides() {
      const sides = [...document.querySelectorAll(".side-pill.active")].map(e => e.dataset.side);
      return sides.length ? sides : ["front"];
    }

    function applyTransform() {
      document.getElementById("svgStage").style.transform = `translate(${panX}px, ${panY}px) scale(${zoom})`;
    }
    function zoomBy(factor) { zoom = Math.max(0.2, Math.min(4.0, zoom * factor)); applyTransform(); }
    function resetView() {
      const wrap = document.getElementById("canvasWrap");
      const svg = document.querySelector("#svgStage svg");
      if (!svg) { zoom = 1; panX = 0; panY = 0; applyTransform(); return; }
      const sw = svg.viewBox.baseVal.width || svg.getBoundingClientRect().width;
      const sh = svg.viewBox.baseVal.height || svg.getBoundingClientRect().height;
      const scale = Math.min((wrap.clientWidth - 48) / sw, (wrap.clientHeight - 48) / sh, 1.4);
      zoom = Math.max(0.25, scale);
      panX = 0; panY = 0;
      applyTransform();
    }
    function toggleGrid() { document.getElementById("canvasWrap").classList.toggle("grid-on"); }

    const wrap = document.getElementById("canvasWrap");
    wrap.addEventListener("mousedown", e => { dragging = true; startX = e.clientX - panX; startY = e.clientY - panY; });
    window.addEventListener("mousemove", e => { if (!dragging) return; panX = e.clientX - startX; panY = e.clientY - startY; applyTransform(); });
    window.addEventListener("mouseup", () => { dragging = false; });
    wrap.addEventListener("wheel", e => { e.preventDefault(); zoomBy(e.deltaY < 0 ? 1.09 : 0.92); }, { passive: false });

    function switchTab(name, btn) {
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tabRooms").style.display = name === "rooms" ? "block" : "none";
      document.getElementById("tabWarnings").style.display = name === "warnings" ? "block" : "none";
      document.getElementById("tabJson").style.display = name === "json" ? "block" : "none";
    }

    function showPlan(data) {
      currentPlanId = data.plan_id;
      document.querySelectorAll(".export-btn").forEach(b => b.disabled = false);
      document.getElementById("svgStage").innerHTML = data.svg;
      resetView();
      document.getElementById("statsPill").textContent =
        `${data.plot} | ${data.area_sqft} sqft | Fill ${data.utilization_pct}% | ${data.elapsed_sec}s`;

      const rows = data.rooms.map(r => `
        <tr>
          <td><code>${r.id}</code></td>
          <td>${r.label}</td>
          <td>${r.area_sqft} sq.ft</td>
          <td>${r.rects.length}</td>
        </tr>
      `).join("");
      document.getElementById("tabRooms").innerHTML =
        `<table><thead><tr><th>ID</th><th>Label &amp; Size</th><th>Area</th><th>Rects</th></tr></thead><tbody>${rows}</tbody></table>`;

      const warns = data.warnings || [];
      document.getElementById("warnCount").textContent = warns.length;
      document.getElementById("tabWarnings").innerHTML = warns.length
        ? warns.map(w => `<div class="warn-item">${w}</div>`).join("")
        : "No warnings.";

      const jsonCopy = { ...data }; delete jsonCopy.svg;
      document.getElementById("tabJson").innerHTML = `<pre>${JSON.stringify(jsonCopy, null, 2)}</pre>`;
    }

    function addHistory(data) {
      history.unshift(data);
      if (history.length > 6) history.pop();
      const sec = document.getElementById("historySec");
      const list = document.getElementById("historyList");
      sec.style.display = "flex";
      list.innerHTML = history.map((h, i) => `
        <div class="hist-item" onclick="showPlan(history[${i}])">
          <span>${h.plot} (${h.counts.rooms} rooms)</span>
          <span>${h.utilization_pct}%</span>
        </div>
      `).join("");
    }

    async function generatePlan() {
      const btn = document.getElementById("genBtn");
      const err = document.getElementById("errBanner");
      err.classList.remove("err");
      err.textContent = "";
      btn.disabled = true;
      btn.textContent = "Solving Layout...";
      try {
        const res = await fetch("/api/generate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            plot: document.getElementById("plotInput").value,
            rooms: document.getElementById("roomsInput").value,
            open_sides: activeSides(),
            title: document.getElementById("titleInput").value,
            show_tags: document.getElementById("showTags").checked,
            show_outer_dimensions: document.getElementById("showOuterDims").checked,
          }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          err.textContent = data.error || "Failed to generate floor plan.";
          err.classList.add("err");
          return;
        }
        showPlan(data);
        addHistory(data);
      } catch (e) {
        err.textContent = "Request failed: " + e.message;
        err.classList.add("err");
      } finally {
        btn.disabled = false;
        btn.textContent = "Generate Floor Plan";
      }
    }

    function downloadPlan(fmt) {
      if (!currentPlanId) return;
      window.location.href = `/api/export?plan_id=${encodeURIComponent(currentPlanId)}&fmt=${encodeURIComponent(fmt)}`;
    }

    document.addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") generatePlan();
    });

    renderSteppers();
  </script>
</body>
</html>
"""


class StudioRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving genFloormap Studio HTML, /api/generate, and /api/export."""

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_bytes(self, status: int, data: bytes, ctype: str, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send_bytes(HTTPStatus.OK, _STUDIO_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/export":
            qs = parse_qs(parsed.query)
            plan_id = qs.get("plan_id", [None])[0]
            fmt = qs.get("fmt", ["png"])[0]
            status, data, ctype, fname = export_studio_bytes(plan_id, fmt)
            self._send_bytes(status, data, ctype, filename=fname if status == HTTPStatus.OK else None)
            return
        self._send_bytes(HTTPStatus.NOT_FOUND, b'{"ok":false,"error":"Not found"}', "application/json")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/generate":
            self._send_bytes(HTTPStatus.NOT_FOUND, b'{"ok":false,"error":"Not found"}', "application/json")
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_bytes(HTTPStatus.BAD_REQUEST, b'{"ok":false,"error":"Invalid JSON"}', "application/json")
            return
        status, body = generate_studio_plan(payload)
        self._send_bytes(status, json.dumps(body, ensure_ascii=False).encode("utf-8"), "application/json")


def serve_studio(host: str = "127.0.0.1", port: int = 8050) -> None:
    """Start the standalone genFloormap Studio Web UI server."""
    server = ThreadingHTTPServer((host, port), StudioRequestHandler)
    print(f"genFloormap Studio running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down genFloormap Studio.")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start the standalone genFloormap Studio Web UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)
    serve_studio(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
