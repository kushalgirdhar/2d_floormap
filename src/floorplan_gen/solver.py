"""OR-Tools CP-SAT Layout Solver consuming Rules Engine and Topology outputs.

Produces strictly integer half-inch SolvedLayout data with clear_internal room
coordinates, open_sides ventilation compliance, flush rectangular perimeter
alignment, and zero rendering/SVG knowledge.
"""

from __future__ import annotations

from dataclasses import dataclass

from ortools.sat.python import cp_model

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.rules.zoning import evaluate_zone_bounds
from floorplan_gen.schema import (
    PlotSide,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomCategory,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    StaircaseSpec,
    ZoneName,
)
from floorplan_gen.shaping import shape_layout_voids
from floorplan_gen.topology import TopologyPlan
from floorplan_gen.units import UNITS_PER_FOOT, format_dimension_pair, format_imperial, units_to_sqft


class SolverError(RuntimeError):
    """Raised when OR-Tools cannot find a feasible architectural layout."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SOLVER_INFEASIBLE",
        suggestions: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.suggestions = suggestions


@dataclass
class _RoomVars:
    x: cp_model.IntVar
    y: cp_model.IntVar
    w: cp_model.IntVar
    l: cp_model.IntVar
    rot: cp_model.IntVar | None


class LayoutSolver:
    """Constraint-based 2D residential layout solver using OR-Tools CP-SAT."""

    def __init__(
        self,
        rules_engine: ArchitecturalRulesEngine,
        timeout_seconds: float | None = None,
    ) -> None:
        self.rules_engine = rules_engine
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else rules_engine.catalog.solver_config.timeout_seconds
        )

    def solve(self, spec: PlotSpec, topology: TopologyPlan) -> SolvedLayout:
        """Solve non-overlapping room coordinates and dimensions in half-inch units."""
        model = cp_model.CpModel()
        plot_w = spec.width
        plot_l = spec.length
        ext_t = spec.external_wall_thickness
        int_t = spec.internal_wall_thickness

        catalog = self.rules_engine.catalog
        scfg = catalog.solver_config
        weights = scfg.weights
        front_open_types = set(scfg.front_open_room_types)
        expandable_types = set(scfg.expandable_room_types)
        secondary_expandable_types = set(scfg.secondary_expandable_room_types)
        prop_sizes = scfg.default_proportional_sizes
        sqft_divisor = UNITS_PER_FOOT * UNITS_PER_FOOT

        rvars: dict[str, _RoomVars] = {}
        objective_terms: list[cp_model.LinearExpr] = []

        # Proportional auto-target scaling when user omits room dimensions
        nominal_total_area = sum(
            (req.target_width * req.target_length)
            if (req.target_width and req.target_length)
            else (
                prop_sizes.get(req.type, (192, 192))[0]
                * prop_sizes.get(req.type, (192, 192))[1]
            )
            for req in spec.rooms
        )
        usable_area = max(1, (plot_w - 2 * ext_t) * (plot_l - ext_t) * scfg.usable_area_factor)
        raw_scale = (usable_area / max(1, nominal_total_area)) ** 0.5
        area_scale = min(scfg.area_scale_max, max(scfg.area_scale_min, raw_scale))

        inner_w = max(1, plot_w - 2 * ext_t)
        inner_l = max(1, plot_l - ext_t)
        inner_area = inner_w * inner_l

        # Precompute universal dimension & plot-width ratio caps, falling back softly on sparse plots
        room_caps: dict[str, tuple[int | None, int | None]] = {}
        total_dim_cap_area = 0
        total_ratio_cap_area = 0
        for req in spec.rooms:
            min_w, min_l, cfg = self.rules_engine.effective_room_bounds(req)
            if req.target_width is not None and req.target_length is not None and not req.allow_dimension_flex:
                room_caps[req.id] = (req.target_width, req.target_length)
                total_dim_cap_area += req.target_width * req.target_length
                total_ratio_cap_area += req.target_width * req.target_length
                continue
            dim_cap = (
                max(cfg.max_dimension, min_w, min_l)
                if cfg.max_dimension is not None and req.target_width is None and req.target_length is None
                else None
            )
            ratio_w = (
                self.rules_engine.effective_width_plot_cap(
                    cfg, plot_w, ext_t, min_w, min_l, len(spec.rooms)
                )
                if req.target_width is None and req.target_length is None
                else None
            )
            room_caps[req.id] = (dim_cap, ratio_w)
            max_w_dim = min(inner_w, dim_cap) if dim_cap is not None else min(inner_w, max(min_w * 2, int(inner_w * 0.45)))
            max_l_dim = min(inner_l, dim_cap) if dim_cap is not None else min(inner_l, max(min_l * 2, int(inner_l * 0.55)))
            max_w_rat = min(inner_w, ratio_w) if ratio_w is not None else inner_w
            if req.type == RoomType.STAIRCASE and req.target_width is None:
                max_w_dim = min(max_w_dim, scfg.staircase_max_width)
                max_l_dim = min(max_l_dim, scfg.staircase_max_length)
                max_w_rat = min(max_w_rat, scfg.staircase_max_width)
            total_dim_cap_area += max_w_dim * max_l_dim
            total_ratio_cap_area += max_w_rat * inner_l

        is_large_plot = inner_area >= 2400 * 576
        hard_dim_cap = False if is_large_plot else (total_dim_cap_area >= int(inner_area * 1.15))
        hard_ratio_cap = False if plot_w <= 528 else (total_ratio_cap_area >= int(inner_area * 1.10))
        plot_scale = max(1.0, min(2.0, (inner_area / (1200 * 576)) ** 0.5)) if is_large_plot else 1.0
        sparse_scale = (
            max(plot_scale, (inner_area / max(1, total_dim_cap_area)) ** 0.5)
            if not hard_dim_cap
            else plot_scale
        )
        sqft_vars: dict[str, cp_model.IntVar] = {}
        max_plot_sqft = (inner_w * inner_l) // sqft_divisor + 1

        # 1. Room decision variables & boundary constraints
        for req in spec.rooms:
            min_w, min_l, cfg = self.rules_engine.effective_room_bounds(req)
            is_front_open = req.type in front_open_types
            x_min = ext_t
            x_max = plot_w - ext_t
            y_min = ext_t
            y_max = plot_l if is_front_open else (plot_l - ext_t)

            x = model.NewIntVar(x_min, x_max, f"x_{req.id}")
            y = model.NewIntVar(y_min, y_max, f"y_{req.id}")

            rot_var: cp_model.IntVar | None = None
            has_fixed_target = (
                req.target_width is not None
                and req.target_length is not None
                and not req.allow_dimension_flex
            )
            if has_fixed_target:
                tw, tl = req.target_width, req.target_length
                assert tw is not None and tl is not None
                if tw == tl or not req.allow_rotation:
                    w = model.NewIntVar(tw, tw, f"w_{req.id}")
                    l = model.NewIntVar(tl, tl, f"l_{req.id}")
                else:
                    rot_var = model.NewBoolVar(f"rot_{req.id}")
                    w = model.NewIntVar(min(tw, tl), max(tw, tl), f"w_{req.id}")
                    l = model.NewIntVar(min(tw, tl), max(tw, tl), f"l_{req.id}")
                    model.Add(w == tw).OnlyEnforceIf(rot_var.Not())
                    model.Add(l == tl).OnlyEnforceIf(rot_var.Not())
                    model.Add(w == tl).OnlyEnforceIf(rot_var)
                    model.Add(l == tw).OnlyEnforceIf(rot_var)
                    objective_terms.append(rot_var * weights.rotation_penalty)
            else:
                low_dim = min(min_w, min_l)
                dim_cap, ratio_w = room_caps[req.id]
                max_w_bound = (
                    min(plot_w - 2 * ext_t, int(scfg.staircase_max_width * plot_scale))
                    if req.type == RoomType.STAIRCASE and req.target_width is None
                    else (plot_w - 2 * ext_t)
                )
                max_l_bound = (
                    min(plot_l - ext_t, int(scfg.staircase_max_length * plot_scale))
                    if req.type == RoomType.STAIRCASE and req.target_length is None
                    else (plot_l - ext_t)
                )
                is_strict_secondary = req.type in secondary_expandable_types or cfg.is_open_to_sky
                if hard_dim_cap and dim_cap is not None:
                    max_w_bound = min(max_w_bound, dim_cap)
                    max_l_bound = min(max_l_bound, dim_cap)
                elif dim_cap is not None and (is_strict_secondary or is_large_plot):
                    cap_mult = min(2.0, sparse_scale) if is_strict_secondary else min(1.65, sparse_scale)
                    scaled_cap = int(dim_cap * cap_mult)
                    max_w_bound = min(max_w_bound, scaled_cap)
                    max_l_bound = min(max_l_bound, scaled_cap)
                if hard_ratio_cap and ratio_w is not None:
                    max_w_bound = min(max_w_bound, ratio_w)
                w = model.NewIntVar(low_dim, max_w_bound, f"w_{req.id}")
                l = model.NewIntVar(low_dim, max_l_bound, f"l_{req.id}")

                ori = model.NewBoolVar(f"ori_{req.id}")
                model.Add(w >= min_w).OnlyEnforceIf(ori.Not())
                model.Add(l >= min_l).OnlyEnforceIf(ori.Not())
                model.Add(w >= min_l).OnlyEnforceIf(ori)
                model.Add(l >= min_w).OnlyEnforceIf(ori)
                if is_large_plot and req.type in {RoomType.TOILET, RoomType.STORE, RoomType.PUJA, RoomType.OTS} and req.target_width is None:
                    model.Add(w >= 96)
                    model.Add(l >= 96)

                ar_num = max(2, int(round(cfg.preferred_aspect_ratio_max * 2)))
                model.Add(2 * w <= ar_num * l)
                model.Add(2 * l <= ar_num * w)

                # Soft guard against cramped rooms & proportional scaling of ALL rooms on large plots
                if (
                    req.target_width is None
                    and req.target_length is None
                    and weights.comfort_dimension_penalty > 0
                ):
                    snap_u = max(1, scfg.snap_units)
                    soft_w = min_w
                    soft_l = min_l
                    if req.type in scfg.min_comfort_dimension_room_types and plot_w >= 480:
                        comfort_u = (
                            scfg.large_plot_comfort_dimension_units
                            if (plot_w * plot_l >= scfg.large_plot_comfort_min_area)
                            else scfg.min_comfort_dimension_units
                        )
                        soft_w = max(soft_w, comfort_u)
                        soft_l = max(soft_l, comfort_u)
                    if req.type == RoomType.TOILET and plot_w >= 576:
                        soft_w = max(soft_w, 96)
                    if req.type == RoomType.PORCH and plot_w >= 576:
                        soft_w = max(soft_w, 192)
                    if plot_scale > 1.05:
                        soft_w = max(soft_w, ((int(min_w * plot_scale) // snap_u) * snap_u))
                        soft_l = max(soft_l, ((int(min_l * plot_scale) // snap_u) * snap_u))
                    soft_w = min(soft_w, max_w_bound)
                    soft_l = min(soft_l, max_l_bound)
                    if soft_w > min_w or soft_l > min_l:
                        comf_wt = max(weights.comfort_dimension_penalty, 2500) if is_large_plot else weights.comfort_dimension_penalty
                        sw_comf = model.NewBoolVar(f"cw_{req.id}")
                        sl_comf = model.NewBoolVar(f"cl_{req.id}")
                        model.Add(w >= soft_w).OnlyEnforceIf(sw_comf)
                        model.Add(l >= soft_l).OnlyEnforceIf(sl_comf)
                        objective_terms.append(sw_comf.Not() * comf_wt)
                        objective_terms.append(sl_comf.Not() * comf_wt)

                # Soft width-ratio guard when sparse huge-plot prompts relax hard ratio caps
                if weights.over_cap_penalty > 0 and not hard_ratio_cap and ratio_w is not None and ratio_w < max_w_bound:
                    ov_w = model.NewIntVar(0, max_w_bound, f"ovw_{req.id}")
                    model.Add(ov_w >= w - ratio_w)
                    objective_terms.append(ov_w * weights.over_cap_penalty)

                if req.target_width is not None or req.target_length is not None:
                    if req.target_width is not None:
                        dw = model.NewIntVar(0, plot_w, f"dw_{req.id}")
                        model.AddAbsEquality(dw, w - req.target_width)
                        objective_terms.append(dw * weights.flex_target_deviation)
                    if req.target_length is not None:
                        dl = model.NewIntVar(0, plot_l, f"dl_{req.id}")
                        model.AddAbsEquality(dl, l - req.target_length)
                        objective_terms.append(dl * weights.flex_target_deviation)
                else:
                    base_w, base_l = prop_sizes.get(req.type, (min_w, min_l))
                    snap = max(1, scfg.snap_units)
                    auto_w = min(max_w_bound, max(min_w, int(round((base_w * area_scale) / snap) * snap)))
                    auto_l = min(max_l_bound, max(min_l, int(round((base_l * area_scale) / snap) * snap)))
                    dw = model.NewIntVar(0, plot_w, f"adw_{req.id}")
                    dl = model.NewIntVar(0, plot_l, f"adl_{req.id}")
                    model.AddAbsEquality(dw, w - auto_w)
                    model.AddAbsEquality(dl, l - auto_l)
                    objective_terms.append(dw * weights.auto_target_deviation)
                    objective_terms.append(dl * weights.auto_target_deviation)
                    fill_weight = (
                        weights.space_fill_reward
                        if req.type in expandable_types
                        else (
                            weights.secondary_space_fill_reward
                            if req.type in secondary_expandable_types
                            else (
                                weights.ots_space_fill_reward
                                if cfg.is_open_to_sky
                                else 0
                            )
                        )
                    )
                    area_raw = model.NewIntVar(0, max_w_bound * max_l_bound, f"ar_{req.id}")
                    max_sqft = (max_w_bound * max_l_bound) // sqft_divisor + 1
                    sqft_var = model.NewIntVar(0, max_sqft, f"sf_{req.id}")
                    model.AddMultiplicationEquality(area_raw, [w, l])
                    model.AddDivisionEquality(sqft_var, area_raw, sqft_divisor)
                    sqft_vars[req.id] = sqft_var
                    if is_large_plot and req.type != RoomType.LOBBY:
                        room_area_cap = max(1, min(max_sqft, max(int(max_plot_sqft * 0.22), (auto_w * auto_l) // sqft_divisor * 2)))
                        model.Add(sqft_var <= room_area_cap)
                    if fill_weight > 0:
                        target_sf = max(1, (auto_w * auto_l) // sqft_divisor)
                        cap_sqft = max(1, min(max_sqft, int(round(target_sf * scfg.fill_reward_target_multiplier))))
                        capped_sf = model.NewIntVar(0, cap_sqft, f"csf_{req.id}")
                        model.Add(capped_sf <= sqft_var)
                        objective_terms.append(-capped_sf * fill_weight)
                        objective_terms.append(-sqft_var * max(1, fill_weight // 3))

            model.Add(x + w <= x_max)
            model.Add(y + l <= y_max)

            # Zoning constraints from ArchitecturalRulesEngine
            mandatory_zones, preferred_zones = self.rules_engine.effective_zones(req)
            for z in mandatory_zones:
                z_min, z_max = evaluate_zone_bounds(z, plot_l, self.rules_engine.zone_config)
                model.Add(2 * y + l >= 2 * z_min)
                model.Add(2 * y + l <= 2 * z_max)

            if preferred_zones:
                z_bounds = [
                    evaluate_zone_bounds(z, plot_l, self.rules_engine.zone_config)
                    for z in preferred_zones
                ]
                pref_min = min(b[0] for b in z_bounds)
                pref_max = max(b[1] for b in z_bounds)
                in_pref = model.NewBoolVar(f"in_pref_{req.id}")
                model.Add(2 * y + l >= 2 * pref_min).OnlyEnforceIf(in_pref)
                model.Add(2 * y + l <= 2 * pref_max).OnlyEnforceIf(in_pref)
                objective_terms.append(in_pref.Not() * weights.zone_miss_penalty)

            rvars[req.id] = _RoomVars(x=x, y=y, w=w, l=l, rot=rot_var)

        # 1b. Balance sibling auto-sized habitable rooms (e.g. multiple bedrooms)
        if weights.sibling_area_balance_weight > 0:
            by_type_ids: dict[RoomType, list[str]] = {}
            for req in spec.rooms:
                if req.id in sqft_vars and req.type in {RoomType.BEDROOM, RoomType.LIVING_ROOM, RoomType.DINING_ROOM}:
                    by_type_ids.setdefault(req.type, []).append(req.id)
            for rtype, ids in by_type_ids.items():
                for idx in range(len(ids) - 1):
                    id_a, id_b = ids[idx], ids[idx + 1]
                    diff_sf = model.NewIntVar(0, max_plot_sqft, f"sib_sf_{id_a}_{id_b}")
                    model.AddAbsEquality(diff_sf, sqft_vars[id_a] - sqft_vars[id_b])
                    objective_terms.append(diff_sf * weights.sibling_area_balance_weight)
                if is_large_plot and rtype == RoomType.BEDROOM and len(ids) >= 2:
                    for i in range(len(ids)):
                        for j in range(i + 1, len(ids)):
                            model.Add(5 * sqft_vars[ids[i]] <= 9 * sqft_vars[ids[j]])
                            model.Add(5 * sqft_vars[ids[j]] <= 9 * sqft_vars[ids[i]])

        # 2. Pairwise Non-Overlap with exact clear_internal wall-gap accounting
        open_arch_pairs = {
            tuple(sorted((r.source, r.target)))
            for r in topology.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
        }
        rel_by_pair: dict[tuple[str, str], list[RelationshipRule]] = {}
        for rel in topology.relationships:
            rel_by_pair.setdefault(tuple(sorted((rel.source, rel.target))), []).append(rel)

        tmpl = catalog.relationship_templates
        spine_types = set(tmpl.entrance_types) | set(tmpl.reception_types) | set(tmpl.hub_types)
        non_adj_same_types = set(tmpl.non_adjacent_same_types)
        non_adj_pairs = {(a, b) for a, b in tmpl.non_adjacent_pairs} | {(b, a) for a, b in tmpl.non_adjacent_pairs}
        req_by_id = {r.id: r for r in spec.rooms}
        room_ids = [r.id for r in spec.rooms]
        for i in range(len(room_ids)):
            req_a = spec.rooms[i]
            for j in range(i + 1, len(room_ids)):
                req_b = spec.rooms[j]
                id_a, id_b = room_ids[i], room_ids[j]
                pair_key = tuple(sorted((id_a, id_b)))
                gap = 0 if pair_key in open_arch_pairs else int_t
                a, b = rvars[id_a], rvars[id_b]

                b_left = model.NewBoolVar(f"left_{id_a}_{id_b}")
                b_right = model.NewBoolVar(f"right_{id_a}_{id_b}")
                b_above = model.NewBoolVar(f"above_{id_a}_{id_b}")
                b_below = model.NewBoolVar(f"below_{id_a}_{id_b}")

                model.Add(a.x + a.w + gap <= b.x).OnlyEnforceIf(b_left)
                model.Add(b.x + b.w + gap <= a.x).OnlyEnforceIf(b_right)
                model.Add(a.y + a.l + gap <= b.y).OnlyEnforceIf(b_above)
                model.Add(b.y + b.l + gap <= a.y).OnlyEnforceIf(b_below)
                model.AddBoolOr([b_left, b_right, b_above, b_below])

                rels = rel_by_pair.get(pair_key, [])
                if rels:
                    is_entrance_link = (
                        plot_w >= 480
                        and (req_a.type in tmpl.entrance_types or req_b.type in tmpl.entrance_types)
                        and req_a.type in spine_types
                        and req_b.type in spine_types
                    )
                    is_habitable_door = (
                        plot_w >= 480
                        and catalog.get(req_a.type).door_width >= catalog.openings.room_door_width
                        and catalog.get(req_b.type).door_width >= catalog.openings.room_door_width
                    )
                    min_door_span = (
                        scfg.min_entrance_overlap_units
                        if is_entrance_link
                        else (scfg.min_habitable_door_overlap_units if is_habitable_door else 0)
                    )
                    min_span = max(
                        (
                            r.min_opening_width
                            if r.min_opening_width is not None
                            else (
                                max(catalog.service_door_width, min_door_span)
                                if r.relationship
                                in {
                                    RelationshipType.DOOR_CONNECTION,
                                    RelationshipType.OPEN_ARCH_CONNECTION,
                                }
                                else scfg.min_adjacency_overlap_units
                            )
                        )
                        for r in rels
                    )
                    any_mandatory = any(r.mandatory for r in rels)
                    touch_ind = model.NewBoolVar(f"rel_touch_{id_a}_{id_b}")
                    self._add_touch_disjunction(
                        model=model,
                        a=a,
                        b=b,
                        prefix=f"rel_{id_a}_{id_b}",
                        gap=gap,
                        min_span=min_span,
                        plot_w=plot_w,
                        plot_l=plot_l,
                        indicator=touch_ind,
                        sep_literals=(b_left, b_right, b_above, b_below),
                    )
                    if any_mandatory:
                        model.Add(touch_ind == 1)
                    else:
                        objective_terms.append(touch_ind.Not() * weights.preferred_rel_penalty)

                # Strongly prevent same-type pairs in non_adjacent_same_types from sharing any wall
                if (
                    req_a.type == req_b.type
                    and req_a.type in non_adj_same_types
                    and weights.same_type_touch_penalty > 0
                ):
                    same_touch = model.NewBoolVar(f"same_touch_{id_a}_{id_b}")
                    self._forbid_shared_wall_unless_indicator(
                        model=model,
                        a=a,
                        b=b,
                        sep_gap=int_t + scfg.min_non_adjacent_gap_units,
                        prefix=f"no_seq_{id_a}_{id_b}",
                        allow_touch_ind=same_touch,
                    )
                    objective_terms.append(same_touch * weights.same_type_touch_penalty)
                elif (req_a.type, req_b.type) in non_adj_pairs and (
                    weights.non_adjacent_pair_penalty > 0
                    or {req_a.type, req_b.type} == {RoomType.OTS, RoomType.PORCH}
                ):
                    pair_touch = model.NewBoolVar(f"pair_touch_{id_a}_{id_b}")
                    self._forbid_shared_wall_unless_indicator(
                        model=model,
                        a=a,
                        b=b,
                        sep_gap=int_t + 1,
                        prefix=f"no_pair_{id_a}_{id_b}",
                        allow_touch_ind=pair_touch,
                    )
                    if {req_a.type, req_b.type} == {RoomType.OTS, RoomType.PORCH} and not rels:
                        min_ots = min(catalog.get(RoomType.OTS).minimum_width, catalog.get(RoomType.OTS).minimum_length)
                        min_porch = min(catalog.get(RoomType.PORCH).minimum_width, catalog.get(RoomType.PORCH).minimum_length)
                        if max(plot_w, plot_l) >= (2 * ext_t + min_ots + min_porch + int_t + 1):
                            model.Add(pair_touch == 0)
                    if weights.non_adjacent_pair_penalty > 0:
                        objective_terms.append(pair_touch * weights.non_adjacent_pair_penalty)

        # 3. Ventilation / Natural Light strictly on open_sides OR O.T.S./open provider
        open_set = set(spec.open_sides)
        req_by_id = {r.id: r for r in spec.rooms}

        def _open_side_touches(r_id: str, r_type: RoomType, prefix: str) -> list[cp_model.IntVar]:
            rv_r = rvars[r_id]
            lits: list[cp_model.IntVar] = []
            if PlotSide.LEFT in open_set:
                lit = model.NewBoolVar(f"{prefix}_l_{r_id}")
                model.Add(rv_r.x == ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.RIGHT in open_set:
                lit = model.NewBoolVar(f"{prefix}_r_{r_id}")
                model.Add(rv_r.x + rv_r.w == plot_w - ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.REAR in open_set:
                lit = model.NewBoolVar(f"{prefix}_t_{r_id}")
                model.Add(rv_r.y == ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.FRONT in open_set:
                lit = model.NewBoolVar(f"{prefix}_b_{r_id}")
                if r_type in front_open_types:
                    model.Add(rv_r.y + rv_r.l >= plot_l - ext_t).OnlyEnforceIf(lit)
                else:
                    model.Add(rv_r.y + rv_r.l == plot_l - ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            return lits

        present_types = {r.type for r in spec.rooms}
        active_front_anchor: RoomType | None = next(
            (rt for rt in scfg.front_anchored_room_types if rt in present_types),
            None,
        )
        # Highest-priority entry room (porch -> lobby -> living_room) stays on front road, never trapped in rear
        if active_front_anchor is not None:
            is_open_front_anchor = active_front_anchor in front_open_types
            for req in spec.rooms:
                if req.type != active_front_anchor:
                    continue
                rv_p = rvars[req.id]
                if PlotSide.FRONT in open_set:
                    if is_open_front_anchor:
                        model.Add(rv_p.y + rv_p.l >= plot_l - ext_t)
                    else:
                        model.Add(rv_p.y + rv_p.l == plot_l - ext_t)
                elif open_set:
                    model.AddBoolOr(_open_side_touches(req.id, req.type, "front_anchor_ext"))

        vent_providers = [
            r.id for r in spec.rooms if catalog.get(r.type).provides_ventilation
        ]
        # Roofed open spaces (porch/verandah/balcony) only ventilate neighbors if open to an open_side
        vp_open_lits: dict[str, list[cp_model.IntVar]] = {}
        for vp_id in vent_providers:
            vp_req = req_by_id[vp_id]
            if not catalog.get(vp_req.type).is_open_to_sky:
                vp_open_lits[vp_id] = _open_side_touches(vp_id, vp_req.type, "vp_ext")

        for req in spec.rooms:
            cfg = catalog.get(req.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation):
                continue
            rv = rvars[req.id]
            touch_opts = _open_side_touches(req.id, req.type, "ext")

            for vp_id in vent_providers:
                if vp_id == req.id:
                    continue
                if vp_id in vp_open_lits and not vp_open_lits[vp_id]:
                    continue
                vp = rvars[vp_id]
                vp_touch = model.NewBoolVar(f"vent_{req.id}_{vp_id}")
                self._add_touch_disjunction(
                    model=model,
                    a=rv,
                    b=vp,
                    prefix=f"v_{req.id}_{vp_id}",
                    gap=int_t,
                    min_span=scfg.min_ventilation_overlap_units,
                    plot_w=plot_w,
                    plot_l=plot_l,
                    indicator=vp_touch,
                )
                if vp_id in vp_open_lits:
                    model.AddBoolOr([vp_touch.Not(), *vp_open_lits[vp_id]])
                touch_opts.append(vp_touch)

            if catalog.openings.enforce_window_constraints:
                if not touch_opts:
                    raise SolverError(
                        f"Room {req.id!r} requires light/ventilation, but plot has no usable open side or O.T.S."
                    )
                model.AddBoolOr(touch_opts)
            elif touch_opts:
                vent_ok = model.NewBoolVar(f"vent_ok_{req.id}")
                model.AddBoolOr(touch_opts).OnlyEnforceIf(vent_ok)
                objective_terms.append(vent_ok.Not() * weights.ventilation_miss_penalty)

        # 3b. Config-driven shared wall partners (e.g., Toilet must share wall with a Bedroom if possible)
        if weights.wall_partner_miss_penalty > 0:
            for child_type, partner_type in catalog.relationship_templates.wall_partner_rules.items():
                partners = [r for r in spec.rooms if r.type == partner_type]
                if not partners:
                    continue
                for req in spec.rooms:
                    if req.type != child_type:
                        continue
                    has_mandatory_partner = any(
                        r.mandatory
                        and (
                            (r.source == req.id and req_by_id.get(r.target) and req_by_id[r.target].type == partner_type)
                            or (r.target == req.id and req_by_id.get(r.source) and req_by_id[r.source].type == partner_type)
                        )
                        for r in topology.relationships
                    )
                    if has_mandatory_partner:
                        continue
                    rv = rvars[req.id]
                    partner_touches: list[cp_model.IntVar] = []
                    for p in partners:
                        if p.id == req.id:
                            continue
                        pt = model.NewBoolVar(f"wp_{req.id}_{p.id}")
                        pair_gap = 0 if tuple(sorted((req.id, p.id))) in open_arch_pairs else int_t
                        self._add_touch_disjunction(
                            model=model,
                            a=rv,
                            b=rvars[p.id],
                            prefix=f"wp_{req.id}_{p.id}",
                            gap=pair_gap,
                            min_span=scfg.min_adjacency_overlap_units,
                            plot_w=plot_w,
                            plot_l=plot_l,
                            indicator=pt,
                        )
                        partner_touches.append(pt)
                    if partner_touches:
                        any_partner = model.NewBoolVar(f"wp_any_{req.id}")
                        model.AddBoolOr(partner_touches).OnlyEnforceIf(any_partner)
                        objective_terms.append(any_partner.Not() * weights.wall_partner_miss_penalty)

        # 4. Zone-aligned anchoring + Center Hub + Flush Rectangular Outer Shell alignment
        flush_w = weights.flush_edge_reward
        hub_types = set(catalog.relationship_templates.hub_types)
        primary_labels = {lbl.upper() for lbl in catalog.relationship_templates.primary_hub_labels}
        avoid_front_types = set(scfg.avoid_front_edge_room_types)
        has_alt_vent_source = (
            bool(vent_providers and any(catalog.get(r.type).is_open_to_sky for r in spec.rooms))
            or len(open_set - {PlotSide.FRONT}) > 0
        )
        enclosed_front_types = {
            r.type
            for r in spec.rooms
            if ZoneName.FRONT in self.rules_engine.effective_zones(r)[1]
            and catalog.get(r.type).category == RoomCategory.ENCLOSED
        }
        rear_covered_widths: list[cp_model.IntVar] = []
        front_covered_widths: list[cp_model.IntVar] = []
        left_covered_lengths: list[cp_model.IntVar] = []
        right_covered_lengths: list[cp_model.IntVar] = []
        for req in spec.rooms:
            rv = rvars[req.id]
            cfg = catalog.get(req.type)
            _, pref_zones = self.rules_engine.effective_zones(req)
            is_front_anchored = (
                active_front_anchor is not None
                and req.type == active_front_anchor
                and PlotSide.FRONT in open_set
            )
            eff_front = is_front_anchored or (ZoneName.FRONT in pref_zones)
            is_central_hub = (
                (req.type in hub_types or (req.label or "").upper() in primary_labels)
                and ZoneName.CENTRAL in pref_zones
                and not eff_front
                and ZoneName.REAR not in pref_zones
            )
            if eff_front:
                objective_terms.append((plot_l - rv.y - rv.l) * weights.zone_anchor_weight)
            elif ZoneName.REAR in pref_zones and ZoneName.CENTRAL not in pref_zones:
                objective_terms.append(rv.y * weights.zone_anchor_weight)
            else:
                dist_mid_y = model.NewIntVar(0, plot_l, f"midy_{req.id}")
                model.AddAbsEquality(dist_mid_y, 2 * rv.y + rv.l - plot_l)
                w_center = weights.center_hub_weight if is_central_hub else 1
                objective_terms.append(dist_mid_y * w_center)
                if is_central_hub and weights.center_hub_weight > 0:
                    dist_mid_x = model.NewIntVar(0, plot_w, f"midx_{req.id}")
                    model.AddAbsEquality(dist_mid_x, 2 * rv.x + rv.w - plot_w)
                    objective_terms.append(dist_mid_x * weights.center_hub_weight)

            # Softly discourage service rooms (always) or private bedrooms (when public front room exists on deep plots) from FRONT
            has_other_front_enclosed = any(rt != req.type for rt in enclosed_front_types)
            should_avoid_front = (
                req.type in avoid_front_types
                and not is_front_anchored
                and PlotSide.FRONT in open_set
                and weights.avoid_front_edge_penalty > 0
                and (
                    (not cfg.requires_natural_light and has_alt_vent_source)
                    or (
                        cfg.requires_natural_light
                        and plot_l >= scfg.bedroom_off_front_min_plot_length
                        and has_other_front_enclosed
                    )
                )
            )
            if should_avoid_front:
                at_front = model.NewBoolVar(f"av_front_{req.id}")
                model.Add(rv.y + rv.l <= plot_l - ext_t - 1).OnlyEnforceIf(at_front.Not())
                objective_terms.append(at_front * weights.avoid_front_edge_penalty)

            # Encourage full rear & front width coverage by roofed rooms so outer shell stays rectangular without blank notches
            if weights.rear_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_rear_edge = model.NewBoolVar(f"rcov_{req.id}")
                model.Add(rv.y == ext_t).OnlyEnforceIf(at_rear_edge)
                rc_w = model.NewIntVar(0, inner_w, f"rcw_{req.id}")
                model.Add(rc_w <= rv.w)
                model.Add(rc_w == 0).OnlyEnforceIf(at_rear_edge.Not())
                rear_covered_widths.append(rc_w)
            if weights.front_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_front_edge = model.NewBoolVar(f"fcov_{req.id}")
                model.Add(rv.y + rv.l >= plot_l - ext_t).OnlyEnforceIf(at_front_edge)
                fc_w = model.NewIntVar(0, inner_w, f"fcw_{req.id}")
                model.Add(fc_w <= rv.w)
                model.Add(fc_w == 0).OnlyEnforceIf(at_front_edge.Not())
                front_covered_widths.append(fc_w)
            if weights.left_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_left_edge = model.NewBoolVar(f"lcov_{req.id}")
                model.Add(rv.x == ext_t).OnlyEnforceIf(at_left_edge)
                lc_l = model.NewIntVar(0, inner_l, f"lcl_{req.id}")
                model.Add(lc_l <= rv.l)
                model.Add(lc_l == 0).OnlyEnforceIf(at_left_edge.Not())
                left_covered_lengths.append(lc_l)
            if weights.right_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_right_edge = model.NewBoolVar(f"rcov_x_{req.id}")
                model.Add(rv.x + rv.w == plot_w - ext_t).OnlyEnforceIf(at_right_edge)
                rc_l = model.NewIntVar(0, inner_l, f"rcl_{req.id}")
                model.Add(rc_l <= rv.l)
                model.Add(rc_l == 0).OnlyEnforceIf(at_right_edge.Not())
                right_covered_lengths.append(rc_l)

            # Encourage perimeter rooms (not central hall hubs) to snap flush to plot edges
            if flush_w > 0 and not is_central_hub:
                at_l = model.NewBoolVar(f"fl_l_{req.id}")
                at_r = model.NewBoolVar(f"fl_r_{req.id}")
                model.Add(rv.x == ext_t).OnlyEnforceIf(at_l)
                model.Add(rv.x + rv.w == plot_w - ext_t).OnlyEnforceIf(at_r)
                objective_terms.append(at_l.Not() * flush_w)
                objective_terms.append(at_r.Not() * flush_w)

                if ZoneName.REAR in pref_zones and not is_front_anchored:
                    at_t = model.NewBoolVar(f"fl_t_{req.id}")
                    model.Add(rv.y == ext_t).OnlyEnforceIf(at_t)
                    objective_terms.append(at_t.Not() * flush_w)
                if eff_front:
                    at_b = model.NewBoolVar(f"fl_b_{req.id}")
                    front_y = plot_l if req.type in front_open_types else (plot_l - ext_t)
                    model.Add(rv.y + rv.l == front_y).OnlyEnforceIf(at_b)
                    objective_terms.append(at_b.Not() * flush_w)

        if rear_covered_widths and weights.rear_edge_fill_weight > 0:
            objective_terms.append(-sum(rear_covered_widths) * weights.rear_edge_fill_weight)
        if front_covered_widths and weights.front_edge_fill_weight > 0:
            objective_terms.append(-sum(front_covered_widths) * weights.front_edge_fill_weight)
        if left_covered_lengths and weights.left_edge_fill_weight > 0:
            objective_terms.append(-sum(left_covered_lengths) * weights.left_edge_fill_weight)
        if right_covered_lengths and weights.right_edge_fill_weight > 0:
            objective_terms.append(-sum(right_covered_lengths) * weights.right_edge_fill_weight)

        if objective_terms:
            model.Minimize(sum(objective_terms))

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = self.timeout_seconds
        solver.parameters.num_search_workers = scfg.num_search_workers
        solver.parameters.random_seed = scfg.random_seed

        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise self._diagnose_infeasibility(spec, solver.StatusName(status))

        solved_rooms: list[SolvedRoom] = []
        staircases: list[StaircaseSpec] = []
        tread_units = catalog.style.stair_tread_units
        for req in spec.rooms:
            rv = rvars[req.id]
            rx = int(solver.Value(rv.x))
            ry = int(solver.Value(rv.y))
            rw = int(solver.Value(rv.w))
            rl = int(solver.Value(rv.l))
            cfg = catalog.get(req.type)
            label_name = req.label or cfg.label_prefix or req.type.value.upper()
            full_label = f"{label_name}\n{format_dimension_pair(rw, rl)}"
            _, pref_zones = self.rules_engine.effective_zones(req)
            solved_rooms.append(
                SolvedRoom(
                    id=req.id,
                    type=req.type,
                    category=cfg.category,
                    label=full_label,
                    x=rx,
                    y=ry,
                    width=rw,
                    length=rl,
                    zones=pref_zones,
                )
            )
            if req.type == RoomType.STAIRCASE:
                staircases.append(StaircaseSpec(room_id=req.id, tread_units=tread_units))

        layout = SolvedLayout(
            plot_width=plot_w,
            plot_length=plot_l,
            external_wall_thickness=ext_t,
            internal_wall_thickness=int_t,
            open_sides=list(spec.open_sides),
            floor=spec.floor,
            title=spec.title,
            rooms=solved_rooms,
            relationships=topology.relationships,
            staircases=staircases,
            metadata={"solver_status": solver.StatusName(status)},
        )
        return shape_layout_voids(spec, layout, self.rules_engine, allow_dim_relax=(not hard_dim_cap))

    @staticmethod
    def _add_touch_disjunction(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        prefix: str,
        gap: int,
        min_span: int,
        plot_w: int,
        plot_l: int,
        indicator: cp_model.IntVar,
        sep_literals: tuple[cp_model.IntVar, cp_model.IntVar, cp_model.IntVar, cp_model.IntVar] | None = None,
    ) -> None:
        tl = model.NewBoolVar(f"{prefix}_tl")
        tr = model.NewBoolVar(f"{prefix}_tr")
        ta = model.NewBoolVar(f"{prefix}_ta")
        tb = model.NewBoolVar(f"{prefix}_tb")

        if sep_literals is not None:
            b_left, b_right, b_above, b_below = sep_literals
            model.AddImplication(tl, b_left)
            model.AddImplication(tr, b_right)
            model.AddImplication(ta, b_above)
            model.AddImplication(tb, b_below)

        model.Add(a.x + a.w + gap == b.x).OnlyEnforceIf(tl)
        model.Add(b.x + b.w + gap == a.x).OnlyEnforceIf(tr)
        model.Add(a.y + a.l + gap == b.y).OnlyEnforceIf(ta)
        model.Add(b.y + b.l + gap == a.y).OnlyEnforceIf(tb)

        ov_y = model.NewIntVar(-plot_l, plot_l, f"{prefix}_ovy")
        model.Add(ov_y <= a.y + a.l - b.y)
        model.Add(ov_y <= b.y + b.l - a.y)
        model.Add(ov_y <= a.l)
        model.Add(ov_y <= b.l)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tl)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tr)

        ov_x = model.NewIntVar(-plot_w, plot_w, f"{prefix}_ovx")
        model.Add(ov_x <= a.x + a.w - b.x)
        model.Add(ov_x <= b.x + b.w - a.x)
        model.Add(ov_x <= a.w)
        model.Add(ov_x <= b.w)
        model.Add(ov_x >= min_span).OnlyEnforceIf(ta)
        model.Add(ov_x >= min_span).OnlyEnforceIf(tb)

        model.AddBoolOr([tl, tr, ta, tb]).OnlyEnforceIf(indicator)

    @staticmethod
    def _forbid_shared_wall_unless_indicator(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        sep_gap: int,
        prefix: str,
        allow_touch_ind: cp_model.IntVar,
    ) -> None:
        """Enforce >= sep_gap separation (or disjoint perpendicular spans) unless allow_touch_ind == 1."""
        no_touch = allow_touch_ind.Not()

        nv1 = model.NewBoolVar(f"{prefix}_nv1")
        nv2 = model.NewBoolVar(f"{prefix}_nv2")
        nv3 = model.NewBoolVar(f"{prefix}_nv3")
        nv4 = model.NewBoolVar(f"{prefix}_nv4")
        model.Add(a.x + a.w + sep_gap <= b.x).OnlyEnforceIf(nv1)
        model.Add(b.x + b.w + sep_gap <= a.x).OnlyEnforceIf(nv2)
        model.Add(a.y + a.l <= b.y).OnlyEnforceIf(nv3)
        model.Add(b.y + b.l <= a.y).OnlyEnforceIf(nv4)
        model.AddBoolOr([nv1, nv2, nv3, nv4]).OnlyEnforceIf(no_touch)

        nh1 = model.NewBoolVar(f"{prefix}_nh1")
        nh2 = model.NewBoolVar(f"{prefix}_nh2")
        nh3 = model.NewBoolVar(f"{prefix}_nh3")
        nh4 = model.NewBoolVar(f"{prefix}_nh4")
        model.Add(a.y + a.l + sep_gap <= b.y).OnlyEnforceIf(nh1)
        model.Add(b.y + b.l + sep_gap <= a.y).OnlyEnforceIf(nh2)
        model.Add(a.x + a.w <= b.x).OnlyEnforceIf(nh3)
        model.Add(b.x + b.w <= a.x).OnlyEnforceIf(nh4)
        model.AddBoolOr([nh1, nh2, nh3, nh4]).OnlyEnforceIf(no_touch)

    def _diagnose_infeasibility(self, spec: PlotSpec, status_name: str) -> SolverError:
        """Translate raw CP-SAT failure into an actionable architectural explanation."""
        catalog = self.rules_engine.catalog
        ext_t = catalog.external_wall_thickness
        internal_w = max(0, spec.width - 2 * ext_t)
        internal_l = max(0, spec.length - 2 * ext_t)
        open_set = set(spec.open_sides)
        open_names = ", ".join(s.value for s in spec.open_sides) or "none"

        open_perimeter = (
            (internal_w if PlotSide.FRONT in open_set else 0)
            + (internal_w if PlotSide.REAR in open_set else 0)
            + (internal_l if PlotSide.LEFT in open_set else 0)
            + (internal_l if PlotSide.RIGHT in open_set else 0)
        )

        vent_rooms = [
            r for r in spec.rooms
            if catalog.get(r.type).requires_natural_light or catalog.get(r.type).requires_ventilation
        ]
        has_sky_open = any(catalog.get(r.type).is_open_to_sky for r in spec.rooms)
        present_types = {r.type for r in spec.rooms}
        active_anchor_type = next(
            (rt for rt in catalog.solver_config.front_anchored_room_types if rt in present_types),
            None,
        )
        front_porches = [r for r in spec.rooms if active_anchor_type is not None and r.type == active_anchor_type]

        def _min_edge(req) -> int:
            cfg = catalog.get(req.type)
            if not req.allow_dimension_flex and req.target_width and req.target_length:
                return min(req.target_width, req.target_length) if req.allow_rotation else req.target_width
            return min(cfg.minimum_width, cfg.minimum_length)

        min_frontage = sum(_min_edge(r) for r in vent_rooms) + sum(_min_edge(r) for r in front_porches)

        if catalog.openings.enforce_window_constraints and not has_sky_open and vent_rooms and min_frontage > open_perimeter:
            names = ", ".join(r.id for r in vent_rooms)
            return SolverError(
                f"Cannot give outside windows to all {len(vent_rooms)} spaces ({names}) with only [{open_names}] open and no O.T.S.: "
                f"they need {format_imperial(min_frontage, compact=True)} of open frontage, but only "
                f"{format_imperial(open_perimeter, compact=True)} is open (for example: add 'ots' or check Rear/Left/Right).",
                code="INSUFFICIENT_OPEN_PERIMETER_WITHOUT_OTS",
                suggestions=("add_ots", "enable_rear"),
            )

        if catalog.openings.enforce_window_constraints and not has_sky_open and len(open_set) == 1 and len(vent_rooms) >= 3:
            names = ", ".join(r.id for r in vent_rooms)
            return SolverError(
                f"Cannot connect {len(vent_rooms)} daylight rooms ({names}) plus lobby doors along one "
                f"[{open_names}] wall ({format_imperial(open_perimeter, compact=True)}) without an O.T.S. shaft "
                "(for example: add 'ots' to your rooms or enable Rear/Left/Right).",
                code="SINGLE_OPEN_SIDE_VENTILATION_DEADLOCK",
                suggestions=("add_ots", "enable_rear"),
            )

        min_area = 0
        for r in spec.rooms:
            cfg = catalog.get(r.type)
            w = r.target_width if (not r.allow_dimension_flex and r.target_width) else cfg.minimum_width
            l = r.target_length if (not r.allow_dimension_flex and r.target_length) else cfg.minimum_length
            min_area += w * l
        plot_area = internal_w * internal_l
        if min_area > plot_area:
            return SolverError(
                f"Rooms need at least {round(units_to_sqft(min_area, 1), 1)} sq.ft, which exceeds the usable "
                f"{round(units_to_sqft(plot_area, 1), 1)} sq.ft interior (for example: remove one room or increase plot size).",
                code="PLOT_AREA_EXCEEDED",
            )

        return SolverError(
            f"Could not arrange all {len(spec.rooms)} rooms and required doorways inside "
            f"{format_imperial(spec.width, compact=True)} × {format_imperial(spec.length, compact=True)} without overlap "
            f"(for example: add a central 'lobby', reduce one room, or increase plot size). (status={status_name})",
            code="SOLVER_INFEASIBLE",
        )
