"""Unit tests for Shapely GeometryBuilder, shared walls, openings, and GeometryValidationGate."""

import pytest

from floorplan_gen.geometry import GeometryBuilder, _find_free_offset
from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    DoorOpening,
    PlotSide,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomCategory,
    RoomRequirement,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    WallKind,
)
from floorplan_gen.shaping import shape_layout_voids
from floorplan_gen.units import feet_to_units
from floorplan_gen.validation import ValidationGateError, validate_geometry_gate


def _sample_two_room_layout(open_sides: list[PlotSide] | None = None) -> SolvedLayout:
    return SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(25),
        open_sides=open_sides or [PlotSide.FRONT, PlotSide.REAR, PlotSide.LEFT, PlotSide.RIGHT],
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY\n10'-0\"X12'-0\"",
                x=18,
                y=18,
                width=240,
                length=288,
            ),
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM\n10'-0\"X12'-0\"",
                x=18 + 240 + 9,  # Exact 4.5" (9-unit) internal wall gap
                y=18,
                width=240,
                length=288,
            ),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="bedroom_1",
                relationship=RelationshipType.DOOR_CONNECTION,
            )
        ],
    )


def test_shared_wall_is_deduplicated_and_door_fits():
    engine = ArchitecturalRulesEngine()
    layout = _sample_two_room_layout()
    snapshot = layout.model_dump()
    artifacts = GeometryBuilder(engine).build(layout)
    # Builder must never mutate the input SolvedLayout
    assert layout.model_dump() == snapshot

    shared_walls = [w for w in artifacts.model.walls if w.kind == WallKind.SHARED]
    assert len(shared_walls) == 1
    assert set(shared_walls[0].room_ids) == {"lobby", "bedroom_1"}
    assert shared_walls[0].thickness == 9

    assert len(artifacts.model.doors) == 1
    assert artifacts.model.doors[0].wall_id == shared_walls[0].id
    assert len(artifacts.model.windows) >= 1

    report = validate_geometry_gate(artifacts.model)
    assert report.is_valid


def test_geometry_gate_rejects_door_outside_wall():
    engine = ArchitecturalRulesEngine()
    artifacts = GeometryBuilder(engine).build(_sample_two_room_layout())
    bad_door = DoorOpening(
        id="D_BAD",
        wall_id=artifacts.model.walls[0].id,
        width=9999,
        position_along_wall=0,
        x1=0,
        y1=0,
        x2=9999,
        y2=9,
        opening_direction="east",
        connected_rooms=("lobby", "bedroom_1"),
    )
    artifacts.model.doors.append(bad_door)
    with pytest.raises(ValidationGateError) as exc:
        validate_geometry_gate(artifacts.model)
    assert any(e.code == "DOOR_OUTSIDE_WALL" for e in exc.value.report.errors)


def test_find_free_offset_strictly_clamps_to_segment_start():
    # Cannot slide left below seg_start=120 even if occupied blocks [120, 180]
    assert (
        _find_free_offset(
            seg_start=120,
            preferred_start=120,
            seg_end=240,
            width=72,
            occupied=[(120, 180)],
            wall_len=300,
        )
        is None
    )
    pos = _find_free_offset(
        seg_start=120,
        preferred_start=90,
        seg_end=260,
        width=72,
        occupied=[],
        wall_len=300,
    )
    assert pos is not None and pos >= 120 and pos + 72 <= 260


def test_open_sides_front_blocks_party_wall_windows_and_gate_catches_missing():
    # bedroom_1 is in rear corner touching REAR/LEFT/RIGHT, while lobby sits below it at FRONT
    engine = ArchitecturalRulesEngine()
    layout = SolvedLayout(
        plot_width=18 + 240 + 18,
        plot_length=18 + 288 + 9 + 267 + 18,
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
                width=240,
                length=288,
            ),
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY",
                x=18,
                y=18 + 288 + 9,
                width=240,
                length=267,
            ),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="bedroom_1",
                relationship=RelationshipType.DOOR_CONNECTION,
            )
        ],
    )
    artifacts = GeometryBuilder(engine).build(layout)
    bedroom = next(r for r in artifacts.model.layout.rooms if r.id == "bedroom_1")
    assert bedroom.window_ids == []
    assert "bedroom_1" in artifacts.model.unplaced_required_windows
    # Default config warns instead of blocking; strict opt-in enforces error
    report = validate_geometry_gate(artifacts.model)
    assert any(w.code == "MISSING_REQUIRED_WINDOW" for w in report.warnings)
    with pytest.raises(ValidationGateError) as exc:
        validate_geometry_gate(artifacts.model, enforce_required_windows=True)
    assert any(e.code == "MISSING_REQUIRED_WINDOW" for e in exc.value.report.errors)


def test_geometry_gate_rejects_unplaced_mandatory_door():
    engine = ArchitecturalRulesEngine()
    layout = SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(25),
        open_sides=[PlotSide.REAR, PlotSide.LEFT],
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
                width=240,
                length=240,
            ),
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM",
                x=18 + 240 + 9,
                y=18 + 216,  # Only 24 units (12") vertical overlap -> smaller than 72-unit door!
                width=240,
                length=240,
            ),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="bedroom_1",
                relationship=RelationshipType.DOOR_CONNECTION,
                mandatory=True,
            )
        ],
    )
    artifacts = GeometryBuilder(engine).build(layout)
    assert ("lobby", "bedroom_1") in artifacts.model.unplaced_door_connections
    with pytest.raises(ValidationGateError) as exc:
        validate_geometry_gate(artifacts.model)
    assert any(e.code == "MISSING_MANDATORY_DOOR" for e in exc.value.report.errors)


def test_l_shape_void_absorption_and_open_stair_threshold():
    """Verify Porch absorbs >=3' staircase corner into L-shape while Bedroom stays rectangular."""
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        id="lshape_test",
        width=feet_to_units(25),
        length=feet_to_units(30),
        open_sides=[PlotSide.FRONT],
        rooms=[
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM),
            RoomRequirement(id="porch", type=RoomType.PORCH),
            RoomRequirement(id="staircase", type=RoomType.STAIRCASE),
        ],
    )
    layout = SolvedLayout(
        plot_width=spec.width,
        plot_length=spec.length,
        open_sides=[PlotSide.FRONT],
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM\n23'-6\"X11'-3\"",
                x=18,
                y=18,
                width=564,
                length=270,
            ),
            SolvedRoom(
                id="porch",
                type=RoomType.PORCH,
                category=RoomCategory.OPEN,
                label="PORCH\n15'-11\"X16'-10½\"",
                x=18,
                y=297,
                width=382,
                length=405,
            ),
            SolvedRoom(
                id="staircase",
                type=RoomType.STAIRCASE,
                category=RoomCategory.CIRCULATION,
                label="STAIRCASE\n7'-2½\"X8'-6\"",
                x=409,
                y=498,
                width=173,
                length=204,
            ),
        ],
        relationships=[
            RelationshipRule(
                source="porch",
                target="bedroom_1",
                relationship=RelationshipType.DOOR_CONNECTION,
            ),
            RelationshipRule(
                source="porch",
                target="staircase",
                relationship=RelationshipType.OPEN_ARCH_CONNECTION,
            ),
        ],
    )

    shaped = shape_layout_voids(spec, layout, engine)
    porch = next(r for r in shaped.rooms if r.id == "porch")
    bed = next(r for r in shaped.rooms if r.id == "bedroom_1")

    # Bedroom is NOT allowed to L-shape; Porch absorbs the void into L-wings while keeping core label
    assert len(bed.all_rects) == 1
    assert len(porch.all_rects) >= 2
    assert porch.label == "PORCH\n15'-11\"X16'-10½\""

    artifacts = GeometryBuilder(engine).build(shaped)
    report = validate_geometry_gate(artifacts.model)
    assert report.is_valid
    # L-shaped porch polygon has more than 5 vertices (rectangle = 5 closed coords)
    assert len(artifacts.room_polygons["porch"]) > 5

    # Walls between Porch and Staircase use dashed OPEN_THRESHOLD (Option A)
    stair_porch_walls = [
        w
        for w in artifacts.model.walls
        if set(w.room_ids) == {"porch", "staircase"}
    ]
    assert len(stair_porch_walls) >= 2
    assert all(w.kind == WallKind.OPEN_THRESHOLD and w.is_dashed for w in stair_porch_walls)


def test_zero_gap_open_stair_side_has_no_black_wall_or_corner_stub():
    """Zero-gap Staircase<->Porch edge emits only dashed OPEN_THRESHOLD and trims front wall flush."""
    from shapely.geometry import Polygon, box as sbox
    from floorplan_gen.units import units_to_inches

    engine = ArchitecturalRulesEngine()
    layout = SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(30),
        open_sides=[PlotSide.FRONT],
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="staircase",
                type=RoomType.STAIRCASE,
                category=RoomCategory.CIRCULATION,
                label="STAIRCASE\n8'-0\"X10'-0\"",
                x=18,
                y=462,
                width=192,
                length=240,
            ),
            SolvedRoom(
                id="porch",
                type=RoomType.PORCH,
                category=RoomCategory.OPEN,
                label="PORCH",
                x=210,  # Zero-gap flush right edge of staircase (18 + 192 = 210)
                y=462,
                width=372,
                length=258,  # Extends to front edge plot_l = 720
            ),
        ],
        relationships=[
            RelationshipRule(
                source="porch",
                target="staircase",
                relationship=RelationshipType.OPEN_ARCH_CONNECTION,
                mandatory=True,
            )
        ],
    )
    artifacts = GeometryBuilder(engine).build(layout)

    # 1. No solid internal wall along x=210 between staircase and porch
    solid_at_open_side = [
        w
        for w in artifacts.model.walls
        if not w.is_dashed and w.orientation == "vertical" and w.x1 <= 219 and w.x2 >= 201 and w.y1 >= 462
    ]
    assert solid_at_open_side == []
    assert any(
        w.kind == WallKind.OPEN_THRESHOLD and w.is_dashed and set(w.room_ids) == {"staircase", "porch"}
        for w in artifacts.model.walls
    )

    # 2. Front external wall under staircase stops flush at x=210 (zero stub inside porch)
    front_stair_walls = [
        w for w in artifacts.model.walls if w.kind == WallKind.EXTERNAL and w.exterior_side == PlotSide.FRONT
    ]
    assert all(w.x2 <= 210 for w in front_stair_walls)

    porch_box = sbox(units_to_inches(210), units_to_inches(462), units_to_inches(582), units_to_inches(720))
    for poly in artifacts.wall_solid_polygons:
        sp = Polygon(poly.exterior, poly.interiors)
        assert sp.intersection(porch_box).area < 1e-4


def test_trapped_interior_hole_never_creates_external_wall_or_fake_window():
    """Verify walls around an enclosed dead pocket stay internal and never place fake vents."""
    engine = ArchitecturalRulesEngine()
    # Ring of 4 rooms surrounding an enclosed interior pocket [267..363, 267..363] with only FRONT open
    layout = SolvedLayout(
        plot_width=624,
        plot_length=624,
        open_sides=[PlotSide.FRONT],
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(id="toilet", type=RoomType.TOILET, category=RoomCategory.ENCLOSED, label="TOILET", x=18, y=18, width=588, length=240),
            SolvedRoom(id="bed_left", type=RoomType.BEDROOM, category=RoomCategory.ENCLOSED, label="BED", x=18, y=267, width=240, length=96),
            SolvedRoom(id="bed_right", type=RoomType.BEDROOM, category=RoomCategory.ENCLOSED, label="BED", x=372, y=267, width=234, length=96),
            SolvedRoom(id="lobby", type=RoomType.LOBBY, category=RoomCategory.CIRCULATION, label="LOBBY", x=18, y=372, width=588, length=234),
        ],
        relationships=[],
    )
    artifacts = GeometryBuilder(engine).build(layout)
    # Toilet bottom wall at y=258 faces enclosed interior hole: must NOT become EXTERNAL or hold a ventilator
    hole_facing_walls = [w for w in artifacts.model.walls if "toilet" in w.room_ids and w.y1 == 258]
    assert any(w.kind == WallKind.INTERNAL and w.exterior_side is None and w.thickness == 9 for w in hole_facing_walls)
    assert all(w.kind != WallKind.EXTERNAL and w.exterior_side is None for w in hole_facing_walls)
    assert all(w.room_id != "toilet" for w in artifacts.model.windows)
