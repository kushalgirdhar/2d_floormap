# Non-ML 2D Architectural Floor Plan Generator — Complete Plan, Libraries & Implementation Guide

## 1. Project Overview & End Goal

This project is a **100% deterministic, zero-ML Python system** inside `/home/kushalgirdhar/Desktop/FloorPlan_200_Dataset` that generates technically accurate **2D Indian residential CAD floor plans** (`.svg`, `.png`, `.pdf`, and `.dxf`) from:
1. **Plot dimensions + room names only** (e.g., `"25x50"` + `"2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch"`),
2. **Structured programmatic `PlotSpec` objects**, or
3. **Existing JSON dataset entries** (matching `dataset_200_clean.json` structure)—using `floorplan_000378`, `floorplan_000477`, and `floorplan_000511` as visual and dimensional references.

**No machine learning, deep learning, image-generation, or computer vision models are used anywhere.**

### System Prerequisites
- **Python:** `3.12.15` inside `.venv` (managed via `uv`; `requires-python >= 3.10` in [pyproject.toml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/pyproject.toml))
- **Rasterization & Typography:** `libcairo2` (used by `cairosvg`) and system serif fonts (`Liberation Serif`, `DejaVu Serif`, `Times New Roman`) for CAD labels

### Three Decoupled Capabilities
1. **Architectural Rules Engine:** Centralizes configurable room types, minimum sizes, relationship types, zoning bands, ventilation requirements, and mandatory vs. preferred validation rules.
2. **Layout & Geometry Engine:** Validates connectivity graphs (`NetworkX`), solves non-overlapping room coordinates in integer half-inch units (`OR-Tools` CP-SAT), and builds deduplicated walls and openings (`Shapely`).
3. **Rendering & Export Engine:** Converts finalized geometry and CAD symbols into pure SVG (`drawsvg`) and exports identical models to `PNG`, `PDF` (`CairoSVG`), and `DXF` (`ezdxf`).

---

## 2. Which Library Solves Which Problem (Point-by-Point)

| Library (Installed Version) | Problem Solved | Where Used | Strictly Prohibited From |
| :--- | :--- | :--- | :--- |
| **`pydantic` (`2.14.4`)** | **Input & Data Model Validation.** Enforces exact schema types, unique room IDs, strict integer-only half-inch source coordinates, and structured error/warning models. | `schema.py` | Layout solving, geometry booleans, or rendering. |
| **`networkx` (`3.7`)** | **Room Relationship & Accessibility Graph.** Models rooms as nodes and typed relationships as edges; checks physical reachability strictly over walkable edges (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`), never treating `ADJACENCY` or `VENTILATION_CONNECTION` as walkable access. | `topology.py` | Deciding pixel/inch coordinates or drawing walls. |
| **`ortools` (`9.15.6755`, CP-SAT)** | **Deterministic 2D Space Allocation.** Solves exact non-overlapping `(x, y, width, length)` boxes in half-inch integer units, enforces wall-gap spacing (`9` internal, `18` external, `0` open arch), shared-wall contact spans for doors/vents, wet-room separation (`min_non_adjacent_gap_units = 144`), `Bedroom ↔ Toilet` pairing, `sqft_var` space utilization, aspect ratio / `max_dimension` caps, proportional auto-sizing, and zone alignment (`num_search_workers = 1`). | `solver.py` | Defining architectural rules independently or emitting SVG/PNG/DXF commands. |
| **`shapely` (`2.2.0`)** | **2D Computational Geometry & Void Shaping.** Converts solved room rectangles (and multi-rect L-wings in `shaping.py`) into room polygons, absorbs usable leftover voids (`>= 3'-0"`), unifies wall bodies (`unary_union`) to merge L/T-junctions seamlessly, preserves interior holes (`PolygonWithHoles`), carves physical door/window gaps (`difference`), and validates polygon integrity and zero intersections. | `shaping.py`, `geometry.py`, `validation.py` | Moving core room dimensions outside flex rules or drawing SVG/DXF. |
| **`drawsvg` (`2.5.1`)** | **Pure Vector CAD Drafting (SVG).** Draws pure white paper backgrounds, solid black filled double-line walls (`wall_fill_color: "#000000"`, `evenodd` fill rule preserving holes), dashed open thresholds/overhangs/arches, door swing arcs, blue multi-line windows, staircases, Main Gate + driveway `RAMP UP`, serif labels, `AREA = ... SQFT` footer, and outer dimension chains. | `renderer_svg.py` | Deciding room positions, altering dimensions, modifying wall thickness, or changing connectivity. |
| **`cairosvg` (`2.9.1`)** | **High-DPI Raster & Print Export.** Converts the finalized SVG byte stream into crisp white-background `PNG` (`scale=2.0`) and vector `PDF` documents. | `exporter.py`, `web_ui.py` | Modifying vector geometry. |
| **`ezdxf` (`1.4.5`)** | **AutoCAD-Compatible DXF Export.** Exports the exact same `GeometryArtifacts` to layered `.dxf` (`R2010`) with `WALLS`, `DOORS`, `WINDOWS`, `STAIRS`, `DIMENSIONS`, and `LABELS` layers (converting Y-down SVG coordinates to CAD Y-up coordinates). | `renderer_dxf.py` | Independent layout or geometry decisions. |
| **`pytest` (`9.2.0`)** | **Automated Verification.** Runs unit tests across every layer plus the `25' × 50'` residential integration test and Web UI handler tests. | `tests/*.py` | N/A (Test runner). |
| **Python Stdlib (`http.server`, `re`, `json`, `argparse`)** | **CLI, Prompt Parsing, & Local Web UI.** Parses imperial measurements and room-name lists, runs CLI commands, and serves the zero-dependency interactive Web Testing UI (`ThreadingHTTPServer`). | `units.py`, `input_parser.py`, `web_ui.py`, `scripts/*.py` | N/A |

### Detailed Library-by-Library Breakdown

1. **`pydantic` (`2.14.4`) — Schema & Integer Data Validation (`schema.py`)**
   - **Problem Solved:** Guarantees that every input spec, room placement, wall, door, window, and validation report has valid types, positive dimensions, unique room IDs, and **strictly integer half-inch source coordinates** with zero floating-point drift.
   - **How It Works in Code:**
     - Data models inherit from `BaseModel` (`PlotSpec`, `RoomRequirement`, `SolvedRoom`, `WallSegment`, `DoorOpening`, `WindowOpening`, `SolvedLayout`, `GeometryModel`, `ValidationReport`).
     - `Field(gt=0)` / `Field(ge=0)` enforces valid dimensions and non-negative coordinates.
     - `@field_validator(..., mode="before")` invokes `_require_int()` to reject `float` or `bool` values on all source coordinates and wall thicknesses.
     - `@model_validator(mode="after")` (`_unique_room_ids`) rejects duplicate room IDs in `PlotSpec`.
   - **Prohibited From:** Solving room coordinates, computing polygons, or drawing SVG/PNG.

2. **`networkx` (`3.7`) — Room Connectivity & Walkability Graph (`topology.py`)**
   - **Problem Solved:** Determines **which rooms connect to which** before any geometry is solved—and strictly separates **physical walkability** (doors/arches) from **non-walkable relationships** (shared walls, windows, or ventilator shafts) so a toilet touching `O.T.S.` is never treated as walkable through the shaft.
   - **How It Works in Code:**
     - `TopologyBuilder.build()` creates two graphs:
       1. `full_graph = nx.MultiGraph()` storing all 5 `RelationshipType` edges (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`, `ADJACENCY`, `WINDOW_CONNECTION`, `VENTILATION_CONNECTION`).
       2. `walkable_graph = nx.Graph()` storing **only** `DOOR_CONNECTION` and `OPEN_ARCH_CONNECTION`.
     - Runs `nx.node_connected_component(walkable_graph, entry)` starting from entrance priority (`porch` → `verandah` → `drawing_room` → `lobby` → `living_room` → `corridor`) and flags any `requires_access=True` room outside that component as `ROOM_UNREACHABLE`.
   - **Prohibited From:** Computing `(x, y)` coordinates or wall thicknesses.

3. **`ortools` (`9.15.6755`, CP-SAT) — Deterministic 2D Layout Constraint Solver (`solver.py`)**
   - **Problem Solved:** Packs all room rectangles inside the plot (`25' × 50'` = `600 × 1200` half-inch units) with **zero overlaps**, exact wall gaps, valid door/window contact spans, aspect-ratio caps, and front/central/rear zoning via integer constraint programming.
   - **How It Works in Code:**
     - `cp_model.CpModel()` creates integer decision variables `x, y, w, l` (`NewIntVar`) per room.
     - Enforces non-overlap via 4 boolean direction literals (`b_left`, `b_right`, `b_above`, `b_below`) + `AddBoolOr` with per-pair `gap` (`9` units for `4.5"` internal walls, `0` for `OPEN_ARCH_CONNECTION`), plus `min_non_adjacent_gap_units = 144` (`6'-0"`) between same-type restricted rooms (`toilet`, `bathroom`, `puja`, `kitchen`, `store`) unless penalized (`same_type_touch_penalty = 2000`).
     - Links relationship contact indicators (`tl, tr, ta, tb`) via `AddImplication`, linearized overlap spans `ov_x, ov_y >= min_span`, and `wall_partner_rules` (`wall_partner_miss_penalty = 1500` for `Toilet ↔ Bedroom`).
     - Softly penalizes missing ventilation/natural light (`ventilation_miss_penalty = 300`, or hard-enforces when `enforce_window_constraints = true`) across exterior edges on `spec.open_sides`, `O.T.S.`/`LAWN`, or open-side-connected providers.
     - Computes `area_scale` from `solver.default_proportional_sizes` when room sizes are omitted, maximizes 2D area (`sqft_var` with `space_fill_reward = 24`, `secondary_space_fill_reward = 20`, `ots_space_fill_reward = 6`), enforces optional `max_dimension` caps, and centers `HALL` primary hubs (`center_hub_weight = 3`).
     - Runs `cp_model.CpSolver()` deterministically (`random_seed = 42`, `num_search_workers = 1`, `10.0s` default timeout).
   - **Prohibited From:** Defining architectural rules independently or emitting SVG/PNG/DXF.

4. **`shapely` (`2.2.0`) — 2D Wall Unions, Junctions & Opening Cutouts (`geometry.py`, `validation.py`)**
   - **Problem Solved:** Overlapping wall ends at **L-junctions and T-junctions** create double strokes, and doors/windows must physically carve gaps out of solid walls. Shapely handles all 2D boolean geometry and spatial validation.
   - **How It Works in Code:**
     - `GeometryBuilder` converts deduplicated `WallSegment` rectangles into float inches (`units_to_inches`), merges all solid walls with `shapely.ops.unary_union(wall_boxes)`, and carves door/window openings via `.difference(unary_union(opening_cuts))`.
     - Extracts both `g.exterior.coords` and `g.interiors` into `PolygonWithHoles` so closed wall loops render both outer and inner wall lines cleanly.
     - `validate_geometry_gate()` uses `box()`, `.is_valid`, `.covers()`, and `.intersection(pb).area > 1e-6` to prove zero room overlaps and valid plot containment.
   - **Prohibited From:** Moving rooms or modifying solver dimensions.

5. **`drawsvg` (`2.5.1`) — Passive Vector CAD Drafting (`renderer_svg.py`)**
   - **Problem Solved:** Converts finalized `GeometryArtifacts` and `SymbolBundle` primitives into crisp, resolution-independent **SVG** CAD drawings.
   - **How It Works in Code:**
     - `draw.Drawing(...)` sets up the canvas (proportional padding with extra clearance for bottom Main Gate + Ramp, `scale_px_per_inch = 1.8`) with a `#FFFFFF` background.
     - `draw.Path(fill=st.wall_fill_color, fill_rule="evenodd", stroke=st.wall_stroke_color, stroke_width=1.25)` draws merged solid black-filled wall bodies (`#000000`) including inner hole rings and crisp door/window cutouts.
     - `path.M(...)` + `path.A(...)` draws 90° circular door swing arcs and Main Gate inward double-leaf arcs; `draw.Line` draws dashed open staircase thresholds/overhangs/arches, blue triple-line windows, staircase treads/winders/`UP` arrow, `RAMP UP` driveway steps, and outer dimension ticks; `draw.Text` draws auto-scaled serif room labels (`Liberation Serif, DejaVu Serif, Times New Roman, serif`) and `AREA = ... SQFT` footer.
   - **Prohibited From:** Deciding room positions, wall thicknesses, connectivity, or sizes.

6. **`cairosvg` (`2.9.1`) — High-DPI Raster & Print Export (`exporter.py`, `web_ui.py`)**
   - **Problem Solved:** `drawsvg` outputs `.svg` vector markup, not raster `.png` images or `.pdf` documents. `cairosvg` (backed by `libcairo2`) rasterizes the SVG with anti-aliased lines and system serif typography.
   - **How It Works in Code:**
     - `cairosvg.svg2png(bytestring=svg_bytes, background_color="white", scale=2.0)` produces crisp white-background PNGs.
     - `cairosvg.svg2pdf(bytestring=svg_bytes)` produces print-ready PDFs from the exact same SVG stream.
   - **Prohibited From:** Altering geometry or layout styling.

7. **`ezdxf` (`1.4.5`) — AutoCAD-Compatible `.dxf` Export (`renderer_dxf.py`)**
   - **Problem Solved:** Enables opening and editing generated plans in CAD software (AutoCAD, LibreCAD, QCAD) rather than static images only.
   - **How It Works in Code:**
     - `ezdxf.new(dxfversion="R2010")` creates 6 standard CAD layers (`WALLS`, `DOORS`, `WINDOWS`, `STAIRS`, `DIMENSIONS`, `LABELS`).
     - Flips Y-coordinates (`plot_length_in - y_in`) from top-left SVG Y-down into CAD Y-up coordinates, and writes `add_lwpolyline()` for walls/holes, `add_line()` + `add_arc()` for doors, `add_line()` for windows, and `add_text()` for labels and plot dimensions.
   - **Prohibited From:** Making independent layout or geometry decisions.

8. **`pytest` (`9.2.0`) — Automated Multi-Layer Verification (`tests/*.py`)**
   - **Problem Solved:** Verifies every invariant across **10 test files (43 tests)**: half-inch conversions, minimum size rejection, adjacency vs. walkability separation, `HALL` hub centering & Option A toilet wiring, OR-Tools non-overlap, L-shaped void absorption & sliver flattening, `40×50`/`40×60` void-free layout coverage, Shapely shared-wall deduplication & `OPEN_THRESHOLD` staircases, black wall fill + Main Gate/Ramp symbols, door fit checks, `25' × 50'` integration, prompt parsing, dataset auditing, and Web UI export handlers—both locally and in GitHub Actions CI.

9. **Python Standard Library (`http.server`, `re`, `json`, `argparse`) — Parsing, CLI & Web UI (`units.py`, `input_parser.py`, `web_ui.py`, `scripts/*.py`)**
   - **Problem Solved:**
     - `re`: Deterministically parses imperial measurements (`10'-10½"`) and free-text room lists (`"2 bedrooms, kitchen..."`) with zero NLP/LLM models.
     - `json`: Loads `default_rules.json`, dataset entries, and HTTP JSON payloads.
     - `argparse`: Drives CLI flags (`--plot`, `--rooms`, `--id`, `--interactive`, `--flex`).
     - `http.server` (`ThreadingHTTPServer`, `BaseHTTPRequestHandler`): Serves the zero-dependency interactive browser UI and `/api/generate` + `/api/export/<fmt>` endpoints.

---

## 3. Core Measurement, Coordinate & Geometry Standards

### A. Half-Inch Integer Unit Model ([units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/units.py))
- **Base scale:** `1 unit = 0.5 inch`, `UNITS_PER_INCH = 2`, `UNITS_PER_FOOT = 24`.
- **Exact conversions used throughout solver & source model:**
  - `1 ft` = `24` units
  - `4.5"` interior partition wall = `9` units
  - `9"` exterior wall = `18` units
  - `10'-9"` = `258` units
  - `10'-10½"` (seen in `floorplan_000378`) = `261` units
  - `25'` = `600` units; `50'` = `1200` units
- **Floating-point isolation:** All source models (`PlotSpec`, `SolvedRoom`, `WallSegment`, `DoorOpening`, `WindowOpening`) reject non-integer values via `_require_int()`. Conversion to float inches via `units_to_inches(u)` occurs **only** at the Shapely/SVG/DXF boundary.

### B. Global Coordinate Convention
- **Origin `(0, 0)`:** Top-left corner of the plot.
- **X-axis:** Left → Right (`0` to `plot_width`).
- **Y-axis:** Top → Bottom (`0` to `plot_length`).
  - Rear / Private rooms (`Bedroom`, rear `Toilet`, `Wardrobe`) align toward low `Y` (top).
  - Central / Living / Service rooms (`Lobby`, `Hall`, `Kitchen`, `Dining`, `Store`, `O.T.S.`, `Puja`) align in middle `Y`.
  - Front / Entrance spaces (`Porch`, `Verandah`, `Drawing Room`) align toward high `Y` (bottom).
  - In `renderer_dxf.py`, Y is flipped (`plot_length_in - y_in`) only at DXF export time for CAD Y-up compatibility.

### C. `clear_internal` Room Convention & Wall-Gap Accounting
- Every `SolvedRoom` stores `dimension_type = "clear_internal"` (`x`, `y`, `width`, `length`).
- To ensure walls never steal space from clear room dimensions:
  - Enclosed rooms reserve `external_wall_thickness` (`18` units = `9"`) inside plot boundaries.
  - Adjacent rooms with solid partitions enforce a separation gap of `internal_wall_thickness` (`9` units = `4.5"`) in `solver.py`.
  - Adjacent spaces joined by `OPEN_ARCH_CONNECTION` allow `0` gap (creating an `OPEN_THRESHOLD` dashed line instead of a solid wall).
  - `GeometryBuilder` generates **one single `WallSegment` (`WallKind.SHARED`)** per adjacent room pair—never duplicate overlapping walls.

---

## 4. Architectural Rules Engine Details (`configs/default_rules.json` & `src/floorplan_gen/rules/`)

### A. Room Classification (3 Categories, 20 Room Types)
| Category | Supported `RoomType` Values | Key Configurable Properties |
| :--- | :--- | :--- |
| **`enclosed`** | `bedroom`, `kitchen`, `drawing_room`, `living_room`, `dining_room`, `store`, `toilet`, `bathroom`, `puja`, `wardrobe`, `study` | `minimum_width`, `minimum_length`, `max_dimension`, `preferred_aspect_ratio_max`, `requires_access`, `requires_natural_light`, `requires_ventilation`, `preferred_zones`, `mandatory_zones`, `door_width`, `window_width`, `label_prefix` |
| **`open`** | `ots`, `porch`, `verandah`, `balcony`, `utility`, `lawn` | `provides_ventilation: true`; `ots`/`lawn` have `is_open_to_sky: true`; `ots` has `requires_access: false` and acts as internal daylight/ventilation shaft |
| **`circulation`** | `lobby` *(also `HALL`)*, `corridor`, `staircase` | Connects entrance/living/private zones; `staircase` renders treads, winders, and `UP` arrow (with dashed `OPEN_THRESHOLD` when bordering `open_stair_threshold_types`) |

*(All minimums and defaults live in [default_rules.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/configs/default_rules.json) and can be overridden via `RoomCatalog.with_overrides()` rather than treated as hardcoded universal building codes.)*

### B. Room Relationship Types (`RelationshipType`)
1. **`DOOR_CONNECTION`** — Physical walkable door opening (`D1`/`D2`/`D3` with swing arc).
2. **`OPEN_ARCH_CONNECTION`** — Walkable cased/dashed arch opening (`O` tag, `0` wall gap allowed).
3. **`ADJACENCY`** — Shared boundary without physical walkability.
4. **`WINDOW_CONNECTION`** — Natural light/air opening (`W`/`KW`) to exterior or `O.T.S.`.
5. **`VENTILATION_CONNECTION`** — Ventilator opening (`V`), e.g. `Toilet ↔ O.T.S.` (does **not** grant physical access).

### C. Building Zones (`ZoneName` & `ZoneConfig` Depth Bands)
Normalized `[0.0, 1.0]` Y-bands along plot depth (top `0.0` = rear, bottom `1.0` = front):
- `rear`: `(0.0, 0.42)`
- `central`: `(0.25, 0.78)`
- `front`: `(0.60, 1.0)`
- `private`: `(0.0, 0.55)`
- `public`: `(0.35, 1.0)`
- `service`: `(0.15, 0.80)`
Zones act as soft constraints by default (`preferred_zones`) and become hard solver bounds when added to `mandatory_zones`.

### D. Validation Error & Warning Codes
- **Input & Rules (`rules/engine.py`):**
  - *Errors:* `EMPTY_ROOMS`, `BELOW_MIN_DIMENSIONS`, `EXCEEDS_PLOT_DIM`, `AREA_EXCEEDS_PLOT`, `UNKNOWN_REL_ROOM`, `MISSING_ROOM`, `OUT_OF_PLOT_BOUNDS`, `SOLVED_BELOW_MIN`, `DIMENSION_MODIFIED`, `MANDATORY_ZONE_VIOLATION`, `ROOM_OVERLAP`, `RELATIONSHIP_UNSATISFIED`, `VENTILATION_MISSING` *(only when `enforce_window_constraints: true`)*
  - *Warnings:* `NO_CIRCULATION_HUB`, `PREFERRED_ZONE_MISS`, `PREFERRED_REL_UNSATISFIED`, `VENTILATION_MISSING` *(when `enforce_window_constraints: false`)*, `SAME_TYPE_SHARED_WALL` *(Option B fallback on tight plots)*
- **Topology (`topology.py`):**
  - *Errors:* `TOPOLOGY_UNKNOWN_NODE`, `ROOM_UNREACHABLE`
- **Geometry Gate (`validation.py`):**
  - *Errors:* `INVALID_ROOM_POLYGON`, `ROOM_OUTSIDE_PLOT`, `GEOMETRY_ROOM_OVERLAP`, `INVALID_WALL_BOUNDS`, `INVALID_WALL_POLYGON`, `DUPLICATE_WALL`, `ORPHAN_DOOR`, `DOOR_OUTSIDE_WALL`, `ORPHAN_WINDOW`, `WINDOW_OUTSIDE_WALL`, `OPENING_COLLISION`, `MISSING_MANDATORY_DOOR`, `MISSING_REQUIRED_WINDOW` *(error if `enforce_required_windows=True`, warning otherwise)*

---

## 5. Nine-Stage Application Architecture & File Inventory

```text
USER INPUT (Prompt / JSON / dataset_200_clean.json)
    │
    ▼
1. INPUT PARSING & VALIDATION (units.py, input_parser.py, dataset_adapter.py, schema.py)
    │
    ▼
2. ARCHITECTURAL RULES ENGINE (configs/default_rules.json, rules/*.py)
    │
    ▼
3. ROOM RELATIONSHIP / TOPOLOGY (topology.py — NetworkX)
    │
    ▼
4. LAYOUT SOLVER & VOID SHAPING (solver.py — OR-Tools CP-SAT, shaping.py — L-shapes & sliver flattening)
    │
    ▼
5. LAYOUT VALIDATION GATE (validation.py::validate_layout_gate)
    │
    ▼
6. POLYGON GEOMETRY GENERATION + VALIDATION GATE (geometry.py — Shapely, validation.py::validate_geometry_gate)
    │
    ▼
7. ARCHITECTURAL SYMBOLS (symbols.py — Doors, Windows, Stairs, Main Gate + Ramp, Dims, Labels)
    │
    ▼
8. PURE SVG RENDERING (renderer_svg.py — drawsvg, solid black walls)
    │
    ▼
9. MULTI-FORMAT EXPORT (exporter.py — CairoSVG PNG/PDF + renderer_dxf.py ezdxf DXF)
```

### Complete Module Inventory
- **Configuration, Dataset & Packaging**
  - [default_rules.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/configs/default_rules.json): Configurable defaults for walls (`18`/`9`), openings (`main_door_width: 84`, `room_door_width: 72`, `service_door_width: 60`, `arch_opening_width: 120`, `window_width: 96`, `ventilator_width: 48`, `enforce_window_constraints: false`), all **20 room types** (including `max_dimension` caps on `store`, `toilet`, `bathroom`, `puja`, `ots`), `shape_flexible_room_types`, `open_stair_threshold_types`, solver weights, `wall_fill_color: "#000000"`, Main Gate + Ramp config, and UI presets.
  - [dataset_518.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/dataset_518.json), [pyproject.toml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/pyproject.toml), [requirements.txt](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/requirements.txt), [.gitignore](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.gitignore), [LICENSE](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/LICENSE), [ci.yml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.github/workflows/ci.yml), [README.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/README.md), [PROJECT_FLOW.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/PROJECT_FLOW.md).
- **Source Package (`src/floorplan_gen/`)**
  - [__init__.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/__init__.py): Package version metadata.
  - [units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/units.py): Imperial parser (`parse_imperial`, `parse_dimension_pair`), formatter (`format_imperial`, `format_dimension_pair`), integer converters, and `units_to_sqft`.
  - [schema.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/schema.py): Enums and Pydantic models (`PlotSpec`, `RoomRequirement`, `RoomRect`, `SolvedRoom` with `rects`/`all_rects`, `WallSegment`, `DoorOpening`, `WindowOpening`, `StaircaseSpec`, `SolvedLayout`, `GeometryModel`, `ValidationReport`, `StyleConfig`, `SolverConfig`, etc.).
  - [rules/catalog.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/catalog.py): `RoomCatalog` loader with `from_file()` and `with_overrides()`.
  - [rules/relationships.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/relationships.py): `infer_default_relationships()` with `HALL` primary hub priority, duplicate walkable edge prevention, and Option A wet-room wiring.
  - [rules/zoning.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/zoning.py): `ZoneConfig` and `evaluate_zone_bounds()`.
  - [rules/engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/engine.py): `ArchitecturalRulesEngine` separating mandatory errors from soft warnings, multi-rect `_shared_wall_span()`, and plain-English imperial feedback.
  - [topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/topology.py): `TopologyBuilder` checking entrance reachability strictly over walkable edges.
  - [solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py): `LayoutSolver` (deterministic OR-Tools CP-SAT) calling `shape_layout_voids()` before returning.
  - [shaping.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/shaping.py): 3-pass universal void absorption & sliver flattening engine (`shape_layout_voids`) turning eligible leftover spaces into L-shaped/stepped `RoomRect` wings.
  - [validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py): `validate_layout_gate`, multi-rect `validate_geometry_gate`, and `ValidationGateError`.
  - [geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py): `GeometryBuilder` extracting oriented boundary edges across L/stepped polygons, creating dashed `OPEN_THRESHOLD` staircase openings, deduplicating walls, and generating Shapely `PolygonWithHoles`.
  - [symbols.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/symbols.py): Independent CAD symbol drawers including Main Gate + `RAMP UP`, smart gate-clear labels, adaptive staircases, and `AREA = ... SQFT` footer.
  - [renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py): Passive `SVGRenderer` with black/configurable `wall_fill_color`.
  - [renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py): Layered `DXFRenderer`.
  - [exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py): `FloorPlanPipeline` orchestrating stages 1–9 and `export_all()` (`svg`, `png`, `pdf`, `dxf`).
  - [dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/dataset_adapter.py): Dataset JSON → `PlotSpec` adapter.
  - [input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/input_parser.py): Free-text plot dimensions and room names parser (`build_spec_from_prompt`).
  - [web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py): Interactive browser UI + `/api/config`, `/api/generate`, and `/api/export/<plan_id>/<fmt>` HTTP handlers.
- **Scripts (`scripts/`)**
  - [generate.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/generate.py): CLI supporting `--plot`/`--rooms`, `--id`, `--interactive`, `--open-sides`, and `--flex`.
  - [label_dataset.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/label_dataset.py): Dataset audit CLI (`--dataset`, `--dry-run`) checking Stages 1–3 and marking invalid entries `"status": "rejected"`.
  - [run_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/run_ui.py): Starts the local testing Web UI server (`--host`, `--port`).

---

## 6. Deep Engineering Details by Subsystem

### A. Input & Dataset Parsing (`input_parser.py` & `dataset_adapter.py`)
1. **Free-Text Plot & Room Name Parser ([input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/input_parser.py))**
   - `parse_plot_dimensions()`: Accepts `"25x50"`, `"25ft x 50ft"`, or `"25'-0\" x 50'-0\""`. Bare numbers without units (`'`, `"`, `ft`) default to **feet**.
   - `parse_room_names()`: Splits on `,`, `;`, or newlines; supports optional leading counts (`"2 bedrooms"` → `bedroom_1`, `bedroom_2`), optional trailing dimensions (`"bedroom 12x13"`), and plural normalization (`"toilets"` → `"toilet"` while preserving `"ots"`).
   - Matches 48 ordered aliases in `_ROOM_ALIASES` (e.g., `master bedroom` → `M.BEDROOM`, `drawing room`/`drg.room` → `DRG.ROOM`, `hall` → `RoomType.LOBBY` labeled `HALL`, `pooja`/`puja` → `POOJA`, `portico`/`parking` → `PORCH`, `open to sky`/`ots` → `O.T.S.`).
   - Rooms without explicit dimensions automatically receive `allow_dimension_flex=True`.
2. **Dataset Adapter ([dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/dataset_adapter.py))**
   - `entry_to_plot_spec()`: Reads `plot_dimensions`, `room_dimensions`, `open_sides` (default `["front"]`), `floor`, and `caption` from JSON entries, while refusing entries marked `"status": "rejected"`.
   - Automatically appends a `STAIRCASE` (`allow_dimension_flex=True`) if `"staircase"` appears in `caption` and no staircase key was present in `room_dimensions`.
   - Defaults dataset path resolution via `configs/default_rules.json` (`dataset_518.json`, then `dataset_200_clean.json`).

### B. OR-Tools CP-SAT Layout Solver Mathematics ([solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py))
- **Solver Configuration (`SolverConfig` in `configs/default_rules.json`):** `max_time_in_seconds = 10.0` (default), `num_search_workers = 1`, `random_seed = 42` (100% deterministic single-worker output).
- **Boundary Rules:**
  - `x` constrained within `[ext_t, plot_w - ext_t]`.
  - `y` constrained within `[ext_t, plot_l]` for front open spaces (`front_open_room_types`), and `[ext_t, plot_l - ext_t]` for all enclosed/circulation spaces.
  - Entry porches (`RoomType.PORCH`) are anchored to `front` (or an open exterior side) so they cannot be sealed inside the building.
- **Exact vs. Flexible Sizing:**
  - *Strict dimensions (`allow_dimension_flex=False`):* Uses boolean `rot_var` to allow exact `(tw, tl)` or 90°-rotated `(tl, tw)` without altering room area (`rotation_penalty = 20`).
  - *Flexible / Name-only mode:* Enforces `minimum_width × minimum_length` (via `ori` boolean), optional `max_dimension` bounds on compact types (`store`, `toilet`, `bathroom`, `puja`, `ots`), and linear aspect-ratio ceiling `2*w <= ar_num*l` and `2*l <= ar_num*w` where `ar_num = max(2, round(preferred_aspect_ratio_max * 2))`. Flexible unspecified staircases are capped at `staircase_max_width × staircase_max_length` (`264 × 288`).
- **Proportional Auto-Sizing (when user omits room dimensions):**
  - Baseline dimensions loaded from `solver.default_proportional_sizes` in `configs/default_rules.json` (`20` room types including `study` and `lawn`).
  - Computes `usable_area = (plot_w - 2 * ext_t) * (plot_l - ext_t) * usable_area_factor` and `area_scale = clamp(area_scale_min, area_scale_max, sqrt(usable_area / nominal_total_area))`, snapping auto-targets to `snap_units` (`6`-unit / `3"` increments).
- **Pairwise Non-Overlap, Same-Type Separation & Shared-Wall Span:**
  - For each room pair `(i, j)`, `gap = 0` if `OPEN_ARCH_CONNECTION`, else `internal_wall_thickness` (`9` units).
  - Four separation booleans (`b_left`, `b_right`, `b_above`, `b_below`) enforce `AddBoolOr` so rooms never overlap and always leave exact wall gaps.
  - Restricted same-type rooms (`non_adjacent_same_types`: `toilet`, `bathroom`, `puja`, `kitchen`, `store`) enforce `min_non_adjacent_gap_units = 144` (`6'-0"`) separation whenever overlapping on the perpendicular axis (unless impossible on tight plots, emitting `SAME_TYPE_SHARED_WALL` warning via `same_type_touch_penalty = 2000`).
  - Related rooms use `_add_touch_disjunction()` to link `tl, tr, ta, tb` implications plus linearized overlap `ov_x, ov_y >= min_span`; `wall_partner_rules` softly pairs `toilet` ↔ `bedroom` (`wall_partner_miss_penalty = 1500`).
- **Party-Wall & `open_sides` Ventilation Disjunction:** Every room with `requires_natural_light` or `requires_ventilation` is penalized (`ventilation_miss_penalty = 300`, or hard-enforced when `enforce_window_constraints = true`) if it does not touch an exterior wall on `spec.open_sides` (default `["front"]`), an open-to-sky `O.T.S.`/`LAWN`, or a roofed open provider (`PORCH`/`VERANDAH`/`BALCONY`) that opens onto `spec.open_sides`.
- **Multi-Term Objective Function (`solver.weights` in `configs/default_rules.json`):** Minimizes zone misses (`400`), soft relationship misses (`80`), flex/auto target deviation (`4` / `2`), maximizes real 2D `sqft_var` area (`space_fill_reward = 24`, `secondary_space_fill_reward = 20`, `ots_space_fill_reward = 6`), rewards flush exterior alignment (`flush_edge_reward = 150`), centers `HALL` hubs (`center_hub_weight = 3`), and anchors Y depth (`zone_anchor_weight = 2`).

### B2. Universal Void Shaping & L-Shaped Absorption (`shaping.py`)
- **Pass 1 (`< 3'-0"` Slivers) & Pass 1b (`O.T.S.` Daylight):** Widens flat room edges cleanly to eliminate `< min_extension_width_units` (`72` = `3'-0"`) strips without creating skinny fingers, then expands open-to-sky `O.T.S.` lightwells within `max_dimension` before neighboring rooms close around them.
- **Pass 2 (L-Shape Wing Absorption):** Uses Shapely to extract unoccupied interior regions (`>= 3'-0"` in both dimensions) and merges them via `RoomRect` bridge + wing sub-rectangles into adjacent `shape_flexible_room_types` (`lobby`/`HALL`, `living_room`, `porch`, `lawn`, `verandah`), preserving `SolvedRoom.(x, y, width, length)` and core dimension labels.
- **Pass 3 (Trapped Pocket Mop-Up):** Expands adjacent non-staircase rectangular edges flush to eliminate remaining isolated notches while preserving wet-room separation and aspect limits (`<= 4.0`).

### C. Shapely Polygon Wall & Opening Geometry ([geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py) & [validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py))
- **Non-Mutating Polygon Builder & Deduplicated Walls:** Clones input `SolvedLayout` (`model_copy(deep=True)`); computes union polygon (`_room_union_polygon`) and inward-tagged orthogonal segments (`_extract_room_boundary_segments`) per room so internal absorbed seams emit zero walls; deduplicates shared edges across all room pairs; turns `STAIRCASE` edges bordering `open_stair_threshold_types` (`porch`, `lobby`, `living_room`) into dashed `WallKind.OPEN_THRESHOLD` lines; subtracts covered intervals (`_uncovered_spans`) for clean `EXTERNAL` (`9"` / `18` units) and `INTERNAL` inset walls.
- **Clean L/T-Junctions & Hole Preservation:** Solid walls (`not is_dashed and thickness > 0`) are merged via `shapely.ops.unary_union`, then `difference(unary_union(opening_cuts))` carves physical openings into `PolygonWithHoles(exterior, interiors)`.
- **Opening Placement, Smart Hinges & Completeness Gate:**
  - `_shared_contact_on_wall()` and `_room_spans_on_wall()` compute exact touching spans on multi-rect polygon boundaries (supporting `OPEN_THRESHOLD` stair boundaries).
  - `_find_free_offset()` strictly clamps `[pos, pos + width]` inside `[seg_start, seg_end]` in `offset_step` (`6`) increments; doors never shrink below `min(desired_w, service_door_width)` and compute `hinge_at_end` toward the closer perpendicular corner of the target room.
  - Windows only target solid external walls on `layout.open_sides` or `O.T.S.`/open-provider shared walls (never party walls).
  - `validate_geometry_gate()` validates union polygon geometry (`box()` across `all_rects`) and rejects `MISSING_MANDATORY_DOOR`, `MISSING_REQUIRED_WINDOW` (when `enforce_required_windows=True`), `DOOR_OUTSIDE_WALL`, `WINDOW_OUTSIDE_WALL`, `OPENING_COLLISION`, `DUPLICATE_WALL`, and `GEOMETRY_ROOM_OVERLAP`.

### D. CAD Symbols & Vector/CAD Rendering ([symbols.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/symbols.py), [renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py), [renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py))
- **SVG Canvas (`SVGRenderer`, driven by `StyleConfig`):** Plot-proportional padding (with bottom gate/ramp clearance), `scale_px_per_inch = 1.8`, `#FFFFFF` background, solid black wall fill (`wall_fill_color = "#000000"`) with `fill_rule="evenodd"`, and crisp dashed `OPEN_THRESHOLD` lines.
- **CAD Styling:** Doors respect `hinge_at_end` leaf + 90° arc; staircases adapt between straight (`w < narrow_stair_threshold_inches`), L-shaped, and U-shaped flights; `O.T.S.` gets dashed diagonal cross lines; front entrance automatically receives **Main Gate** (pillars + inward double-leaf swing arcs) + **`RAMP UP`** driveway steps and shifted `AREA = ... SQFT` footer; porch labels shift cleanly above gate swing arcs.
- **DXF Layers (`DXFRenderer`):** Consumes both `GeometryArtifacts` and `SymbolBundle` (for full 1:1 SVG/DXF parity across `WALLS`, `DOORS`, `WINDOWS`, `STAIRS`, `DIMENSIONS`, `LABELS`, and `EXTRAS`), flipping Y (`plot_length_in - y_in`) for CAD Y-up coordinates.

### E. Web Testing UI HTTP API ([web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py))
- **`GET /api/config`**: Returns `ui.prompt_presets`, `ui.dataset_preset_ids`, and live `dataset_available` status.
- **`POST /api/generate`**
  - *Prompt payload:* `{"mode": "prompt", "plot": "25x50", "rooms": "...", "open_sides": ["front"], "title": "", "show_tags": true}`
  - *Dataset payload:* `{"mode": "dataset", "dataset_id": "378", "flex": true, "open_sides": ["front"], "show_tags": true}`
  - *Responses:* `200 OK` (`ok`, `plan_id`, `spec_id`, `open_sides`, `plot_label`, `wall_count`, `door_count`, `window_count`, `rooms`, `warnings`, `svg`), `400 Bad Request`, or `422 Unprocessable Entity`.
- **`GET /api/export/<plan_id>/{svg|png|pdf|dxf}`** (and legacy `/api/export/<fmt>`)
  - Streams from a thread-safe bounded `OrderedDict` (`_RESULT_CACHE`, max 32 plans) so concurrent tabs/plans never overwrite each other (`404 Not Found` if missing/expired).

### F. Known Boundaries & Extension Points
- **Strict Mode vs. Flex Mode:** By default (`allow_dimension_flex=False`), requested room sizes are never silently altered; if room dimensions + `9"`/`4.5"` walls exceed the plot or cannot satisfy `open_sides` lighting rules (when `enforce_window_constraints: true`), `SolverError` or `ValidationGateError` is raised.
- **Core + L/Stepped Wings:** Rooms start as orthogonal core rectangles and allowed circulation/open zones (`lobby`, `living_room`, `porch`, `lawn`, `verandah`) automatically absorb usable `>= 3'-0"` pockets into `RoomRect` L/stepped polygons while keeping `kitchen`, `toilet`, `bathroom`, `store`, `puja`, `drawing_room`, `bedroom`, `ots`, and `staircase` rectangular.
- **Single-Floor Scope:** Currently generates one floor level per `PlotSpec` using Imperial units (`ft` / `in`).

---

## 7. Step-by-Step Implementation & Post-Implementation Updates

After building the initial 9-stage pipeline, we tested against the unit suite and live reference entries (`floorplan_000378`, `floorplan_000477`, `floorplan_000511`) and applied the following **17 updates**:

1. **90° Room Rotation Validation Support (`schema.py`, `rules/engine.py`)**
   - *Why:* OR-Tools supports 90° room rotation (`target_width × target_length` or `target_length × target_width`) when fitting tight plots without altering room area.
   - *Update:* Added `allow_rotation: bool = True` to `RoomRequirement` and updated `validate_solved_layout` so valid rotated dimensions do not raise false `DIMENSION_MODIFIED` errors unless `allow_rotation=False`.

2. **Shapely Wall Hole-Ring Preservation (`geometry.py`, `renderer_svg.py`, `renderer_dxf.py`)**
   - *Why:* Closed outer building wall loops produce Shapely polygons with interior hole rings (`g.interiors`); rendering only `g.exterior` omitted inner wall lines of closed loops.
   - *Update:* Introduced `PolygonWithHoles(exterior, interiors)` in `geometry.py`, updated `SVGRenderer` to draw multi-ring SVG `<path>` elements with `fill_rule="evenodd"`, and updated `DXFRenderer` to export both outer and hole `LWPOLYLINE` loops.

3. **SVG `draw.Text` Duplicate Argument Fix (`renderer_svg.py`)**
   - *Why:* Initial test run raised `TypeError: Text.__init__() got multiple values for argument 'font_size'` because `font_size` was passed both positionally and inside `kwargs`.
   - *Update:* Removed `"font_size"` from `kwargs` in `_append_primitive()`.

4. **Explicit Relationship Override Precedence (`rules/relationships.py`)**
   - *Why:* `test_adjacency_does_not_satisfy_walkability` revealed that `infer_default_relationships()` keyed on `(pair, relationship_type)`, causing it to inject a `DOOR_CONNECTION` even when the caller explicitly defined only `ADJACENCY` between those two rooms.
   - *Update:* Tracked `explicit_pairs` (by room pair) so default inference never adds walkable connections onto pairs explicitly constrained by the user.

5. **`UTILITY` & `BALCONY` Topology Support (`rules/relationships.py`)**
   - *Why:* Running `floorplan_000511` triggered `[ROOM_UNREACHABLE]` for `utility_area`.
   - *Update:* Wired `RoomType.UTILITY` and `RoomType.BALCONY` to connect via `DOOR_CONNECTION` to the hub, kitchen, or bedroom.

6. **Zone-Aligned Solver Objectives, Shared Wall Dashing, Tag Placement & Compass Rose (`solver.py`, `geometry.py`, `symbols.py`)**
   - *Why:* Visual inspection of the first `378` and `477` PNG renders showed rooms migrating toward `Y=0` (putting `Verandah` at the top and `Kitchen` at the rear), `OPEN_ARCH_CONNECTION` marking whole shared walls dashed, window tags overlapping interior room labels, and missing compass rose on `477`.
   - *Updates:*
     - Increased zone preference weight (`40` → `400`) and replaced global `minimize(rv.y)` with zone-directed attraction (`front` → `plot_l`, `rear` → `0`, `central` → midpoint).
     - Kept `WallKind.SHARED` solid while drawing only `OPEN_THRESHOLD` (`gap=0`) and `is_arch` openings dashed.
     - Placed exterior window/ventilator tags (`W`, `KW`, `V`) on the exterior side of outer walls to avoid label collisions.
     - Added a CAD compass rose (`N/S/E/W`) in `symbols.py` whenever `orientation` is set.

7. **Visual Polish for `O.T.S.` & Staircase Proportions (`symbols.py`, `solver.py`)**
   - *Why:* `O.T.S.` cross lines obscured `O.T.S.` text slightly, and flexible staircases could stretch too tall in `477`.
   - *Updates:* Lightened `O.T.S.` cross dashes (`#CCCCCC`, `0.45` width) and capped flexible unspecified staircases (`width <= 264`, `length <= 288`).

8. **Plot Dimensions + Room Names Only Mode (`input_parser.py`, `solver.py`, `scripts/generate.py`, `tests/test_input_parser.py`)**
   - *Why:* Enabled generating complete layouts when the user supplies **only** plot size and room names (without specifying room dimensions).
   - *Updates:*
     - Built `input_parser.py` (`parse_plot_dimensions`, `parse_room_names`, `build_spec_from_prompt`) supporting counts (`2 bedrooms`), aliases (`drg.room`, `hall`, `ots`, `pooja`, `portico`), and mixed optional dimensions.
     - Added `_DEFAULT_PROPORTIONAL_SIZES` area-scaled target estimation, linear `preferred_aspect_ratio_max` enforcement, and space-utilization rewards in `solver.py`.
     - Added `--plot`, `--rooms`, `--orientation`, `--title`, `--name`, and `--interactive` options to `scripts/generate.py`.

9. **Interactive Web Testing UI (`web_ui.py`, `scripts/run_ui.py`, `tests/test_web_ui.py`)**
   - *Why:* Provided a browser-based studio to test custom prompts and dataset presets visually.
   - *Updates:* Built a single-page HTML/JS UI served by `ThreadingHTTPServer` with quick-add room chips, `25×50` / `30×40` / `30×60` & `Ref #378` / `#477` / `#511` presets, live SVG preview, room area table, validation feedback, and one-click `PNG` / `SVG` / `PDF` / `DXF` downloads.

10. **Dedicated Topology Test Suite & Lint Cleanup (`tests/test_topology.py`, `web_ui.py`, `renderer_dxf.py`)**
    - *Why:* Added standalone topology unit tests matching the implementation plan and removed unused `base64` / `math` imports.

11. **GitHub Packaging & Complete Flow Documentation (`.gitignore`, `.github/workflows/ci.yml`, `README.md`, `requirements.txt`, `LICENSE`, `PROJECT_FLOW.md`)**
    - *Why:* Prepared the repository for GitHub with automated CI (`pytest -v` on Python 3.12 with `libcairo2` + `fonts-liberation`) and a complete execution flow map.

12. **20-Issue Architectural, Hardcoding, Party-Wall, Geometry & Parity Audit (All Modules + `configs/default_rules.json`)**
    - *Why:* Resolved all 20 hardcoded constants, geometry defects, party-wall window bugs, DXF/SVG parity gaps, and single-slot UI caching issues:
      - Removed `Orientation` / compass rose completely; introduced `PlotSide` (`front`, `rear`, `left`, `right`) and `open_sides` defaulting to `["front"]`, blocking neighbor party-wall windows in both solver and geometry while gating covered porches/verandahs vs. sky-open `O.T.S.`/`LAWN`.
      - Moved `openings`, `zones`, `solver` weights/proportional sizes, `style`, `ui` presets, relationship templates, aliases, and dataset paths into `configs/default_rules.json`.
      - Hardened `GeometryBuilder` & `validation.py`: deep-copied input `SolvedLayout`, deduplicated shared walls cleanly, upgraded inset exterior walls to `9"` thickness, clamped `_find_free_offset` to `pos >= seg_start`, prevented shrinking mandatory doors below `service_door_width`, added smart corner-facing `hinge_at_end`, and enforced `MISSING_MANDATORY_DOOR` / `MISSING_REQUIRED_WINDOW` in `validate_geometry_gate()`.
      - Brought `DXFRenderer` to full 1:1 `SymbolBundle` parity with `SVGRenderer`, added adaptive straight/L/U staircases + proportional typography/padding, and upgraded `web_ui.py` to `/api/config` + per-`plan_id` thread-safe export cache.

13. **Dataset Audit Script & Usable/Rejected Entry Filtering (`scripts/label_dataset.py`, `dataset_adapter.py`)**
    - *Why:* Enabled batch auditing of `dataset_518.json` through Stages 1–3 (`--dry-run` or in-place tagging) without deleting invalid records.
    - *Update:* Marked failing records `"status": "rejected"` with `rejection_stage`/`rejection_issues` while `load_entry_by_id` skips rejected records cleanly.

14. **`HALL` Center Hub, Option A Wet-Room Separation & Human-Readable Imperial Feedback (`relationships.py`, `solver.py`, `engine.py`, `web_ui.py`)**
    - *Why:* Prevented duplicate walkable edges, centered `HALL`/`LOBBY` hubs, stopped same-type wet rooms (`toilet_1`/`toilet_2`) from sharing walls while attaching 1st toilet to hub + bedroom wall (Option A) with `SAME_TYPE_SHARED_WALL` fallback warning on tight plots, and converted strict party-wall window failures into plain-English advisory warnings (`enforce_window_constraints: false`).
    - *Update:* Added `primary_hub_labels`, `non_adjacent_same_types`, `wall_partner_rules`, `center_hub_weight`, and removed the redundant `#titleInput` from `web_ui.py`.

15. **Main Gate, Driveway `RAMP UP` & Porch Label Clearance (`symbols.py`, `schema.py`, `configs/default_rules.json`)**
    - *Why:* Real front plots needed a main gate with inward double leaves, a driveway ramp, and footer clearance so `AREA = ... SQFT` never collided with the gate.
    - *Update:* Added configurable Main Gate (pillars + double arcs) and `RAMP UP` treads, shifted the footer below the ramp, and moved `PORCH` text above inward gate arcs (`test_main_gate_and_ramp_work_without_porch_and_respect_toggle`).

16. **Real 2D `sqft_var` Area Maximization & Compact Service Caps (`solver.py`, `schema.py`, `configs/default_rules.json`)**
    - *Why:* Fixed `3'-0"` trapped voids between toilets, squeezed `3'` service strips on `40×50` / `40×60`, and zero-fill `O.T.S.` gaps.
    - *Update:* Replaced 1D perimeter proxy with bilinear `sqft_var` maximization, raised `min_non_adjacent_gap_units` to `144` (`6'-0"`), raised `secondary_space_fill_reward` to `20`, added `ots_space_fill_reward = 6`, and added `max_dimension` caps on compact service/open types.

17. **Universal Void Shaping, L-Shaped Rooms, Open Staircase Thresholds & Black Filled Walls (`shaping.py`, `geometry.py`, `renderer_svg.py`, `schema.py`, `configs/default_rules.json`)**
    - *Why:* Rectangular-only rooms still left corner pockets (e.g., beside staircases or stepped halls), and hollow walls made drawings harder to read at a glance.
    - *Update:* Added 3-pass `shape_layout_voids()` (`< 3'-0"` flat sliver widening, `O.T.S.` lightwell expansion, `>= 3'-0"` L-shaped `RoomRect` wings for `lobby`/`living_room`/`porch`/`lawn`/`verandah`, and trapped notch mop-up), upgraded `GeometryBuilder` & `validation.py` to Shapely multi-rect boundaries, converted `STAIRCASE` boundaries facing `open_stair_threshold_types` to dashed `OPEN_THRESHOLD` lines, added `wall_fill_color: "#000000"`, and set `num_search_workers = 1` + `wall_partner_miss_penalty = 1500` for deterministic runs (`43` passing tests).

---

## 8. Verification & How to Run

### Automated Test Suite (43 Tests — Verified Passing)
```bash
.venv/bin/pytest -v
```
Covers all 10 test modules:
- [test_units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_units.py) (4 tests): half-inch constants, conversions, imperial parsing (`½"`), formatting & sqft.
- [test_rules_engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_rules_engine.py) (4 tests): minimum dimension checks, catalog overrides, adjacency vs. walkability separation, overlap & dimension modification rejection.
- [test_topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_topology.py) (7 tests): `MultiGraph` vs. walkable subgraph, drawing room / corridor hubs, `HALL` primary hub with zero duplicate walkable edges, Option A toilet wiring & bedroom partner, minimal plans, and `VENTILATION_CONNECTION` non-walkability.
- [test_solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_solver.py) (6 tests): exact integer non-overlapping layout solving, `SolverError` on oversized rooms, `open_sides=["front"]` party-wall ventilation vs. detached plots, wet-room separation + bedroom pairing, Option B tight-plot fallback warning, and `40×50` / `40×60` void-free fill regression.
- [test_geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_geometry.py) (6 tests): shared wall deduplication, non-mutation, `_find_free_offset` segment-start clamping, `open_sides` window gating, `DOOR_OUTSIDE_WALL` / `MISSING_REQUIRED_WINDOW` / `MISSING_MANDATORY_DOOR` gate errors, and L-shape void absorption + dashed `OPEN_THRESHOLD` staircase wrapping.
- [test_renderer_export.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_renderer_export.py) (3 tests): end-to-end `SVG` (including `wall_fill_color`), `PNG`, `PDF`, `DXF` parity, Main Gate + Ramp without porch & toggle, and narrow straight staircase fallback.
- [test_integration_25x50.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_integration_25x50.py) (1 test): full `25' × 50'` residential benchmark with 2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, O.T.S., staircase, porch, and verandah.
- [test_input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_input_parser.py) (2 tests): plot + room-name parsing and end-to-end generation without explicit room sizes.
- [test_dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_dataset_adapter.py) (7 tests): config-driven aliases, `study`/`lawn`, null/0 dimensions, slug deduplication, `dataset_518.json` discovery, and rejected entry blocking.
- [test_web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_web_ui.py) (3 tests): Web UI `/api/config`, prompt generation, multi-plan `plan_id` export isolation (`svg`, `png`, `pdf`, `dxf`), front-only non-blocking warnings, and empty-input validation.

### CLI, Dataset Audit & Web UI Commands
```bash
# 1. Generate from plot dimensions and room names only (defaults open_sides to front)
.venv/bin/python scripts/generate.py \
  --plot "40x50" \
  --rooms "2 bedrooms, kitchen, drawing room, 2 toilets, store, ots, staircase, porch" \
  --open-sides front \
  --name my_40x50_plan

# 2. Generate from dataset_518.json references (378, 477, 511)
.venv/bin/python scripts/generate.py --id 378 --flex
.venv/bin/python scripts/generate.py --id 477 --flex
.venv/bin/python scripts/generate.py --id 511 --flex

# 3. Interactive CLI prompt & dataset audit
.venv/bin/python scripts/generate.py --interactive
.venv/bin/python scripts/label_dataset.py --dry-run

# 4. Launch Web Testing UI (http://127.0.0.1:8000)
.venv/bin/python scripts/run_ui.py --port 8000
```
