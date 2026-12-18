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
        "2 bedrooms, kitchen, living room, lobby, 2 toilets, store, ots, stairs, porch",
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
        ("40x50", "2 bedrooms, kitchen, living room, 2 toilets, store, ots, stairs, porch"),
        ("40x60", "bedroom, living room, kitchen, 2 toilets, ots, store, stairs, porch"),
    ]
    for plot_str, rooms_str in cases:
        spec = build_spec_from_prompt(plot_str, rooms_str, open_sides=["front"])
        topo, _ = TopologyBuilder(engine).build(spec)
        layout = LayoutSolver(engine, timeout_seconds=18.0).solve(spec, topo)
        report = engine.validate_solved_layout(spec, layout)
        assert report.is_valid, (plot_str, [e.message for e in report.errors])
        assert not any(w.code == "SAME_TYPE_SHARED_WALL" for w in report.warnings), plot_str

        by_id = {r.id: r for r in layout.rooms}
        t1, t2 = by_id["toilet_1"], by_id["toilet_2"]
        assert _shared_wall_span(t1, t2, layout.internal_wall_thickness) == 0
        assert _shared_wall_span(by_id["ots"], by_id["porch"], layout.internal_wall_thickness) == 0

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
        fill_ratio = sum(rc.width * rc.length for r in layout.rooms for rc in r.all_rects) / (spec.width * spec.length)
        assert fill_ratio >= 0.85, f"{plot_str}: low plot utilization {fill_ratio:.3f}"


def test_wide_plots_prevent_full_width_room_hogging_and_enforce_entry_and_puja_rules():
    from floorplan_gen.geometry import GeometryBuilder
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.rules.engine import _shared_wall_span

    engine = ArchitecturalRulesEngine()
    spec = build_spec_from_prompt(
        "41x62",
        "3 bedrooms, dining room, lobby, kitchen, pooja, 3 toilets, ots, stairs, porch",
        open_sides=["front"],
    )
    topo, _ = TopologyBuilder(engine).build(spec)
    layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
    inner_w = layout.plot_width - 2 * layout.external_wall_thickness

    # No single room may span the entire inner plot width on a wide plot
    for room in layout.rooms:
        assert room.width < inner_w, f"{room.id} took full width {room.width}/{inner_w}"

    # Puja and Toilet should not share a partition wall when space permits
    puja = next(r for r in layout.rooms if r.type == RoomType.PUJA)
    for toilet in (r for r in layout.rooms if r.type == RoomType.TOILET):
        assert _shared_wall_span(puja, toilet, layout.internal_wall_thickness) == 0

    # Porch <-> Lobby main entrance door stays full D1/room width (never downgraded to D3)
    geom = GeometryBuilder(engine).build(layout).model
    entry_doors = [d for d in geom.doors if set(d.connected_rooms) == {"porch", "lobby"}]
    assert len(entry_doors) == 1
    assert entry_doors[0].width >= engine.catalog.openings.room_door_width

    # Sparse big plot prompt still stays feasible via soft caps
    sparse = build_spec_from_prompt("41x62", "bedroom, living room, kitchen, toilet", open_sides=["front"])
    sparse_topo, _ = TopologyBuilder(engine).build(sparse)
    sparse_layout = LayoutSolver(engine, timeout_seconds=8.0).solve(sparse, sparse_topo)
    assert engine.validate_solved_layout(sparse, sparse_layout).is_valid

    # Deep 30x60 without porch covers rear width flush, avoids kitchen bloat, and gives habitable rooms >= D1 doors
    deep_spec = build_spec_from_prompt(
        "30x60",
        "3 bedrooms, kitchen, dining room, living room, lobby, store, puja, toilet, ots, staircase",
        open_sides=["front"],
    )
    deep_topo, _ = TopologyBuilder(engine).build(deep_spec)
    deep_layout = LayoutSolver(engine, timeout_seconds=18.0).solve(deep_spec, deep_topo)
    assert engine.validate_solved_layout(deep_spec, deep_layout).is_valid
    assert sum(r.width * r.length for r in deep_layout.rooms) / (deep_spec.width * deep_spec.length) >= 0.85
    k = next(r for r in deep_layout.rooms if r.type == RoomType.KITCHEN)
    k_cap = engine.catalog.get(RoomType.KITCHEN).max_dimension or 9999
    assert k.width <= k_cap and k.length <= k_cap
    deep_geom = GeometryBuilder(engine).build(deep_layout).model
    deep_rooms = {r.id: r for r in deep_layout.rooms}
    for d in deep_geom.doors:
        if d.is_arch:
            continue
        if all(
            engine.catalog.get(deep_rooms[rid].type).door_width >= engine.catalog.openings.room_door_width
            for rid in d.connected_rooms
        ):
            assert d.width >= engine.catalog.openings.room_door_width


def test_30x40_layouts_close_perimeter_and_use_lobby_doors():
    from floorplan_gen.geometry import GeometryBuilder
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.rules.engine import _shared_wall_span

    engine = ArchitecturalRulesEngine()
    prompts = [
        "3 bedrooms, living room, lobby, kitchen, store, 2 toilets, ots, stairs, porch",
        "2 bedrooms, living room, lobby, kitchen, store, 2 toilets, ots, stairs, porch",
        "2 bedrooms, living room, lobby, kitchen, pooja, 2 toilets, ots, stairs",
    ]
    for rooms_str in prompts:
        spec = build_spec_from_prompt("30x40", rooms_str, open_sides=["front"])
        topo, _ = TopologyBuilder(engine).build(spec)
        layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
        report = engine.validate_solved_layout(spec, layout)
        assert report.is_valid, (rooms_str, [e.message for e in report.errors])

        geom = GeometryBuilder(engine).build(layout).model
        living_doors = [d for d in geom.doors if set(d.connected_rooms) == {"lobby", "living_room"}]
        assert len(living_doors) == 1, rooms_str
        assert not living_doors[0].is_arch, rooms_str
        assert living_doors[0].width >= engine.catalog.openings.room_door_width, rooms_str

        # True outer boundary walls on closed sides must have zero interior air gaps
        ext_t = layout.external_wall_thickness
        plot_w, plot_l = layout.plot_width, layout.plot_length
        for side, orient, fixed_lo, fixed_hi in (
            (PlotSide.LEFT, "vertical", 0, ext_t),
            (PlotSide.RIGHT, "vertical", plot_w - ext_t, plot_w),
            (PlotSide.REAR, "horizontal", 0, ext_t),
        ):
            seg_walls = sorted(
                (
                    w
                    for w in geom.walls
                    if w.exterior_side == side
                    and w.orientation == orient
                    and (
                        w.x1 == fixed_lo and w.x2 == fixed_hi
                        if orient == "vertical"
                        else w.y1 == fixed_lo and w.y2 == fixed_hi
                    )
                ),
                key=lambda w: w.y1 if orient == "vertical" else w.x1,
            )
            spans = [(w.y1, w.y2) if orient == "vertical" else (w.x1, w.x2) for w in seg_walls]
            for idx in range(len(spans) - 1):
                assert spans[idx][1] >= spans[idx + 1][0], (rooms_str, side, spans)

    # 41x62 check: OTS kept off front facade when interior slot exists, and lobby<->dining gets solid D1 door
    wide_spec = build_spec_from_prompt(
        "41x62",
        "3 bedrooms, dining room, lobby, kitchen, pooja, 3 toilets, ots, stairs, porch",
        open_sides=["front"],
    )
    wide_topo, _ = TopologyBuilder(engine).build(wide_spec)
    wide_layout = LayoutSolver(engine, timeout_seconds=12.0).solve(wide_spec, wide_topo)
    wide_geom = GeometryBuilder(engine).build(wide_layout).model
    dining_doors = [d for d in wide_geom.doors if set(d.connected_rooms) == {"lobby", "dining_room"}]
    assert len(dining_doors) == 1
    assert not dining_doors[0].is_arch
    ots = next(r for r in wide_layout.rooms if r.type == RoomType.OTS)
    porch = next(r for r in wide_layout.rooms if r.type == RoomType.PORCH)
    assert ots.y2 < wide_layout.plot_length - wide_layout.external_wall_thickness
    assert _shared_wall_span(ots, porch, wide_layout.internal_wall_thickness) == 0


def test_50x40_and_35x55_eliminate_holes_and_keep_direct_lobby_access():
    from floorplan_gen.geometry import GeometryBuilder
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.rules.engine import _shared_wall_span
    from floorplan_gen.shaping import _enclosed_hole_rects

    engine = ArchitecturalRulesEngine()
    cases = [
        ("50x40", "4 bedrooms, dining room, kitchen, lobby, 3 toilets, stairs", False),
        ("35x55", "2 bedrooms, living room, dining room, kitchen, lobby, store, pooja, 2 toilets, ots, stairs, porch", True),
    ]
    for plot_s, rooms_s, expects_ots in cases:
        spec = build_spec_from_prompt(plot_s, rooms_s, open_sides=["front"])
        topo, _ = TopologyBuilder(engine).build(spec)
        layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
        report = engine.validate_solved_layout(spec, layout)
        assert report.is_valid, (plot_s, [e.message for e in report.errors])

        # Never invent unrequested O.T.S., never place O.T.S. on Porch, and never leave enclosed dead holes inside layout
        assert any(r.type == RoomType.OTS for r in layout.rooms) is expects_ots
        if expects_ots and any(r.type == RoomType.PORCH for r in layout.rooms):
            ots = next(r for r in layout.rooms if r.type == RoomType.OTS)
            porch = next(r for r in layout.rooms if r.type == RoomType.PORCH)
            assert _shared_wall_span(ots, porch, layout.internal_wall_thickness) == 0, plot_s
        assert _enclosed_hole_rects(layout) == [], (plot_s, _enclosed_hole_rects(layout))

        geom = GeometryBuilder(engine).build(layout).model
        # Direct Lobby -> Kitchen (D2/door), Lobby -> Dining (D1), Lobby -> every Bedroom, solid Kitchen<->Dining wall
        kitchen_doors = [d for d in geom.doors if set(d.connected_rooms) == {"lobby", "kitchen"}]
        assert len(kitchen_doors) == 1 and not kitchen_doors[0].is_arch, plot_s
        dining_doors = [d for d in geom.doors if set(d.connected_rooms) == {"lobby", "dining_room"}]
        assert len(dining_doors) == 1 and not dining_doors[0].is_arch, plot_s
        assert not any(set(d.connected_rooms) == {"kitchen", "dining_room"} for d in geom.doors), plot_s
        for r in layout.rooms:
            if r.type == RoomType.BEDROOM:
                bed_doors = [d for d in geom.doors if set(d.connected_rooms) == {"lobby", r.id}]
                assert len(bed_doors) == 1 and not bed_doors[0].is_arch, (plot_s, r.id)


def test_large_plots_balanced_bedrooms_scaled_utilities_and_valid_doors():
    """Verify >=2400 sqft plots avoid single-room hogging, keep <=1.8x bedroom balance, >=4' utilities, and 0 holes."""
    from floorplan_gen.geometry import GeometryBuilder
    from floorplan_gen.input_parser import build_spec_from_prompt
    from floorplan_gen.shaping import _enclosed_hole_rects
    from floorplan_gen.units import units_to_sqft

    engine = ArchitecturalRulesEngine()
    rooms_s = "4 bedrooms, 4 toilets, 1 kitchen, 1 living room, 1 dining room, 1 store, 1 pooja, 1 ots, 1 lobby, 1 stairs, 1 porch"
    for plot_s in ("44x85", "50x100"):
        spec = build_spec_from_prompt(plot_s, rooms_s, open_sides=["front"])
        topo, _ = TopologyBuilder(engine).build(spec)
        layout = LayoutSolver(engine, timeout_seconds=12.0).solve(spec, topo)
        report = engine.validate_solved_layout(spec, layout)
        assert report.is_valid, (plot_s, [e.message for e in report.errors])
        assert _enclosed_hole_rects(layout) == [], (plot_s, _enclosed_hole_rects(layout))

        plot_sqft = units_to_sqft(spec.width, spec.length)
        room_areas = {r.id: sum(units_to_sqft(rc.width, rc.length) for rc in r.all_rects) for r in layout.rooms}
        assert sum(room_areas.values()) / plot_sqft >= 0.85, plot_s

        bed_areas = [room_areas[r.id] for r in layout.rooms if r.type == RoomType.BEDROOM]
        assert max(bed_areas) / min(bed_areas) <= 1.85, (plot_s, bed_areas)
        for r in layout.rooms:
            if r.type in {RoomType.TOILET, RoomType.STORE, RoomType.PUJA, RoomType.OTS}:
                assert min(r.width, r.length) >= 96, (plot_s, r.id, r.width, r.length)

        geom = GeometryBuilder(engine).build(layout).model
        rtype_by_id = {r.id: r.type for r in layout.rooms}
        for d in geom.doors:
            t_a, t_b = rtype_by_id[d.connected_rooms[0]], rtype_by_id[d.connected_rooms[1]]
            assert RoomType.OTS not in {t_a, t_b}, (plot_s, d)
            assert not (t_a == RoomType.TOILET and t_b == RoomType.TOILET), (plot_s, d)
            assert not ({t_a, t_b} & {RoomType.PUJA} and {t_a, t_b} & {RoomType.BEDROOM, RoomType.TOILET}), (plot_s, d)


