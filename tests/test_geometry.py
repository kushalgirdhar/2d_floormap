"""Unit tests for Shapely GeometryBuilder, shared walls, openings, and GeometryValidationGate."""

import pytest

from floorplan_gen.geometry import GeometryBuilder, _find_free_offset
from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    DoorOpening,
    PlotSide,
    RelationshipRule,
    RelationshipType,
    RoomCategory,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    WallKind,
)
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
