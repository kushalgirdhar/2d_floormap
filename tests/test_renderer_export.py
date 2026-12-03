"""Unit tests for SVG rendering and PNG / PDF / DXF exports."""

from pathlib import Path

import ezdxf

from floorplan_gen.exporter import FloorPlanPipeline
from floorplan_gen.schema import PlotSpec, RoomCategory, RoomRequirement, RoomType, SolvedRoom, StaircaseSpec
from floorplan_gen.symbols import LinePrimitive, build_staircase_symbols
from floorplan_gen.units import feet_to_units


def test_svg_png_pdf_dxf_export(tmp_path: Path):
    spec = PlotSpec(
        id="render_smoke",
        width=feet_to_units(25),
        length=feet_to_units(35),
        title="TEST FLOOR PLAN",
        rooms=[
            RoomRequirement(id="porch", type=RoomType.PORCH, target_width=240, target_length=192),
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=240, target_length=216),
            RoomRequirement(id="kitchen", type=RoomType.KITCHEN, target_width=168, target_length=192),
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM, target_width=240, target_length=264),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET, target_width=96, target_length=144),
        ],
    )
    pipeline = FloorPlanPipeline(timeout_seconds=8.0)
    result = pipeline.run(spec)

    # Pure SVG verification
    svg_text = result.svg_drawing.as_svg()
    assert "<svg" in svg_text
    assert "BED ROOM" in svg_text
    assert "TEST FLOOR PLAN" in svg_text

    # All export formats from the exact same finalized geometry model
    exported = pipeline.export_all(
        result, out_dir=tmp_path, stem="smoke_plan", formats=("svg", "png", "pdf", "dxf")
    )
    for fmt in ("svg", "png", "pdf", "dxf"):
        assert exported[fmt].exists()
        assert exported[fmt].stat().st_size > 200
    assert exported["png"].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # DXF parity: verify SymbolBundle layers (DIMENSIONS, DOORS, WINDOWS, WALLS) are exported
    doc = ezdxf.readfile(exported["dxf"])
    layers_present = {e.dxf.layer for e in doc.modelspace()}
    assert "WALLS" in layers_present
    assert "DOORS" in layers_present
    assert "DIMENSIONS" in layers_present


def test_narrow_staircase_uses_straight_flight():
    narrow_stair = SolvedRoom(
        id="staircase",
        type=RoomType.STAIRCASE,
        category=RoomCategory.CIRCULATION,
        label="STAIRCASE\n3'-6\"X12'-0\"",
        x=18,
        y=18,
        width=84,   # 42 in < 66 in narrow threshold
        length=288,
    )
    spec = StaircaseSpec(room_id="staircase", tread_units=20, width_units=84)
    prims = build_staircase_symbols([narrow_stair], [spec])
    horizontal_treads = [p for p in prims if isinstance(p, LinePrimitive) and abs(p.y1 - p.y2) < 1e-6]
    assert len(horizontal_treads) >= 8
    assert all(p.x1 == 9.0 and p.x2 == 51.0 for p in horizontal_treads)
