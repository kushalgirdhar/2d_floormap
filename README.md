# 2D Indian Floor Plan Generator

A deterministic, zero-ML Python engine for generating **2D Indian residential CAD floor plans** (`.svg`, `.png`, `.pdf`, `.dxf`) from **plot dimensions + room names**, structured JSON specifications, or dataset entries.

Built purely with **computational geometry, constraint programming, graph topology, and vector drafting**—no machine learning, diffusion, or computer vision models are used.

---

## Demo Output

Generated deterministically from a text prompt (`35x55`, front-open row plot):

```bash
python scripts/generate.py \
  --plot "35x55" \
  --rooms "2 bedrooms, living room, dining room, kitchen, lobby, store, pooja, 2 toilets, ots, stairs, porch" \
  --open-sides front \
  --name demo_floorplan
```

<p align="center">
  <img src="docs/demo_floorplan.png" alt="Generated 35x55 2D CAD Floor Plan Demo" width="520" />
</p>

---

## Key Features

- **Plot + Room Names Mode:** Pass only `"40x50"` and `"2 bedrooms, kitchen, living room, lobby, 2 toilets, store, ots, staircase, porch"` to synthesize a complete layout automatically.
- **Half-Inch Integer Source Model:** `1 unit = 0.5 inch` (`24 units/ft`) eliminates floating-point drift across solver constraints, `clear_internal` room dimensions, and `4.5"`/`9"` walls.
- **Centralized Architectural Rules Engine:** Configurable catalog of **11 residential room types** (`bedroom`, `kitchen`, `living_room`, `dining_room`, `store`, `toilet`, `puja`, `ots`, `porch`, `lobby`, `staircase`), **5 typed relationships** (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`, `ADJACENCY`, `WINDOW_CONNECTION`, `VENTILATION_CONNECTION`), **`LOBBY`-first direct hub connectivity** (direct `D1`/`D2` doors to `KITCHEN`, `DINING ROOM`, `LIVING ROOM`, and every `BED ROOM`, with a solid `4.5"` wall between `KITCHEN` and `DINING ROOM` when `LOBBY` is present, and `OPEN_ARCH_CONNECTION` fallback when `LOBBY` is absent), **Option A** wet-room separation (`Bedroom ↔ Toilet` shared wall without adjacent toilets), and plain-English imperial errors/warnings.
- **Universal Void Shaping & Interior-Hole Elimination (`shaping.py`):** 4-pass post-solve pipeline that flattens narrow slivers (including Option A `<= 3'-0"` outer-edge sliver closing without full-width hogging), expands `O.T.S.` lightwells, absorbs corner pockets into L-shaped/stepped `RoomRect` wings for allowed spaces (`lobby`, `living_room`, `porch`) while keeping the primary core rectangle labeled, and absorbs trapped interior dead pockets strictly into adjacent requested rooms without inventing unrequested `O.T.S.` rooms.
- **True Exterior Reachability & Perimeter Sealing (`geometry.py`):** Distinguishes outdoor open air (`open_sides`) from enclosed interior pockets so trapped gaps never receive fake `9"` external walls or fake `V`/`W` windows, while sealing continuous `9"` neighbor perimeter walls along closed plot sides.
- **Open Staircase Porch/Lobby Integration:** Automatically converts shared walls between `STAIRCASE` and `open_stair_threshold_types` (`porch`, `lobby`, `living_room`) into dashed `OPEN_THRESHOLD` openings.
- **CAD Visual Polish:** Solid black filled internal & external walls (`wall_fill_color: "#000000"`), double-leaf inward **Main Gate + driveway `RAMP UP`**, `O.T.S.` lightwell diagonals, smart gate-clear porch labels, compact utility door-tag placement, proportional sizing for larger plots, and `AREA = ... SQFT` footer across `SVG`, `PNG`, `PDF`, and `DXF`.
- **Strict Pipeline Separation & Determinism:** Layout solving (`OR-Tools`, `num_search_workers: 1`), void shaping (`shaping.py`), topology (`NetworkX`), polygon geometry (`Shapely`), symbols, SVG/DXF rendering (`drawsvg` / `ezdxf` consuming the unified `SymbolBundle`), and multi-format export (`CairoSVG`) are strictly decoupled.
- **Zero-Hardcoding Config (`configs/default_rules.json`):** Room catalog (`max_dimension` caps, aspect ratios, zones), aliases, relationship templates, zone bands, opening/door tags, solver weights/sizes (`sqft_var` area rewards, `min_non_adjacent_gap_units: 144`), rendering styles, and Web UI presets are all driven by config.
- **Party-Wall / `open_sides` Compliance:** Defaults to `["front"]` (typical Indian row-house plot; overridable via `--open-sides` or UI checkboxes) so windows/ventilators are never placed on neighbor party walls, emitting non-blocking advisory warnings when interior plots lack exterior walls (`enforce_window_constraints: false`).
- **Interactive Local Web UI & Dataset Tooling:** Built-in browser studio (`scripts/run_ui.py`) for testing layouts, inspecting room schedules, and downloading `PNG`, `SVG`, `PDF`, and `DXF` with isolated per-`plan_id` export caching, plus dataset auditing via `scripts/label_dataset.py`.

---

## Tech Stack

| Layer | Library | Responsibility |
| :--- | :--- | :--- |
| Schema & Validation | `pydantic` | Input specs, integer coordinate enforcement, validation reports |
| Topology | `networkx` | Room connectivity graph & physical reachability checks |
| Layout Solver | `ortools` (CP-SAT) | Non-overlapping 2D room placement, wall-gap accounting, zoning |
| 2D Geometry | `shapely` | Unified L/T wall bodies, outdoor reachability, hole elimination, door/window cutouts |
| Vector Drafting | `drawsvg` | Pure SVG CAD rendering (walls, door swings, windows, stairs, dims) |
| Raster / Print Export | `cairosvg` | High-DPI `PNG` and `PDF` export |
| CAD Export | `ezdxf` | AutoCAD `R2010` layered `.dxf` export |
| Testing | `pytest` | Unit, geometry, topology, solver, integration, and Web UI tests |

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
  --rooms "2 bedrooms, kitchen, living room, lobby, 2 toilets, store, ots, staircase, porch" \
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
python scripts/run_ui.py --port 8000
```
Open **`http://127.0.0.1:8000`** in your browser *(if port `8000` is already in use, check with `ss -tulpn | grep 8000` or pass `--port 8001`)*.

### 5. Audit Dataset Entries (Optional)
```bash
python scripts/label_dataset.py --dry-run
```

### 6. Run Tests
```bash
pytest -v
```
*(Runs all **53 tests** across 10 test modules.)*

---

## Project Structure

```text
├── .github/workflows/ci.yml         # GitHub Actions pytest CI
├── configs/default_rules.json       # Configurable room catalog, solver weights, style & UI defaults
├── dataset_518.json                 # Annotated residential reference dataset
├── docs/
│   └── demo_floorplan.png           # Sample rendered 35' x 55' CAD floor plan for README
├── scripts/
│   ├── generate.py                  # CLI (--plot/--rooms, --id, --interactive, --open-sides, --flex)
│   ├── label_dataset.py             # Stages 1-3 dataset validator/labeler (--dataset, --dry-run)
│   └── run_ui.py                    # Local Web UI server (--host, --port)
├── src/floorplan_gen/
│   ├── units.py                     # Half-inch integer measurement utilities
│   ├── schema.py                    # Pydantic models (incl. RoomRect, SolvedRoom.rects, StyleConfig)
│   ├── rules/                       # Architectural Rules Engine (catalog, relationships, zoning, engine)
│   ├── topology.py                  # NetworkX reachability & ventilation graph
│   ├── solver.py                    # OR-Tools CP-SAT layout solver
│   ├── shaping.py                   # 4-pass sliver flattening, L-wing absorption, & hole elimination
│   ├── validation.py                # Layout & Geometry validation gates
│   ├── geometry.py                  # Shapely polygon walls, outdoor checks, & opening cutouts
│   ├── symbols.py                   # CAD symbols (doors, windows, stairs, main gate + ramp, dims, labels)
│   ├── renderer_svg.py              # Passive SVG renderer (black/configurable wall fills & thresholds)
│   ├── renderer_dxf.py              # DXF CAD exporter
│   ├── exporter.py                  # 9-stage pipeline & SVG/PNG/PDF/DXF exporter
│   ├── input_parser.py              # Plot + room-names prompt parser
│   ├── dataset_adapter.py           # Dataset JSON -> PlotSpec adapter
│   └── web_ui.py                    # Local HTTP Web UI & API (/api/config, /api/generate, /api/export)
└── tests/                           # 53 unit, geometry/L-shape, solver, integration, prompt, & Web UI tests
```
