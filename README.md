# Non-ML 2D Architectural Floor Plan Generator

A deterministic, zero-ML Python engine for generating **2D Indian residential CAD floor plans** (`.svg`, `.png`, `.pdf`, `.dxf`) from **plot dimensions + room names**, structured JSON specifications, or dataset entries.

Built purely with **computational geometry, constraint programming, graph topology, and vector drafting**—no machine learning, diffusion, or computer vision models are used.

---

## Key Features

- **Plot + Room Names Mode:** Pass only `"25x50"` and `"2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch"` to synthesize a complete layout automatically.
- **Half-Inch Integer Source Model:** `1 unit = 0.5 inch` (`24 units/ft`) eliminates floating-point drift across solver constraints, `clear_internal` room dimensions, and `4.5"`/`9"` walls.
- **Centralized Architectural Rules Engine:** Configurable room catalog (`enclosed`, `open`, `circulation`), 5 typed relationships (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`, `ADJACENCY`, `WINDOW_CONNECTION`, `VENTILATION_CONNECTION`), soft/mandatory zoning, and ventilation validation.
- **Strict Pipeline Separation:** Layout solving (`OR-Tools`), topology (`NetworkX`), geometry (`Shapely`), symbols, SVG/DXF rendering (`drawsvg` / `ezdxf` consuming the unified `SymbolBundle`), and multi-format export (`CairoSVG`) are strictly decoupled.
- **Zero-Hardcoding Config (`configs/default_rules.json`):** Room catalog, aliases, relationship templates, zone bands, opening/door tags, solver weights/sizes, rendering styles, and Web UI presets are all driven by config.
- **Party-Wall / `open_sides` Compliance:** Defaults to `["front"]` (typical Indian row-house plot; overridable via `--open-sides` or UI checkboxes) so windows/ventilators are never placed on neighbor party walls.
- **Interactive Local Web UI:** Built-in browser studio (`scripts/run_ui.py`) for testing layouts, inspecting room schedules, and downloading `PNG`, `SVG`, `PDF`, and `DXF` with isolated per-plan export caching.

---

## Tech Stack

| Layer | Library | Responsibility |
| :--- | :--- | :--- |
| Schema & Validation | `pydantic` | Input specs, integer coordinate enforcement, validation reports |
| Topology | `networkx` | Room connectivity graph & physical reachability checks |
| Layout Solver | `ortools` (CP-SAT) | Non-overlapping 2D room placement, wall-gap accounting, zoning |
| 2D Geometry | `shapely` | Unified L/T wall bodies, hole preservation, door/window cutouts |
| Vector Drafting | `drawsvg` | Pure SVG CAD rendering (walls, door swings, windows, stairs, dims) |
| Raster / Print Export | `cairosvg` | High-DPI `PNG` and `PDF` export |
| CAD Export | `ezdxf` | AutoCAD `R2010` layered `.dxf` export |
| Testing | `pytest` | Unit, geometry, `25' × 50'` integration, and Web UI tests |

For the complete module-by-module guide, validation codes, and architecture details, see [PROJECT_IMPLEMENTATION_DETAILS.md](PROJECT_IMPLEMENTATION_DETAILS.md).

---

## Quick Start

### 1. System Requirements
- **Python 3.10+** (tested on Python 3.12)
- **Cairo** (`libcairo2` on Debian/Ubuntu) and a serif font (e.g., `fonts-liberation`)

### 2. Installation
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```
*(Or `pip install -r requirements.txt` and `pip install -e . --no-deps`.)*

### 3. Generate a Floor Plan from Plot Size & Room Names
```bash
python scripts/generate.py \
  --plot "25x50" \
  --rooms "2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch" \
  --open-sides front \
  --name my_25x50_plan
```
*(Omit `--open-sides` to default to `front` only, or pass e.g. `--open-sides front rear left right` for a detached plot.)*

Interactive CLI prompt:
```bash
python scripts/generate.py --interactive
```

### 4. Launch the Web Testing UI
```bash
python scripts/run_ui.py
```
Open **`http://127.0.0.1:8000`** in your browser.

### 5. Run Tests
```bash
pytest -v
```

---

## Project Structure

```text
├── .github/workflows/ci.yml         # GitHub Actions pytest CI
├── configs/default_rules.json       # Configurable room catalog & wall/opening defaults
├── scripts/
│   ├── generate.py                  # CLI (prompt, dataset ID, interactive)
│   └── run_ui.py                    # Local Web UI server
├── src/floorplan_gen/
│   ├── units.py                     # Half-inch integer measurement utilities
│   ├── schema.py                    # Pydantic models
│   ├── rules/                       # Architectural Rules Engine (catalog, relationships, zoning, engine)
│   ├── topology.py                  # NetworkX reachability & ventilation graph
│   ├── solver.py                    # OR-Tools CP-SAT layout solver
│   ├── validation.py                # Layout & Geometry validation gates
│   ├── geometry.py                  # Shapely wall network & opening cutouts
│   ├── symbols.py                   # CAD symbols (doors, windows, stairs, dimensions, labels)
│   ├── renderer_svg.py              # Passive SVG renderer
│   ├── renderer_dxf.py              # DXF CAD exporter
│   ├── exporter.py                  # 9-stage pipeline & SVG/PNG/PDF/DXF exporter
│   ├── input_parser.py              # Plot + room-names prompt parser
│   ├── dataset_adapter.py           # Dataset JSON -> PlotSpec adapter
│   └── web_ui.py                    # Local HTTP Web UI & API
└── tests/                           # Unit, integration (25x50), prompt, and Web UI tests
```
