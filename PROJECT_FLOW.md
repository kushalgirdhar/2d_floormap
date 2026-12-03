# Project Execution Flow & Complete File-by-File Map

This document explains the **complete data and execution flow** of the Non-ML 2D Architectural Floor Plan Generator across every entry point (CLI, Web UI, Python API, Tests, and GitHub CI), covering **every single file in the repository**.

---

## 1. High-Level Execution Flow (All Entry Points)

```mermaid
flowchart TD
    subgraph EntryPoints["1. Entry Points"]
        CLI["scripts/generate.py<br/>(--plot + --rooms | --id | --interactive)"]
        UI_RUN["scripts/run_ui.py → src/floorplan_gen/web_ui.py<br/>(Browser UI + HTTP API)"]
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

    subgraph SolveAndValidate["4. Solving & Validation Gate 1"]
        SOL["src/floorplan_gen/solver.py<br/>(OR-Tools CP-SAT)"]
        VAL1["src/floorplan_gen/validation.py<br/>(validate_layout_gate)"]
    end

    subgraph GeomAndValidate["5. Geometry & Validation Gate 2"]
        GEO["src/floorplan_gen/geometry.py<br/>(Shapely walls & openings)"]
        VAL2["src/floorplan_gen/validation.py<br/>(validate_geometry_gate)"]
    end

    subgraph DraftAndExport["6. Symbols, Rendering & Export"]
        SYM["src/floorplan_gen/symbols.py<br/>(Doors, Windows, Stairs, Dims, Labels)"]
        SVG["src/floorplan_gen/renderer_svg.py<br/>(drawsvg → SVG)"]
        DXF["src/floorplan_gen/renderer_dxf.py<br/>(ezdxf → DXF)"]
        EXP["src/floorplan_gen/exporter.py<br/>(FloorPlanPipeline + CairoSVG → PNG/PDF)"]
    end

    CLI --> IP & DA
    UI_RUN --> IP & DA
    PY_API --> SC
    IP & DA --> UN --> SC
    CFG --> RULES
    SC --> RULES --> TOPO --> SOL --> VAL1 --> GEO --> VAL2 --> SYM --> SVG
    SVG --> EXP
    SYM --> DXF --> EXP
```

---

## 2. Step-by-Step Runtime Flow (Stages 1 → 9)

### Step 0: Startup & Entry Point
Depending on how you run the system, execution enters through one of two scripts:

1. **CLI Mode — [scripts/generate.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/generate.py)**
   - Accepts `--plot` + `--rooms` (custom prompt), `--id` (dataset entry from JSON), or `--interactive` (terminal Q&A).
   - Builds a `PlotSpec` and passes it to `FloorPlanPipeline.run()` and `FloorPlanPipeline.export_all()` inside [exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py).
2. **Web UI Mode — [scripts/run_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/scripts/run_ui.py) → [src/floorplan_gen/web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/web_ui.py)**
   - `run_ui.py` calls `serve_ui(host, port)`, starting Python's `ThreadingHTTPServer` with `FloorPlanRequestHandler`.
   - `GET /` returns the single-page HTML/CSS/JS studio (`_HTML_PAGE`), which loads presets and dataset availability from `GET /api/config`.
   - Clicking **Generate 2D Floor Plan** or a preset sends `POST /api/generate` → `generate_plan_payload()` → builds `PlotSpec` (with `open_sides`, defaulting to `["front"]`), runs `FloorPlanPipeline.run()`, caches `PipelineResult` in a bounded thread-safe `_RESULT_CACHE` keyed by `plan_id`, and returns JSON + inline SVG string.
   - Clicking **Download PNG / SVG / PDF / DXF** calls `GET /api/export/<plan_id>/<fmt>` → `export_plan_bytes(plan_id, fmt)` streams the requested file without cross-tab overwrites.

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
  - Defines all Pydantic models and enums (`RoomCategory`, `RoomType`, `ZoneName`, `RelationshipType`, `WallKind`, `PlotSide`, `PlotSpec`, `SolvedRoom`, `WallSegment`, `DoorOpening`, `WindowOpening`, `StaircaseSpec`, `SolvedLayout`, `GeometryModel`, `ValidationReport`, plus config sections `ZonesConfig`, `OpeningsConfig`, `SolverConfig`, `StyleConfig`, `UIConfig`).
  - Strictly enforces integer coordinates (`_require_int`) and unique room IDs.

---

### Stage 2: Architectural Rules Engine (`configs/` + `src/floorplan_gen/rules/`)
- **[configs/default_rules.json](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/configs/default_rules.json)**
  - Stores configurable defaults: wall thicknesses (`18` exterior, `9` interior), full `openings` schedule (`door_tags`, margins, spans), `zones` bands, `solver` weights/proportional sizes/caps, `style` tokens, `ui` presets, relationship templates, aliases, and all 20 room types across `enclosed`, `open`, and `circulation` categories.
- **[src/floorplan_gen/rules/__init__.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/__init__.py)**
  - Exposes `ArchitecturalRulesEngine`, `RoomCatalog`, `ZoneConfig`, `evaluate_zone_bounds`, and `infer_default_relationships`.
- **[src/floorplan_gen/rules/catalog.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/catalog.py)**
  - Loads `default_rules.json` (or custom overrides via `RoomCatalog.with_overrides()`) into `RoomRuleConfig` objects.
- **[src/floorplan_gen/rules/relationships.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/rules/relationships.py)**
  - `infer_default_relationships()` infers missing architectural links (`DOOR_CONNECTION`, `OPEN_ARCH_CONNECTION`, `VENTILATION_CONNECTION`) between entrance, hubs, bedrooms, kitchen, dining, toilets, store, puja, wardrobe, staircase, utility, and balcony—while never overriding explicit user-defined pairs.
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

### Stage 4: Constraint-Based 2D Layout Solving
- **[src/floorplan_gen/solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/solver.py)**
  - `LayoutSolver.solve()` converts `PlotSpec`, `ArchitecturalRulesEngine`, and `TopologyPlan` into an `OR-Tools` CP-SAT integer model (`clear_internal` coordinates):
    - Enforces `internal_wall_thickness` (`9`) or `0` (`OPEN_ARCH_CONNECTION`) gaps between every pair of rooms.
    - Enforces shared-wall overlap spans for mandatory door/arch/vent connections.
    - Enforces ventilation exclusively on `spec.open_sides` (default `["front"]`) or sky-open `O.T.S.` / exterior-open providers, keeping entry porches on the front side.
    - Applies zone attraction (`front` → bottom, `rear` → top, `central` → middle), Option A flush rectangular outer shell alignment (`flush_edge_reward`), aspect-ratio caps (`preferred_aspect_ratio_max`), and config-driven proportional auto-sizing when target dimensions are omitted.
  - Outputs an immutable `SolvedLayout` (zero rendering logic).

---

### Stage 5: Layout Validation Gate
- **[src/floorplan_gen/validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py)** (`validate_layout_gate`)
  - Calls `rules_engine.validate_solved_layout(spec, layout)`.
  - If any mandatory rule fails (overlaps, out-of-bounds, dimension modified without flex, missing ventilation, unsatisfied mandatory relationship/zone), raises `ValidationGateError` and **aborts before geometry or rendering**.

---

### Stage 6: Geometry Construction & Geometry Validation Gate
- **[src/floorplan_gen/geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/geometry.py)**
  - `GeometryBuilder.build()` converts `SolvedLayout` into:
    - **Deduplicated `WallSegment`s:** Generates one `SHARED` wall per adjacent room pair plus `EXTERNAL`, `INTERNAL`, and `OPEN_THRESHOLD` segments.
    - **`DoorOpening`s:** Placed strictly inside shared walls (`D1`, `D2`, `D3`, or `O` arches) with opening direction, smart corner-facing `hinge_at_end`, and minimum span enforcement.
    - **`WindowOpening`s:** Placed strictly inside `open_sides` external walls or `O.T.S.`/open-provider walls (`W`, `KW`, `V` ventilators).
    - **Shapely `PolygonWithHoles`:** Merges solid wall rectangles with `unary_union` (clean L/T-junctions), carves openings with `difference`, and preserves interior loop holes.
- **[src/floorplan_gen/validation.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/validation.py)** (`validate_geometry_gate`)
  - Verifies Shapely room polygon validity, zero intersection area, zero duplicate wall bounds, all doors/windows strictly inside host walls, zero unplaced mandatory doors/required windows (`MISSING_MANDATORY_DOOR`, `MISSING_REQUIRED_WINDOW`), and zero opening collisions on the same wall.

---

### Stage 7: Architectural CAD Symbols
- **[src/floorplan_gen/symbols.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/symbols.py)**
  - Translates the validated `GeometryModel` into technology-agnostic `LinePrimitive`, `ArcPrimitive`, and `TextPrimitive` objects via `build_all_symbols()`:
    - `build_door_symbols`: Door leaf + 90° swing arc (or dashed red arch threshold).
    - `build_window_symbols`: Multi-line blue window/ventilator glazing bars + outer tags.
    - `build_staircase_symbols`: Adaptive straight, L-shaped, or U-shaped treads, diagonal winder landing, `UP` arrow.
    - `build_dimension_lines`: Outer top & right extension lines, diagonal architectural ticks, and imperial plot labels.
    - `build_room_labels`: Centered auto-scaled serif labels (`ROOM NAME` + `W'X L'`).
    - `build_extra_cad_symbols`: `O.T.S.` dashed cross lines, plot title, and `AREA = ... SQFT` footer.

---

### Stage 8 & 9: Pure Rendering & Multi-Format Export
- **[src/floorplan_gen/renderer_svg.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_svg.py)**
  - `SVGRenderer.render()` draws pure white paper, hollow walls (`evenodd` fill rule preserving holes), dashed overhangs, and all `SymbolBundle` primitives into a `drawsvg.Drawing`—strictly passive (never alters layout or dimensions).
- **[src/floorplan_gen/renderer_dxf.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/renderer_dxf.py)**
  - `DXFRenderer` exports the exact same `GeometryArtifacts` and `SymbolBundle` (doors, windows, stairs, dimensions, labels, extras) into layered AutoCAD `R2010` `.dxf` (flipping Y for CAD Y-up coordinates).
- **[src/floorplan_gen/exporter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/exporter.py)**
  - `FloorPlanPipeline` orchestrates Stages 1–8 in `run()` and Stage 9 in `export_all()`, writing `.svg`, `.png` (`cairosvg.svg2png`), `.pdf` (`cairosvg.svg2pdf`), and `.dxf` (`DXFRenderer`).
- **[src/floorplan_gen/__init__.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/src/floorplan_gen/__init__.py)**
  - Package marker and `__version__`.

---

## 3. Verification, Packaging & Repository Files (Every Remaining File)

### Automated Test Flow (`tests/`)
Running `pytest -v` executes all **10 test modules (35 tests)** in order from lowest-level units up to full UI/integration:

| Test File | What It Tests |
| :--- | :--- |
| [tests/test_units.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_units.py) | Half-inch integer constants, imperial parsing (`½"`), formatting, sqft |
| [tests/test_rules_engine.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_rules_engine.py) | Minimum dimension errors, catalog overrides, walkability vs adjacency, overlap & dimension lock |
| [tests/test_topology.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_topology.py) | `MultiGraph` vs walkable subgraph, `VENTILATION_CONNECTION` non-walkability |
| [tests/test_solver.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_solver.py) | OR-Tools integer layout solving, `open_sides` party-wall ventilation vs detached, `SolverError` |
| [tests/test_geometry.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_geometry.py) | Shared wall deduplication, non-mutation, `seg_start` bounds, `open_sides` window gating, mandatory door/window gate errors |
| [tests/test_renderer_export.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_renderer_export.py) | End-to-end `SVG`, `PNG`, `PDF`, and `DXF` (including `SymbolBundle` parity and straight staircase fallback) |
| [tests/test_integration_25x50.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_integration_25x50.py) | Full `25' × 50'` residential benchmark (12 spaces including bedrooms, kitchen, drg.room, lobby, toilets, store, O.T.S., staircase, porch, verandah) |
| [tests/test_input_parser.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_input_parser.py) | Free-text plot + room-name parsing and generation without target dimensions |
| [tests/test_dataset_adapter.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_dataset_adapter.py) | Config aliases, null/0 dimension flex, deduplication, `dataset_518.json` discovery, rejected entry blocking |
| [tests/test_web_ui.py](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/tests/test_web_ui.py) | Web UI `/api/config`, `generate_plan_payload` (`open_sides`) + multi-plan `export_plan_bytes` cache isolation + error handling |

### Packaging, CI, Docs & Git Configuration (Root & `.github/`)
| File | Role |
| :--- | :--- |
| [pyproject.toml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/pyproject.toml) | Python package build metadata (`floorplan-gen`), dependency list, and `pytest` config |
| [requirements.txt](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/requirements.txt) | Direct `pip` dependency list for environment setup |
| [.github/workflows/ci.yml](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.github/workflows/ci.yml) | GitHub Actions CI: sets up Python 3.12 on `ubuntu-latest`, installs `libcairo2` + `fonts-liberation`, installs `.[dev]`, and runs `pytest -v` on push/PR |
| [.gitignore](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/.gitignore) | Excludes `.venv/`, `__pycache__/`, `.pytest_cache/`, `*.egg-info/`, `output/`, and editor/OS temp files from Git |
| [LICENSE](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/LICENSE) | MIT open-source license |
| [README.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/README.md) | Repository front page with quick-start guide, stack summary, and structure |
| [PROJECT_IMPLEMENTATION_DETAILS.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/PROJECT_IMPLEMENTATION_DETAILS.md) | Complete engineering reference (library matrix, rules catalog, error codes, and all 9 post-implementation updates) |
| [PROJECT_FLOW.md](file:///home/kushalgirdhar/Desktop/FloorPlan_200_Dataset/PROJECT_FLOW.md) | This end-to-end execution flow and complete file-by-file map |
