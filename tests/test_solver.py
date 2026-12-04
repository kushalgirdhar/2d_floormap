"""Unit tests for the OR-Tools CP-SAT LayoutSolver."""

import pytest

from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    PlotSide,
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
        open_sides=[PlotSide.FRONT, PlotSide.REAR, PlotSide.LEFT, PlotSide.RIGHT],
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


def test_row_house_front_only_requires_ots_or_open_sides():
    rooms = [
        RoomRequirement(id="porch", type=RoomType.PORCH, target_width=216, target_length=240, allow_dimension_flex=True),
        RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=240, target_length=288, allow_dimension_flex=True),
        RoomRequirement(id="kitchen", type=RoomType.KITCHEN, target_width=168, target_length=216, allow_dimension_flex=True),
        RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM, target_width=240, target_length=264, allow_dimension_flex=True),
        RoomRequirement(id="bedroom_2", type=RoomType.BEDROOM, target_width=240, target_length=264, allow_dimension_flex=True),
        RoomRequirement(id="bedroom_3", type=RoomType.BEDROOM, target_width=240, target_length=264, allow_dimension_flex=True),
        RoomRequirement(id="toilet_1", type=RoomType.TOILET, target_width=96, target_length=144, allow_dimension_flex=True),
    ]
    row_spec = PlotSpec(
        width=feet_to_units(22),
        length=feet_to_units(55),
        open_sides=[PlotSide.FRONT],
        rooms=rooms,
    )

    # Default config ignores window hard-fail so row_spec solves gracefully with warnings
    engine = ArchitecturalRulesEngine()
    topo_row, _ = TopologyBuilder(engine).build(row_spec)
    soft_layout = LayoutSolver(engine, timeout_seconds=6.0).solve(row_spec, topo_row)
    soft_report = engine.validate_solved_layout(row_spec, soft_layout)
    assert soft_report.is_valid

    # Strict opt-in enforces natural-light/ventilation across open_sides or O.T.S.
    strict_engine = ArchitecturalRulesEngine()
    strict_engine.catalog.openings.enforce_window_constraints = True
    with pytest.raises(SolverError):
        LayoutSolver(strict_engine, timeout_seconds=4.0).solve(row_spec, topo_row)

    # Detached plot (all 4 sides open) solves cleanly even under strict mode
    detached_spec = PlotSpec(
        width=feet_to_units(22),
        length=feet_to_units(55),
        open_sides=[PlotSide.FRONT, PlotSide.REAR, PlotSide.LEFT, PlotSide.RIGHT],
        rooms=rooms,
    )
    topo_det, _ = TopologyBuilder(strict_engine).build(detached_spec)
    layout = LayoutSolver(strict_engine, timeout_seconds=6.0).solve(detached_spec, topo_det)
    report = strict_engine.validate_solved_layout(detached_spec, layout)
    assert report.is_valid, [e.message for e in report.errors]


def test_same_type_wet_rooms_never_share_wall_and_toilet_touches_bedroom():
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.rules.engine import _shared_wall_span

    engine = ArchitecturalRulesEngine()
    spec = build_spec_from_prompt(
        "25x50",
        "2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch",
        open_sides=["front"],
    )
    topo, _ = TopologyBuilder(engine).build(spec)
    layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
    report = engine.validate_solved_layout(spec, layout)
    assert report.is_valid, [e.message for e in report.errors]

    by_id = {r.id: r for r in layout.rooms}
    # Two toilets must NEVER share a wall segment
    assert _shared_wall_span(by_id["toilet_1"], by_id["toilet_2"], layout.internal_wall_thickness) == 0

    # Each toilet shares a wall with at least one bedroom
    bedrooms = [r for r in layout.rooms if r.type == RoomType.BEDROOM]
    for tid in ("toilet_1", "toilet_2"):
        assert any(
            _shared_wall_span(by_id[tid], b, layout.internal_wall_thickness) > 0 for b in bedrooms
        ), f"{tid} did not share a wall with any bedroom"


def test_tight_plot_option_b_fallback_warns_when_separation_impossible():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=18 + 153 + 18,
        length=18 + 168 + 9 + 96 + 18,
        open_sides=[PlotSide.FRONT],
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=153, target_length=168),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET, target_width=72, target_length=96),
            RoomRequirement(id="toilet_2", type=RoomType.TOILET, target_width=72, target_length=96),
        ],
    )
    topo, _ = TopologyBuilder(engine).build(spec)
    layout = LayoutSolver(engine, timeout_seconds=5.0).solve(spec, topo)
    report = engine.validate_solved_layout(spec, layout)
    assert report.is_valid
    assert any(w.code == "SAME_TYPE_SHARED_WALL" for w in report.warnings)


def test_large_plots_fill_space_without_dead_voids_between_toilets():
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.rules.engine import _shared_wall_span

    engine = ArchitecturalRulesEngine()
    min_gap = engine.catalog.solver_config.min_non_adjacent_gap_units
    cases = [
        ("40x50", "2 bedrooms, kitchen, drawing room, 2 toilets, store, ots, staircase, porch"),
        ("40x60", "bedroom, drawing room, kitchen, 2 toilets, ots, store, staircase, porch"),
    ]
    for plot_str, rooms_str in cases:
        spec = build_spec_from_prompt(plot_str, rooms_str, open_sides=["front"])
        topo, _ = TopologyBuilder(engine).build(spec)
        layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
        report = engine.validate_solved_layout(spec, layout)
        assert report.is_valid, (plot_str, [e.message for e in report.errors])
        assert not any(w.code == "SAME_TYPE_SHARED_WALL" for w in report.warnings), plot_str

        by_id = {r.id: r for r in layout.rooms}
        t1, t2 = by_id["toilet_1"], by_id["toilet_2"]
        assert _shared_wall_span(t1, t2, layout.internal_wall_thickness) == 0

        # If two toilets share an axis band, their separation must accommodate a real room (>= min_gap)
        y_overlap = min(t1.y + t1.length, t2.y + t2.length) - max(t1.y, t2.y)
        x_overlap = min(t1.x + t1.width, t2.x + t2.width) - max(t1.x, t2.x)
        if y_overlap > 0:
            x_gap = max(t2.x - (t1.x + t1.width), t1.x - (t2.x + t2.width))
            assert x_gap >= min_gap, f"{plot_str}: narrow trapped X gap {x_gap} < {min_gap}"
        if x_overlap > 0:
            y_gap = max(t2.y - (t1.y + t1.length), t1.y - (t2.y + t2.length))
            assert y_gap >= min_gap, f"{plot_str}: narrow trapped Y gap {y_gap} < {min_gap}"

        # Total room area should fill the plot without unutilized exterior notches or dead voids
        fill_ratio = sum(r.width * r.length for r in layout.rooms) / (spec.width * spec.length)
        assert fill_ratio >= 0.85, f"{plot_str}: low plot utilization {fill_ratio:.3f}"
