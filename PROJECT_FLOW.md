# Project Execution Flow & Complete File-by-File Map

This document explains the **complete data and execution flow** of the Non-ML 2D Architectural Floor Plan Generator across every entry point (CLI, Web UI, Python API, Tests, and GitHub CI), covering **every single file in the repository**.

---

## 1. High-Level Execution Flow (All Entry Points)

```mermaid
flowchart TD
    subgraph EntryPoints["1. Entry Points"]
        CLI["scripts/generate.py<br/>(--plot + --rooms | --id | --interactive)"]
        UI_RUN["scripts/run_ui.py → src/floorplan_gen/web_ui.py<br/>(Browser UI + HTTP API)"]
        LBL["scripts/label_dataset.py<br/>(Dataset Audit Stages 1–3)"]
        PY_API["Direct Python Import<br/>(src/floorplan_gen/__init__.py)"]
    end

    subgraph InputAdapters["2. Input Parsing & Schema"]
        IP["src/floorplan_gen/input_parser.py<br/>(Prompt → PlotSpec)"]
        DA["src/floorplan_gen/dataset_adapter.py<br/>(JSON Dataset → PlotSpec)"]
        UN["src/floorplan_gen/units.py<br/>(Half-inch integer math)"]
        SC["src/floorplan_gen/schema.py<br/>(Pydantic models)"]
    end

    subgraph RulesAndTopo["3. Rules & Topology"]
        CFG["configs/default_rules.json"]
        RULES["src/floorplan_gen/rules/<br/>(__init__.py, catalog.py, relationships.py,<br/>zoning.py, engine.py)"]
        TOPO["src/floorplan_gen/topology.py<br/>(NetworkX reachability)"]
    end

    subgraph SolveAndValidate["4. Solving, Shaping & Validation Gate 1"]
        SOL["src/floorplan_gen/solver.py<br/>(OR-Tools CP-SAT Core Rectangles)"]
        SHP["src/floorplan_gen/shaping.py<br/>(Sliver Flatten + L-Shape Absorption)"]
        VAL1["src/floorplan_gen/validation.py<br/>(validate_layout_gate)"]
    end

    subgraph GeomAndValidate["5. Polygon Geometry & Validation Gate 2"]
        GEO["src/floorplan_gen/geometry.py<br/>(Shapely Polygon Walls & Openings)"]
        VAL2["src/floorplan_gen/validation.py<br/>(validate_geometry_gate)"]
    end

    subgraph DraftAndExport["6. Symbols, Rendering & Export"]
        SYM["src/floorplan_gen/symbols.py<br/>(Doors, Windows, Stairs, Main Gate + Ramp, Dims, Labels)"]
        SVG["src/floorplan_gen/renderer_svg.py<br/>(drawsvg → SVG with Black/Styled Wall Fills)"]
        DXF["src/floorplan_gen/renderer_dxf.py<br/>(ezdxf → DXF)"]
        EXP["src/floorplan_gen/exporter.py<br/>(FloorPlanPipeline + CairoSVG → PNG/PDF)"]
    end

    CLI & LBL --> IP & DA
    UI_RUN --> IP & DA
    PY_API --> SC
    IP & DA --> UN --> SC
    CFG --> RULES
    SC --> RULES --> TOPO --> SOL --> SHP --> VAL1 --> GEO --> VAL2 --> SYM --> SVG
    SVG --> EXP
    SYM --> DXF --> EXP
```

---

## 2. Step-by-Step Runtime Flow (Stages 1 → 9)

### Step 0: Startup & Entry Point
Depending on how you run the system, execution enters through one of two scripts:

1. **CLI Mode — [scripts/generate.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/generate.py)**
   - Accepts `--plot` + `--rooms` (custom prompt), `--id` (dataset entry from JSON), or `--interactive` (terminal Q&A), plus `--open-sides`, `--title`, `--name`, `--out`, `--flex`, and `--formats`.
   - Builds a `PlotSpec` and passes it to `FloorPlanPipeline.run()` and `FloorPlanPipeline.export_all()` inside [exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py).
2. **Web UI Mode — [scripts/run_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/run_ui.py) → [src/floorplan_gen/web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py)**
   - `run_ui.py` (`--host`, `--port`, default `127.0.0.1:8000`) calls `serve_ui(host, port)`, starting Python's `ThreadingHTTPServer` with `FloorPlanRequestHandler`.
   - `GET /` returns the single-page HTML/CSS/JS studio (`_HTML_PAGE`), which loads presets and dataset availability from `GET /api/config`.
   - Clicking **Generate 2D Floor Plan** or a preset sends `POST /api/generate` → `generate_plan_payload()` → builds `PlotSpec` (with `open_sides`, defaulting to `["front"]`), runs `FloorPlanPipeline.run()`, caches `PipelineResult` in a bounded thread-safe `_RESULT_CACHE` keyed by `plan_id`, and returns JSON + inline SVG string.
   - Clicking **Download PNG / SVG / PDF / DXF** calls `GET /api/export/<plan_id>/<fmt>` → `export_plan_bytes(plan_id, fmt)` streams the requested file without cross-tab overwrites.
3. **Dataset Audit Mode — [scripts/label_dataset.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/label_dataset.py)**
   - Audits every entry in [dataset_518.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/dataset_518.json) (or `--dataset`) through Stages 1–3 (`entry_to_plot_spec` → `validate_input_spec` → `TopologyBuilder.build`), marking invalid items `"status": "rejected"` with `rejection_stage` and `rejection_issues` while preserving all records (`--dry-run` previews counts).

---

### Stage 1: Input Parsing & Measurement Normalization
- **[src/floorplan_gen/units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/units.py)**
  - Converts all imperial measurements (`25'`, `10'-9"`, `10'-10½"`) into **exact integer half-inch units** (`1 unit = 0.5"`, `24 units = 1 ft`).
  - Also converts integer units back to formatted CAD labels (`format_imperial`, `format_dimension_pair`) and float inches (`units_to_inches`) strictly at rendering/Shapely boundaries.
- **[src/floorplan_gen/input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/input_parser.py)** *(Prompt Mode)*
  - `parse_plot_dimensions()` parses `"25x50"` or `"30'-0\" x 40'-0\""`.
  - `parse_room_names()` parses comma-separated rooms, counts (`"2 bedrooms"`), aliases (`"drg.room"`, `"ots"`, `"pooja"`, `"hall"`, `"portico"`), and optional trailing dimensions.
  - `build_spec_from_prompt()` produces a validated `PlotSpec`.
- **[src/floorplan_gen/dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/dataset_adapter.py)** *(Dataset Mode)*
  - `load_entry_by_id()` / `entry_to_plot_spec()` loads usable entries like `378`, `477`, or `511` from JSON (`dataset_518.json` / `dataset_200_clean.json`, rejecting `"status": "rejected"` entries) and converts `plot_dimensions`, `room_dimensions`, `open_sides`, and `caption` into a `PlotSpec`.
- **[src/floorplan_gen/schema.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/schema.py)**
  - Defines all Pydantic models and enums (`RoomCategory`, `RoomType`, `ZoneName`, `RelationshipType`, `WallKind`, `PlotSide`, `PlotSpec`, `RoomRect`, `SolvedRoom` with `rects`/`all_rects`, `WallSegment`, `DoorOpening`, `WindowOpening`, `StaircaseSpec`, `SolvedLayout`, `GeometryModel`, `ValidationReport`, plus config sections `ZonesConfig`, `OpeningsConfig`, `SolverConfig`, `StyleConfig`, `UIConfig`).
  - Strictly enforces integer coordinates (`_require_int`) and unique room IDs.

---

### Stage 2: Architectural Rules Engine (`configs/` + `src/floorplan_gen/rules/`)
- **[configs/default_rules.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/configs/default_rules.json)**
  - Stores configurable defaults: wall thicknesses (`18` exterior, `9` interior), `openings` schedule (`door_tags`, `enforce_window_constraints`, margins, spans), `zones` bands, `solver` settings (`num_search_workers`, `min_non_adjacent_gap_units`, `enable_void_shaping`, `min_extension_width_units`, `shape_flexible_room_types`, `open_stair_threshold_types`, weights, proportional sizes, `max_dimension` caps), `style` tokens (`wall_fill_color`, Main Gate + Ramp UP, fonts, padding), `ui` presets, relationship templates (`primary_hub_labels`, `non_adjacent_same_types`, `wall_partner_rules`), aliases, and all 20 room types across `enclosed`, `open`, and `circulation` categories.
- **[src/floorplan_gen/rules/__init__.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/__init__.py)**
  - Exposes `ArchitecturalRulesEngine`, `RoomCatalog`, `ZoneConfig`, `evaluate_zone_bounds`, and `infer_default_relationships`.
- **[src/floorplan_gen/rules/catalog.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/catalog.py)**
  - Loads `default_rules.json` (or custom overrides via `RoomCatalog.with_overrides()`) into `RoomRuleConfig` objects.
- **[src/floorplan_gen/rules/relationships.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/relationships.py)**
  - `infer_default_relationships()` prioritizes `HALL` as `primary_hub`, deduplicates walkable edges across the same pair, applies **Option A** toilet wiring (first toilet common door to hub + shared wall with bedroom; additional toilets wired to distinct bedrooms/areas), and wires entrance, kitchen, dining, store, puja, wardrobe, staircase, utility, balcony, and lawn—while never overriding explicit user-defined pairs.
- **[src/floorplan_gen/rules/zoning.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/zoning.py)**
  - Maps `rear`, `central`, `front`, `private`, `public`, and `service` zones to Y-depth bands in top-left `(0, 0)` Y-down coordinates.
- **[src/floorplan_gen/rules/engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/engine.py)**
  - `ArchitecturalRulesEngine.validate_input_spec()` checks plot bounds, minimum dimensions, area feasibility, and unknown relationship IDs before solving.
  - `validate_solved_layout()` separates mandatory rule errors from soft preferred warnings.

---

### Stage 3: Relationship & Reachability Topology
- **[src/floorplan_gen/topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/topology.py)**
  - `TopologyBuilder.build()` constructs two `NetworkX` graphs:
    1. `full_graph` (`MultiGraph`) containing all 5 relationship types.
    2. `walkable_graph` (`Graph`) containing **only** `DOOR_CONNECTION` and `OPEN_ARCH_CONNECTION`.
  - Runs connected-component checks from the entrance (`porch`/`verandah`/`drawing_room`/`lobby`) to guarantee every room with `requires_access=True` is physically reachable (`ROOM_UNREACHABLE` if not).

---

### Stage 4: Constraint-Based Layout Solving & Universal Void Shaping
- **[src/floorplan_gen/solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py)**
  - `LayoutSolver.solve()` converts `PlotSpec`, `ArchitecturalRulesEngine`, and `TopologyPlan` into a deterministic single-worker `OR-Tools` CP-SAT integer model (`num_search_workers = 1`, `random_seed = 42`, `clear_internal` coordinates):
    - Enforces `internal_wall_thickness` (`9`) or `0` (`OPEN_ARCH_CONNECTION`) gaps between every pair of rooms, plus same-type wet/service separation (`min_non_adjacent_gap_units = 144` or Option B penalty `same_type_touch_penalty = 2000`) and `Bedroom ↔ Toilet` wall partner preference (`wall_partner_miss_penalty = 1500`).
    - Enforces shared-wall overlap spans for mandatory door/arch/vent connections, centers primary `HALL` hubs along X & Y (`center_hub_weight`), and softly rewards ventilation (`ventilation_miss_penalty = 300`, or hard-enforces if `enforce_window_constraints = true`).
    - Maximizes real 2D room area (`sqft_var` multiplied by `space_fill_reward`, `secondary_space_fill_reward`, or `ots_space_fill_reward`), applies zone attraction (`front` → bottom flush, `rear` → top flush, `central` → middle), `flush_edge_reward`, `max_dimension` / `preferred_aspect_ratio_max` caps, and config-driven proportional auto-sizing.
  - Invokes `shape_layout_voids()` before returning the immutable `SolvedLayout` (zero rendering logic).
- **[src/floorplan_gen/shaping.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/shaping.py)**
  - `shape_layout_voids()` executes 3 universal geometry passes on the solved layout without hardcoding:
    1. **Pass 1 & 1b:** Flattens narrow `< 3'-0"` (`min_extension_width_units = 72`) slivers by widening straight rectangular walls, then expands `O.T.S.` shafts flat so L-wings do not cut off daylight.
    2. **Pass 2:** Decomposes remaining usable `>= 3'-0"` pockets into orthogonal rectangles and attaches them as `RoomRect` L/stepped wings onto adjacent `shape_flexible_room_types` (`lobby`, `living_room`, `porch`, `lawn`, `verandah`) while keeping `SolvedRoom.x/y/width/length` and dimension label as the core bay.
    3. **Pass 3:** Flat-edge mop-up for any remaining pockets trapped away from flexible rooms while preserving same-type separation and staircase limits.

---

### Stage 5: Layout Validation Gate
- **[src/floorplan_gen/validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py)** (`validate_layout_gate`)
  - Calls `rules_engine.validate_solved_layout(spec, layout)`.
  - If any mandatory rule fails (overlaps, out-of-bounds, dimension modified without flex, missing ventilation, unsatisfied mandatory relationship/zone), raises `ValidationGateError` and **aborts before geometry or rendering**.

---

### Stage 6: Polygon Geometry Construction & Geometry Validation Gate
- **[src/floorplan_gen/geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py)**
  - `GeometryBuilder.build()` constructs Shapely union polygons (`_room_union_polygon`) and oriented outer boundary segments (`_extract_room_boundary_segments`) across each room's `all_rects`, automatically omitting internal seams inside L-shaped rooms:
    - **Deduplicated `WallSegment`s:** Generates one `SHARED` wall per adjacent room pair, subtracts covered spans (`_uncovered_spans`) for clean `EXTERNAL` / `INTERNAL` segments, and emits dashed `OPEN_THRESHOLD` lines wherever `STAIRCASE` meets `open_stair_threshold_types` (`porch`, `lobby`, `living_room`).
    - **`DoorOpening`s:** Placed along the widest shared boundary contact (`_shared_contact_on_wall`, supporting `OPEN_THRESHOLD` spans) as `D1`, `D2`, `D3`, or `O` arches with smart corner-facing `hinge_at_end`.
    - **`WindowOpening`s:** Placed strictly inside `open_sides` external walls or `O.T.S.`/open-provider solid walls (`W`, `KW`, `V` ventilators) using `_room_spans_on_wall`.
    - **Shapely `PolygonWithHoles`:** Merges solid wall rectangles with `unary_union`, carves openings with `difference`, and exports exact multi-vertex L/stepped `room_polygons`.
- **[src/floorplan_gen/validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py)** (`validate_geometry_gate`)
  - Verifies multi-rect Shapely room polygon validity, zero intersection area, zero duplicate wall bounds, all doors/windows strictly inside host walls, zero unplaced mandatory doors/required windows (`MISSING_MANDATORY_DOOR`, `MISSING_REQUIRED_WINDOW`), and zero opening collisions on the same wall.

---

### Stage 7: Architectural CAD Symbols
- **[src/floorplan_gen/symbols.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/symbols.py)**
  - Translates the validated `GeometryModel` into technology-agnostic `LinePrimitive`, `ArcPrimitive`, and `TextPrimitive` objects via `build_all_symbols()`:
    - `build_door_symbols`: Door leaf + 90° swing arc (or dashed red arch threshold).
    - `build_window_symbols`: Multi-line blue window/ventilator glazing bars + outer tags.
    - `build_staircase_symbols`: Adaptive straight, L-shaped, or U-shaped treads, diagonal winder landing, `UP` arrow.
    - `build_dimension_lines`: Outer top & right extension lines, diagonal architectural ticks, and imperial plot labels.
    - `build_room_labels`: Centered auto-scaled serif labels (`ROOM NAME` + core `W'X L'`) shifted upward when needed to clear Main Gate swing arcs.
    - `build_extra_cad_symbols`: `O.T.S.` dashed cross lines, front **Main Gate** (pillars + double-leaf inward swing arcs) + driveway **`RAMP UP`** treads & arrow, optional plot title, and shifted `AREA = ... SQFT` footer.

---

### Stage 8 & 9: Pure Rendering & Multi-Format Export
- **[src/floorplan_gen/renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py)**
  - `SVGRenderer.render()` draws pure white paper, solid black-filled walls (`wall_fill_color: "#000000"`, `evenodd` fill rule preserving interior loops & door/window cutouts), dashed open thresholds/overhangs, and all `SymbolBundle` primitives into a `drawsvg.Drawing`—strictly passive (never alters layout or dimensions).
- **[src/floorplan_gen/renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py)**
  - `DXFRenderer` exports the exact same `GeometryArtifacts` and `SymbolBundle` (doors, windows, stairs, dimensions, labels, extras) into layered AutoCAD `R2010` `.dxf` (flipping Y for CAD Y-up coordinates).
- **[src/floorplan_gen/exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py)**
  - `FloorPlanPipeline` orchestrates Stages 1–8 in `run()` and Stage 9 in `export_all()`, writing `.svg`, `.png` (`cairosvg.svg2png`), `.pdf` (`cairosvg.svg2pdf`), and `.dxf` (`DXFRenderer`).
- **[src/floorplan_gen/__init__.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/__init__.py)**
  - Package marker and `__version__`.

---

## 3. Verification, Packaging & Repository Files (Every Remaining File)

### Automated Test Flow (`tests/`)
Running `pytest -v` executes all **10 test modules (43 tests)** in order from lowest-level units up to full UI/integration:

| Test File | What It Tests |
| :--- | :--- |
| [tests/test_units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_units.py) | Half-inch integer constants, imperial parsing (`½"`), formatting, sqft (4 tests) |
| [tests/test_rules_engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_rules_engine.py) | Minimum dimension errors, catalog overrides, walkability vs adjacency, overlap & dimension lock (4 tests) |
| [tests/test_topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_topology.py) | `MultiGraph` vs walkable subgraph, drawing room / corridor hubs, minimal plans, `HALL` hub centering, Option A toilet wiring, `VENTILATION_CONNECTION` non-walkability (7 tests) |
| [tests/test_solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_solver.py) | OR-Tools integer layout solving, `open_sides` party-wall ventilation, wet-room separation + Option B fallback, `40x50`/`40x60` void-free fill, `SolverError` (6 tests) |
| [tests/test_geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_geometry.py) | Shared wall deduplication, `seg_start` bounds, `open_sides` window gating, L-shape void absorption + dashed `OPEN_THRESHOLD` stair boundaries, mandatory door/window gate errors (6 tests) |
| [tests/test_renderer_export.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_renderer_export.py) | End-to-end `SVG` (including `wall_fill_color`), `PNG`, `PDF`, and `DXF` parity, Main Gate + Ramp without porch & toggle, straight staircase fallback (3 tests) |
| [tests/test_integration_25x50.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_integration_25x50.py) | Full `25' × 50'` residential benchmark (12 spaces including bedrooms, kitchen, drg.room, lobby, toilets, store, O.T.S., staircase, porch, verandah) (1 test) |
| [tests/test_input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_input_parser.py) | Free-text plot + room-name parsing and generation without target dimensions (2 tests) |
| [tests/test_dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_dataset_adapter.py) | Config aliases, null/0 dimension flex, deduplication, `dataset_518.json` discovery, rejected entry blocking (7 tests) |
| [tests/test_web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_web_ui.py) | Web UI `/api/config`, `generate_plan_payload` (`open_sides`) + multi-plan `export_plan_bytes` cache isolation + front-only warning flow + error handling (3 tests) |

### Packaging, Dataset, CLI Scripts & Git Configuration (Root & `.github/`)
| File | Role |
| :--- | :--- |
| [dataset_518.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/dataset_518.json) | Annotated dataset entries used for preset generation and `label_dataset.py` validation |
| [scripts/label_dataset.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/label_dataset.py) | CLI script auditing dataset entries through Stages 1–3 and labeling invalid items |
| [pyproject.toml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/pyproject.toml) | Python package build metadata (`floorplan-gen`), dependency list, and `pytest` config |
| [requirements.txt](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/requirements.txt) | Direct `pip` dependency list for environment setup |
| [.github/workflows/ci.yml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.github/workflows/ci.yml) | GitHub Actions CI: sets up Python 3.12 on `ubuntu-latest`, installs `libcairo2` + `fonts-liberation`, installs `.[dev]`, and runs `pytest -v` on push/PR |
| [.gitignore](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.gitignore) | Excludes `.venv/`, `__pycache__/`, `.pytest_cache/`, `*.egg-info/`, `output/`, and editor/OS temp files from Git |
| [LICENSE](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/LICENSE) | MIT open-source license |
| [README.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/README.md) | Repository front page with quick-start guide, stack summary, and structure |
| [PROJECT_IMPLEMENTATION_DETAILS.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/PROJECT_IMPLEMENTATION_DETAILS.md) | Complete engineering reference (library matrix, rules catalog, error codes, and all post-implementation updates) |
| [PROJECT_FLOW.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/PROJECT_FLOW.md) | This end-to-end execution flow and complete file-by-file map |
