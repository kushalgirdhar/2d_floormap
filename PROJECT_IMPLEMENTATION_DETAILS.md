# Non-ML 2D Architectural Floor Plan Generator — Complete Plan, Libraries & Implementation Guide

## 1. Project Overview & End Goal

This project is a **100% deterministic, zero-ML Python system** inside `/home/kushalgirdhar/Desktop/FloorPlan_200_Dataset` that generates technically accurate **2D Indian residential CAD floor plans** (`.svg`, `.png`, `.pdf`, and `.dxf`) from:
1. **Plot dimensions + room names only** (e.g., `"25x50"` + `"2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch"`),
2. **Structured programmatic `PlotSpec` objects**, or
3. **Existing entries in [dataset_200_clean.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/dataset_200_clean.json)**—using `floorplan_000378`, `floorplan_000477`, and `floorplan_000511` as visual and dimensional references.

**No machine learning, deep learning, image-generation, or computer vision models are used anywhere.**

### Three Decoupled Capabilities
1. **Architectural Rules Engine:** Centralizes configurable room types, minimum sizes, relationship types, zoning bands, ventilation requirements, and mandatory vs. preferred validation rules.
2. **Layout & Geometry Engine:** Validates connectivity graphs (`NetworkX`), solves non-overlapping room coordinates in integer half-inch units (`OR-Tools` CP-SAT), and builds deduplicated walls and openings (`Shapely`).
3. **Rendering & Export Engine:** Converts finalized geometry and CAD symbols into pure SVG (`drawsvg`) and exports identical models to `PNG`, `PDF` (`CairoSVG`), and `DXF` (`ezdxf`).

---

## 2. Which Library Solves Which Problem (Point-by-Point)

| Library (Installed Version) | Problem Solved | Where Used | Strictly Prohibited From |
| :--- | :--- | :--- | :--- |
| **`pydantic` (`2.14.4`)** | **Input & Data Model Validation.** Enforces exact schema types, unique room IDs, strict integer-only half-inch source coordinates, and structured error/warning models. | [schema.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/schema.py) | Layout solving, geometry booleans, or rendering. |
| **`networkx` (`3.7`)** | **Room Relationship & Accessibility Graph.** Models rooms as nodes and typed relationships as edges; checks physical reachability strictly over walkable edges (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`), never treating `ADJACENCY` or `VENTILATION_CONNECTION` as walkable access. | [topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/topology.py) | Deciding pixel/inch coordinates or drawing walls. |
| **`ortools` (`9.15.6755`, CP-SAT)** | **Deterministic 2D Space Allocation.** Solves exact non-overlapping `(x, y, width, length)` boxes in half-inch integer units, enforces wall-gap spacing (`9` internal, `18` external, `0` open arch), shared-wall contact spans for doors/vents, aspect ratio caps, proportional auto-sizing, and zone alignment. | [solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py) | Defining architectural rules independently or emitting SVG/PNG/DXF commands. |
| **`shapely` (`2.2.0`)** | **2D Computational Geometry.** Converts solved room rectangles into room polygons, unifies wall bodies (`unary_union`) to merge L/T-junctions seamlessly, preserves interior holes (`PolygonWithHoles`), carves physical door/window gaps (`difference`), and validates polygon integrity and zero intersections. | [geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py), [validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py) | Moving rooms or changing solver dimensions. |
| **`drawsvg` (`2.5.1`)** | **Pure Vector CAD Drafting (SVG).** Draws pure white paper backgrounds, hollow double-line walls (`evenodd` fill rule preserving holes), dashed overhangs/arches, door swing arcs, blue multi-line windows, staircases, compass rose, serif labels, and outer dimension chains. | [renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py) | Deciding room positions, altering dimensions, modifying wall thickness, or changing connectivity. |
| **`cairosvg` (`2.9.1`)** | **High-DPI Raster & Print Export.** Converts the finalized SVG byte stream into crisp white-background `PNG` (`scale=2.0`) and vector `PDF` documents. | [exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py), [web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py) | Modifying vector geometry. |
| **`ezdxf` (`1.4.5`)** | **AutoCAD-Compatible DXF Export.** Exports the exact same `GeometryArtifacts` to layered `.dxf` (`R2010`) with `WALLS`, `DOORS`, `WINDOWS`, `STAIRS`, `DIMENSIONS`, and `LABELS` layers (converting Y-down SVG coordinates to CAD Y-up coordinates). | [renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py) | Independent layout or geometry decisions. |
| **`pytest` (`9.2.0`)** | **Automated Verification.** Runs unit tests across every layer plus the `25' × 50'` residential integration test and Web UI handler tests. | `tests/*.py` | N/A (Test runner). |
| **Python Stdlib (`http.server`, `re`, `json`, `argparse`)** | **CLI, Prompt Parsing, & Local Web UI.** Parses imperial measurements and room-name lists, runs CLI commands, and serves the zero-dependency interactive Web Testing UI (`ThreadingHTTPServer`). | [units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/units.py), [input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/input_parser.py), [web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py), `scripts/*.py` | N/A |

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

## 4. Nine-Stage Application Architecture & File Inventory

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
4. LAYOUT SOLVER (solver.py — OR-Tools CP-SAT)
    │
    ▼
5. LAYOUT VALIDATION GATE (validation.py::validate_layout_gate)
    │
    ▼
6. GEOMETRY GENERATION + VALIDATION GATE (geometry.py — Shapely, validation.py::validate_geometry_gate)
    │
    ▼
7. ARCHITECTURAL SYMBOLS (symbols.py)
    │
    ▼
8. PURE SVG RENDERING (renderer_svg.py — drawsvg)
    │
    ▼
9. MULTI-FORMAT EXPORT (exporter.py — CairoSVG PNG/PDF + renderer_dxf.py ezdxf DXF)
```

### Complete Module Inventory
- **Configuration**
  - [default_rules.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/configs/default_rules.json): Configurable defaults for walls (`18`/`9`), openings (`main_door_width: 84`, `room_door_width: 72`, `service_door_width: 60`, `arch_opening_width: 120`, `window_width: 96`, `ventilator_width: 48`), and all 18 room types across `enclosed`, `open`, and `circulation` categories.
  - [pyproject.toml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/pyproject.toml): Package configuration and `pytest` settings (`pythonpath = ["src"]`).
- **Source Package (`src/floorplan_gen/`)**
  - [units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/units.py): Imperial parser (`parse_imperial`, `parse_dimension_pair`), formatter (`format_imperial`, `format_dimension_pair`), integer converters, and `units_to_sqft`.
  - [schema.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/schema.py): Enums (`RoomCategory`, `RoomType`, `ZoneName`, `RelationshipType`, `WallKind`, `Orientation`) and Pydantic models (`PlotSpec`, `RoomRequirement`, `SolvedRoom`, `WallSegment`, `DoorOpening`, `WindowOpening`, `StaircaseSpec`, `SolvedLayout`, `GeometryModel`, `ValidationReport`).
  - [rules/catalog.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/catalog.py): `RoomCatalog` loader with `from_file()` and `with_overrides()`.
  - [rules/relationships.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/relationships.py): `infer_default_relationships()` wiring entrance, bedrooms, kitchen, dining, toilets, wardrobes, store, puja, staircase, utility, and balcony while preserving explicit user relationship overrides.
  - [rules/zoning.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/zoning.py): `ZoneConfig` and `evaluate_zone_bounds()` for `front`, `central`, `rear`, `private`, `public`, and `service` Y-bands.
  - [rules/engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/engine.py): `ArchitecturalRulesEngine` separating mandatory errors (`BELOW_MIN_DIMENSIONS`, `ROOM_OVERLAP`, `DIMENSION_MODIFIED`, `RELATIONSHIP_UNSATISFIED`, `VENTILATION_MISSING`, `OUT_OF_PLOT_BOUNDS`, `MANDATORY_ZONE_VIOLATION`) from soft warnings (`PREFERRED_ZONE_MISS`, `PREFERRED_REL_UNSATISFIED`, `NO_CIRCULATION_HUB`).
  - [topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/topology.py): `TopologyBuilder` checking entrance reachability over `DOOR_CONNECTION` + `OPEN_ARCH_CONNECTION` only.
  - [solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py): `LayoutSolver` translating rules and topology into CP-SAT constraints, zone objectives, ventilation touches, aspect-ratio caps, and proportional auto-sizing.
  - [validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py): `validate_layout_gate`, `validate_geometry_gate`, and `ValidationGateError`.
  - [geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py): `GeometryBuilder` producing deduplicated `WallSegment`s, `DoorOpening`s, `WindowOpening`s, and Shapely `PolygonWithHoles`.
  - [symbols.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/symbols.py): Independent CAD drawers for doors/swings/tags, multi-line blue windows/ventilators, U-shaped staircases with winders & `UP` arrows, outer dimension chains, auto-scaled serif room labels, `O.T.S.` cross dashes, compass rose, and area footer.
  - [renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py): `SVGRenderer` (strictly passive).
  - [renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py): `DXFRenderer` exporting layers and geometry to `.dxf`.
  - [exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py): `FloorPlanPipeline` orchestrating stages 1–9 and `export_all()` (`svg`, `png`, `pdf`, `dxf`).
  - [dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/dataset_adapter.py): Translates [dataset_200_clean.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/dataset_200_clean.json) entries (e.g., `378`, `477`, `511`) into `PlotSpec`.
  - [input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/input_parser.py): Parses free-text plot dimensions and room names (`build_spec_from_prompt`).
  - [web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py): Interactive browser UI + `/api/generate` and `/api/export/<fmt>` handlers.
- **Scripts (`scripts/`)**
  - [generate.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/generate.py): CLI supporting `--plot`/`--rooms`, `--id`, and `--interactive`.
  - [run_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/run_ui.py): Starts the local testing Web UI server.

---

## 5. Step-by-Step Implementation & Post-Implementation Updates

After building the initial 9-stage pipeline, we tested against the unit suite and live reference entries (`floorplan_000378`, `floorplan_000477`, `floorplan_000511`) and applied the following **9 critical updates**:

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

---

## 6. Verification & How to Run

### Automated Test Suite (18 Tests — All Verified Passing)
```bash
.venv/bin/pytest -v
```
Covers:
- [test_units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_units.py) (4 tests): half-inch constants, conversions, imperial parsing (`½"`), formatting & sqft.
- [test_rules_engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_rules_engine.py) (4 tests): minimum dimension checks, catalog overrides, adjacency vs. walkability separation, overlap & dimension modification rejection.
- [test_solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_solver.py) (2 tests): exact integer non-overlapping layout solving and `SolverError` on oversized rooms.
- [test_geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_geometry.py) (2 tests): shared wall deduplication, door fit validation, and `DOOR_OUTSIDE_WALL` rejection.
- [test_renderer_export.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_renderer_export.py) (1 test): end-to-end `SVG`, `PNG`, `PDF`, and `DXF` export.
- [test_integration_25x50.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_integration_25x50.py) (1 test): full `25' × 50'` residential benchmark with 2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, O.T.S., staircase, porch, and verandah.
- [test_input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_input_parser.py) (2 tests): plot + room-name parsing and end-to-end generation without explicit room sizes.
- [test_web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_web_ui.py) (2 tests): Web UI prompt generation, all 4 export formats, and invalid input error handling.

### CLI & Web UI Commands
```bash
# 1. Generate from plot dimensions and room names only
.venv/bin/python scripts/generate.py \
  --plot "25x50" \
  --rooms "2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch" \
  --orientation north \
  --name my_25x50_plan

# 2. Generate from dataset_200_clean.json references (378, 477, 511)
.venv/bin/python scripts/generate.py --id 378 --flex
.venv/bin/python scripts/generate.py --id 477 --flex
.venv/bin/python scripts/generate.py --id 511 --flex

# 3. Interactive CLI prompt
.venv/bin/python scripts/generate.py --interactive

# 4. Launch Web Testing UI (http://127.0.0.1:8000)
.venv/bin/python scripts/run_ui.py
```
