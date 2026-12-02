"""Unit tests for the OR-Tools CP-SAT LayoutSolver."""

import pytest

from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
)
from floorplan_gen.solver import LayoutSolver, SolverError
from floorplan_gen.topology import TopologyBuilder
from floorplan_gen.units import feet_to_units


def test_solver_produces_exact_integer_non_overlapping_layout():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(40),
        rooms=[
            RoomRequirement(id="porch", type=RoomType.PORCH, target_width=240, target_length=240),
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=240, target_length=240),
            RoomRequirement(id="kitchen", type=RoomType.KITCHEN, target_width=168, target_length=216),
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM, target_width=240, target_length=264),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET, target_width=96, target_length=144),
        ],
    )
    topo, topo_report = TopologyBuilder(engine).build(spec)
    assert topo_report.is_valid

    layout = LayoutSolver(engine, timeout_seconds=5.0).solve(spec, topo)
    report = engine.validate_solved_layout(spec, layout)
    assert report.is_valid, [e.message for e in report.errors]
    assert all(isinstance(r.x, int) and isinstance(r.y, int) for r in layout.rooms)


def test_solver_raises_on_impossible_oversized_rooms():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(15),
        length=feet_to_units(20),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=300, target_length=300),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM, target_width=300, target_length=300),
        ],
        relationships=[
            RelationshipRule(source="lobby", target="bed_1", relationship=RelationshipType.DOOR_CONNECTION)
        ],
    )
    topo, _ = TopologyBuilder(engine).build(spec)
    with pytest.raises(SolverError):
        LayoutSolver(engine, timeout_seconds=2.0).solve(spec, topo)
