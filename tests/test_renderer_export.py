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
    assert "MAIN GATE" in svg_text
    assert "RAMP" in svg_text
    assert f'fill="{pipeline.rules_engine.catalog.style.wall_fill_color}" fill-rule="evenodd"' in svg_text

    # All export formats from the exact same finalized geometry model
    exported = pipeline.export_all(
        result, out_dir=tmp_path, stem="smoke_plan", formats=("svg", "png", "pdf", "dxf")
    )
    for fmt in ("svg", "png", "pdf", "dxf"):
        assert exported[fmt].exists()
        assert exported[fmt].stat().st_size > 200
    assert exported["png"].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # DXF parity: verify SymbolBundle layers (DIMENSIONS, DOORS, WINDOWS, WALLS) + MAIN GATE text are exported
    doc = ezdxf.readfile(exported["dxf"])
    layers_present = {e.dxf.layer for e in doc.modelspace()}
    assert "WALLS" in layers_present
    assert "DOORS" in layers_present
    assert "DIMENSIONS" in layers_present
    dxf_texts = [e.dxf.text for e in doc.modelspace() if e.dxftype() == "TEXT"]
    assert any("MAIN GATE" in t for t in dxf_texts)


def test_main_gate_and_ramp_work_without_porch_and_respect_toggle():
    from floorplan_gen.schema import GeometryModel, SolvedLayout, StyleConfig
    from floorplan_gen.symbols import ArcPrimitive, build_extra_cad_symbols

    # Plan with NO Porch (only Lobby at Front) still gets Main Gate + Ramp
    layout = SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(30),
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY",
                x=18,
                y=18,
                width=564,
                length=684,
            )
        ],
    )
    geom = GeometryModel(
        layout=layout,
        walls=[],
        doors=[],
        windows=[],
        plot_bounds=(0, 0, layout.plot_width, layout.plot_length),
    )
    extras_on = build_extra_cad_symbols(geom, style=StyleConfig(show_main_gate=True, show_main_gate_ramp=True))
    assert any(isinstance(p, ArcPrimitive) for p in extras_on)
    assert any(getattr(p, "text", "") == "MAIN GATE" for p in extras_on)
    assert any(getattr(p, "text", "") == "RAMP" for p in extras_on)

    extras_off = build_extra_cad_symbols(geom, style=StyleConfig(show_main_gate=False))
    assert not any(isinstance(p, ArcPrimitive) for p in extras_off)
    assert not any(getattr(p, "text", "") == "MAIN GATE" for p in extras_off)


def test_front_entry_priority_gate_carving_and_private_room_guard():
    from shapely.geometry import Polygon, box as sbox
    from floorplan_gen.geometry import select_main_gate_span_units
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.schema import SolvedLayout, StyleConfig
    from floorplan_gen.units import units_to_inches

    # 1. Without porch, lobby anchors to front road and gets carved Main Gate (not bedroom!)
    spec_lobby = build_spec_from_prompt("20x20", "bedroom, kitchen, lobby, toilet")
    res_lobby = FloorPlanPipeline().run(spec_lobby)
    lobby = next(r for r in res_lobby.artifacts.model.layout.rooms if r.type == RoomType.LOBBY)
    assert lobby.y2 == res_lobby.artifacts.model.layout.plot_length - res_lobby.artifacts.model.layout.external_wall_thickness

    gate_info = select_main_gate_span_units(res_lobby.artifacts.model.layout, StyleConfig())
    assert gate_info is not None
    gate_room, gx1_u, gx2_u, _, _ = gate_info
    assert gate_room.type == RoomType.LOBBY
    # No window placed overlapping Main Gate span, and front black wall is carved open across gate
    assert not any(
        w.y2 == res_lobby.artifacts.model.layout.plot_length and w.x1 < gx2_u and w.x2 > gx1_u
        for w in res_lobby.artifacts.model.windows
    )
    gate_cut = sbox(
        units_to_inches(gx1_u) + 0.1,
        units_to_inches(res_lobby.artifacts.model.layout.plot_length - res_lobby.artifacts.model.layout.external_wall_thickness) + 0.1,
        units_to_inches(gx2_u) - 0.1,
        units_to_inches(res_lobby.artifacts.model.layout.plot_length) - 0.1,
    )
    for poly in res_lobby.artifacts.wall_solid_polygons:
        assert Polygon(poly.exterior, poly.interiors).intersection(gate_cut).area < 1e-4

    # 2. Without porch or lobby, living_room anchors to front and receives Main Gate
    spec_living = build_spec_from_prompt("25x30", "bedroom, kitchen, living room, toilet")
    res_living = FloorPlanPipeline().run(spec_living)
    gate_living = select_main_gate_span_units(res_living.artifacts.model.layout, StyleConfig())
    assert gate_living is not None and gate_living[0].type == RoomType.LIVING_ROOM

    # 3. Private-only front rooms never receive Main Gate
    private_only = SolvedLayout(
        plot_width=feet_to_units(20),
        plot_length=feet_to_units(20),
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM",
                x=18,
                y=18,
                width=444,
                length=444,
            )
        ],
    )
    assert select_main_gate_span_units(private_only, StyleConfig()) is None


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


def test_custom_config_wall_and_style_overrides():
    import json
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.renderer_dxf import DXFRenderer
    from floorplan_gen.rules import ArchitecturalRulesEngine, RoomCatalog
    from floorplan_gen.rules.catalog import DEFAULT_RULES_PATH
    from floorplan_gen.geometry import GeometryBuilder

    raw = json.loads(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))
    raw["walls"]["external_wall_thickness"] = 12
    raw["walls"]["internal_wall_thickness"] = 6
    raw["walls"]["open_threshold_thickness"] = 4
    raw["style"]["dxf_layer_colors"]["WALLS"] = 2
    raw["style"]["stair_up_label"] = "GO UP"
    catalog = RoomCatalog(raw)

    spec = build_spec_from_prompt("25x40", "2 bedrooms, kitchen, lobby, toilet, porch, stairs", catalog=catalog)
    assert spec.external_wall_thickness == 12
    assert spec.internal_wall_thickness == 6

    result = FloorPlanPipeline(ArchitecturalRulesEngine(catalog=catalog)).run(spec)
    open_thresh = [w for w in result.artifacts.model.walls if w.kind.value == "open_threshold"]
    if open_thresh:
        assert all(w.thickness == 4 for w in open_thresh)
    assert any(getattr(p, "text", "") == "GO UP" for p in result.symbols.stairs)

    dxf_doc = DXFRenderer(style=catalog.style).build_document(result.artifacts, result.symbols)
    assert dxf_doc.layers.get("WALLS").dxf.color == 2


def test_ots_window_tags_stay_on_host_side_and_stair_only_opens_arch_parent():
    from floorplan_gen.geometry import GeometryBuilder
    from floorplan_gen.rules import ArchitecturalRulesEngine
    from floorplan_gen.schema import PlotSide, RelationshipRule, RelationshipType, SolvedLayout, WallKind
    from floorplan_gen.symbols import build_window_symbols

    engine = ArchitecturalRulesEngine()
    # Staircase touches Lobby (OPEN_ARCH) and Porch (non-arch side): only Lobby edge opens as dashed threshold
    layout = SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(30),
        open_sides=[PlotSide.FRONT],
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM",
                x=18,
                y=18,
                width=264,
                length=240,
            ),
            SolvedRoom(
                id="ots",
                type=RoomType.OTS,
                category=RoomCategory.OPEN,
                label="O.T.S.",
                x=18 + 264 + 9,
                y=18,
                width=144,
                length=240,
            ),
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY",
                x=18,
                y=18 + 240 + 9,
                width=264,
                length=216,
            ),
            SolvedRoom(
                id="staircase",
                type=RoomType.STAIRCASE,
                category=RoomCategory.CIRCULATION,
                label="STAIRCASE",
                x=18 + 264,
                y=18 + 240 + 9,
                width=192,
                length=216,
            ),
            SolvedRoom(
                id="porch",
                type=RoomType.PORCH,
                category=RoomCategory.OPEN,
                label="PORCH",
                x=18,
                y=18 + 240 + 9 + 216 + 9,
                width=564,
                length=210,
            ),
        ],
        relationships=[
            RelationshipRule(source="porch", target="lobby", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="bedroom_1", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="staircase", relationship=RelationshipType.OPEN_ARCH_CONNECTION),
        ],
    )
    artifacts = GeometryBuilder(engine).build(layout)
    lobby_stair = [w for w in artifacts.model.walls if set(w.room_ids) == {"lobby", "staircase"}]
    porch_stair = [w for w in artifacts.model.walls if set(w.room_ids) == {"porch", "staircase"}]
    assert lobby_stair and all(w.kind == WallKind.OPEN_THRESHOLD and w.is_dashed for w in lobby_stair)
    assert porch_stair and all(w.kind == WallKind.SHARED and not w.is_dashed for w in porch_stair)

    room_map = {r.id: r for r in layout.rooms}
    win_texts = [p for p in build_window_symbols(artifacts.model.windows, room_map=room_map) if hasattr(p, "text")]
    bed_w = next(p for p in win_texts if p.text == "W")
    assert bed_w.x < 141.0  # Left/host side inside bedroom, not pushed inside O.T.S. (x > 145.5 in)
