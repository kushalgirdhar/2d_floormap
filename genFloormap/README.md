# genFloormap — Standalone 2D Floor Plan Generator CLI

Self-contained production runtime extracted for use in external projects. Generates **`.png`** architectural floor plans and structured **`.json`** details from plot dimensions and room names using deterministic constraint programming and computational geometry (zero ML).

---

## 1. Quick Setup in Another Project

### System Prerequisites
- Python **3.10+** (tested on Python 3.12)
- **Cairo** (`libcairo2` on Ubuntu/Debian) + serif fonts (e.g., `fonts-liberation`)

### Create a Virtual Environment & Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Files in This Folder (7 Working Files)
- `genFloormap.py` — CLI entry point
- `ui.py` — Standalone CAD Studio Web UI (`http://127.0.0.1:8050`)
- `models.py` — units, Pydantic schemas, validation gates
- `rules.py` — config loader, zoning, relationship rules, input parser
- `solver.py` — topology builder, CP-SAT solver, void shaping
- `cad_render.py` — walls/openings geometry, CAD symbols, SVG/PNG/PDF/DXF exporter
- `default_rules.json` — architectural rules, aliases, solver weights, & styles

### Web Studio UI (`ui.py`)
```bash
.venv/bin/python genFloormap/ui.py --port 8050
```
Open `http://127.0.0.1:8050` in your browser.

---

## 2. Usage

Provide both `--input` (plot dimensions followed by room list) and `--output` (the exact folder path or `.png` file path where the files should be saved). **No automatic `output/` folder is created** — files are saved directly at your `--output` path, and the full JSON is printed to `stdout`.

### Basic CLI Usage
```bash
# Save into a folder (auto-named <plot>_<timestamp>_<id>.png + .json inside /path/to/save_folder):
python genFloormap.py --input "20x30 2 bedrooms, kitchen, living room, 2 toilets, store, ots, stairs, porch" --output "/path/to/save_folder"

# Save with an explicit filename (/path/to/save_folder/plan_20x30.png + .json):
python genFloormap.py --input "20x30 2 bedrooms, kitchen, living room, 2 toilets, store, ots, stairs, porch" --output "/path/to/save_folder/plan_20x30.png"
```

### Optional Flags
| Flag | Default | Description |
| :--- | :--- | :--- |
| `--input` | *(required)* | Combined plot dimensions + room list string |
| `--output` | *(required)* | Target directory path (or file path like `/path/plan.png`) |
| `--open-sides` | `front` | Space-separated open exterior sides: `front`, `rear`, `left`, `right` |
| `--name` | auto unique (`<plot>_<timestamp>_<id>`) | Output filename stem without extension (when `--output` is a folder) |
| `--formats` | `png` | Formats to export alongside `.json`: `png`, `svg`, `pdf`, `dxf` |
| `--title` | *(none)* | Optional heading title rendered at top of drawing |
| `--config` | bundled `default_rules.json` | Path to a custom rules/style JSON override file |
| `--timeout` | config (`10.0`) | Solver timeout in seconds |

Example with options:
```bash
python genFloormap.py --input "40x60 2 bedrooms, dining room, living room, kitchen, 2 toilets, pooja, ots, store, stairs, lobby, porch" \
  --output "/path/to/save_folder" \
  --open-sides front rear \
  --formats png svg pdf \
  --name custom_40x60
```

---

## 3. JSON Output Format

On success (exit code `0`), writes `<out>/<name>.json` and prints JSON to `stdout`:
```json
{
  "ok": true,
  "id": "40x50_20261204_154510_a3f1c2",
  "plot": "40' × 50'",
  "plot_width_inches": 480.0,
  "plot_length_inches": 600.0,
  "area_sqft": 2000.0,
  "open_sides": ["front"],
  "output_dir": "/path/to/cwd/output",
  "files": {
    "png": "/path/to/cwd/output/40x50_20261204_154510_a3f1c2.png",
    "json": "/path/to/cwd/output/40x50_20261204_154510_a3f1c2.json"
  },
  "rooms": [
    {
      "id": "bedroom_1",
      "type": "bedroom",
      "category": "enclosed",
      "label": "BED ROOM 16'-7\"X17'-11\"",
      "x_inches": 9.0,
      "y_inches": 9.0,
      "width_inches": 199.0,
      "length_inches": 215.0,
      "area_sqft": 297.12,
      "rects": [
        {"x_inches": 9.0, "y_inches": 9.0, "width_inches": 199.0, "length_inches": 215.0}
      ]
    }
  ],
  "counts": {"rooms": 10, "walls": 32, "doors": 9, "windows": 6},
  "warnings": []
}
```

On invalid input or infeasible layout (exit code `1`), prints structured JSON without stack traces:
```json
{
  "ok": false,
  "error_type": "ValueError",
  "error": "...",
  "issues": []
}
```
<!-- Final Structure in genFloormap/
genFloormap.py — CLI entrypoint (cli.py) with local directory import guard
ui.py — standalone CAD Studio web UI
models.py — units + schema + validation
rules.py — catalog + zoning + relationships + engine + input_parser
solver.py — topology + shaping + solver
cad_render.py — geometry + symbols + renderer_svg + renderer_dxf + exporter
default_rules.json — full rules, aliases, solver weights, & style config -->