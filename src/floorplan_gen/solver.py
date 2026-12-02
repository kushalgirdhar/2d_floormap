"""OR-Tools CP-SAT Layout Solver consuming Rules Engine and Topology outputs.

Produces strictly integer half-inch SolvedLayout data with clear_internal room
coordinates and zero rendering/SVG knowledge.
"""

from __future__ import annotations

from dataclasses import dataclass

from ortools.sat.python import cp_model

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.rules.zoning import evaluate_zone_bounds
from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    StaircaseSpec,
    ZoneName,
)
from floorplan_gen.topology import TopologyPlan
from floorplan_gen.units import format_dimension_pair


# Natural baseline dimensions (half-inch units) used when user omits target room dimensions.
# Scaled proportionally to plot area while obeying catalog minimums.
_DEFAULT_PROPORTIONAL_SIZES: dict[RoomType, tuple[int, int]] = {
    RoomType.BEDROOM: (264, 312),      # 11' x 13'
    RoomType.KITCHEN: (192, 240),      # 8' x 10'
    RoomType.DRAWING_ROOM: (264, 288), # 11' x 12'
    RoomType.LIVING_ROOM: (288, 336),  # 12' x 14'
    RoomType.DINING_ROOM: (240, 264),  # 10' x 11'
    RoomType.LOBBY: (264, 312),        # 11' x 13'
    RoomType.CORRIDOR: (96, 216),      # 4' x 9'
    RoomType.STAIRCASE: (168, 240),    # 7' x 10'
    RoomType.PORCH: (264, 336),        # 11' x 14'
    RoomType.VERANDAH: (216, 120),     # 9' x 5'
    RoomType.BALCONY: (192, 96),       # 8' x 4'
    RoomType.TOILET: (108, 168),       # 4'-6" x 7'
    RoomType.BATHROOM: (120, 168),     # 5' x 7'
    RoomType.STORE: (144, 144),        # 6' x 6'
    RoomType.PUJA: (96, 120),          # 4' x 5'
    RoomType.WARDROBE: (108, 120),     # 4'-6" x 5'
    RoomType.OTS: (120, 108),          # 5' x 4'-6"
    RoomType.UTILITY: (108, 192),      # 4'-6" x 8'
}


class SolverError(RuntimeError):
    """Raised when OR-Tools cannot find a feasible architectural layout."""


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
        timeout_seconds: float = 10.0,
    ) -> None:
        self.rules_engine = rules_engine
        self.timeout_seconds = timeout_seconds

    def solve(self, spec: PlotSpec, topology: TopologyPlan) -> SolvedLayout:
        """Solve non-overlapping room coordinates and dimensions in half-inch units."""
        model = cp_model.CpModel()
        plot_w = spec.width
        plot_l = spec.length
        ext_t = spec.external_wall_thickness
        int_t = spec.internal_wall_thickness

        rvars: dict[str, _RoomVars] = {}
        objective_terms: list[cp_model.LinearExpr] = []
        catalog = self.rules_engine.catalog

        # Pre-compute proportional auto-target scale when user omits room dimensions
        nominal_total_area = sum(
            (req.target_width * req.target_length)
            if (req.target_width and req.target_length)
            else (
                _DEFAULT_PROPORTIONAL_SIZES.get(req.type, (192, 192))[0]
                * _DEFAULT_PROPORTIONAL_SIZES.get(req.type, (192, 192))[1]
            )
            for req in spec.rooms
        )
        usable_area = max(1, (plot_w - 2 * ext_t) * (plot_l - ext_t) * 0.85)
        area_scale = min(1.35, max(0.65, (usable_area / max(1, nominal_total_area)) ** 0.5))

        # 1. Room decision variables & boundary constraints
        for req in spec.rooms:
            min_w, min_l, cfg = self.rules_engine.effective_room_bounds(req)

            # Open spaces (porch, verandah, utility, balcony) may extend to outer plot edge
            is_front_open = req.type in {RoomType.PORCH, RoomType.VERANDAH, RoomType.BALCONY}
            x_min = ext_t
            x_max = plot_w - ext_t
            y_min = ext_t
            y_max = plot_l if is_front_open else (plot_l - ext_t)

            x = model.NewIntVar(x_min, x_max, f"x_{req.id}")
            y = model.NewIntVar(y_min, y_max, f"y_{req.id}")

            rot_var: cp_model.IntVar | None = None
            if (
                req.target_width is not None
                and req.target_length is not None
                and not req.allow_dimension_flex
            ):
                tw, tl = req.target_width, req.target_length
                if tw == tl:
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
                    # Slightly prefer unrotated orientation matching user input
                    objective_terms.append(rot_var * 20)
            else:
                low_dim = min(min_w, min_l)
                max_w_bound = min(plot_w - 2 * ext_t, 264) if req.type == RoomType.STAIRCASE and req.target_width is None else (plot_w - 2 * ext_t)
                max_l_bound = min(plot_l - ext_t, 288) if req.type == RoomType.STAIRCASE and req.target_length is None else (plot_l - ext_t)
                w = model.NewIntVar(low_dim, max_w_bound, f"w_{req.id}")
                l = model.NewIntVar(low_dim, max_l_bound, f"l_{req.id}")
                # Enforce min_w x min_l in either orientation
                ori = model.NewBoolVar(f"ori_{req.id}")
                model.Add(w >= min_w).OnlyEnforceIf(ori.Not())
                model.Add(l >= min_l).OnlyEnforceIf(ori.Not())
                model.Add(w >= min_l).OnlyEnforceIf(ori)
                model.Add(l >= min_w).OnlyEnforceIf(ori)

                # Enforce configurable aspect ratio ceiling to prevent narrow strip rooms
                ar_num = max(2, int(round(cfg.preferred_aspect_ratio_max * 2)))
                model.Add(2 * w <= ar_num * l)
                model.Add(2 * l <= ar_num * w)

                if req.target_width is not None or req.target_length is not None:
                    if req.target_width is not None:
                        dw = model.NewIntVar(0, plot_w, f"dw_{req.id}")
                        model.AddAbsEquality(dw, w - req.target_width)
                        objective_terms.append(dw * 4)
                    if req.target_length is not None:
                        dl = model.NewIntVar(0, plot_l, f"dl_{req.id}")
                        model.AddAbsEquality(dl, l - req.target_length)
                        objective_terms.append(dl * 4)
                else:
                    # Auto-size proportional target when user only gave room name
                    base_w, base_l = _DEFAULT_PROPORTIONAL_SIZES.get(req.type, (min_w, min_l))
                    auto_w = min(max_w_bound, max(min_w, int(round((base_w * area_scale) / 6.0) * 6)))
                    auto_l = min(max_l_bound, max(min_l, int(round((base_l * area_scale) / 6.0) * 6)))
                    dw = model.NewIntVar(0, plot_w, f"adw_{req.id}")
                    dl = model.NewIntVar(0, plot_l, f"adl_{req.id}")
                    model.AddAbsEquality(dw, w - auto_w)
                    model.AddAbsEquality(dl, l - auto_l)
                    objective_terms.append(dw * 5)
                    objective_terms.append(dl * 5)
                    # Gentle encouragement for circulation/living rooms to utilize spare space
                    if req.type in {RoomType.LOBBY, RoomType.LIVING_ROOM, RoomType.BEDROOM, RoomType.PORCH}:
                        objective_terms.append(-(w + l))

            model.Add(x + w <= x_max)
            model.Add(y + l <= y_max)

            # Zoning constraints from ArchitecturalRulesEngine
            mandatory_zones, preferred_zones = self.rules_engine.effective_zones(req)
            for z in mandatory_zones:
                z_min, z_max = evaluate_zone_bounds(
                    z, plot_l, self.rules_engine.zone_config, spec.orientation
                )
                model.Add(2 * y + l >= 2 * z_min)
                model.Add(2 * y + l <= 2 * z_max)

            if preferred_zones:
                # Soft penalty if center Y leaves the combined preferred band
                z_bounds = [
                    evaluate_zone_bounds(z, plot_l, self.rules_engine.zone_config, spec.orientation)
                    for z in preferred_zones
                ]
                pref_min = min(b[0] for b in z_bounds)
                pref_max = max(b[1] for b in z_bounds)
                in_pref = model.NewBoolVar(f"in_pref_{req.id}")
                model.Add(2 * y + l >= 2 * pref_min).OnlyEnforceIf(in_pref)
                model.Add(2 * y + l <= 2 * pref_max).OnlyEnforceIf(in_pref)
                objective_terms.append(in_pref.Not() * 400)

            rvars[req.id] = _RoomVars(x=x, y=y, w=w, l=l, rot=rot_var)

        # 2. Pairwise Non-Overlap with exact clear_internal wall-gap accounting
        open_arch_pairs = {
            tuple(sorted((r.source, r.target)))
            for r in topology.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
        }
        rel_by_pair: dict[tuple[str, str], list[RelationshipRule]] = {}
        for rel in topology.relationships:
            rel_by_pair.setdefault(tuple(sorted((rel.source, rel.target))), []).append(rel)

        room_ids = [r.id for r in spec.rooms]
        for i in range(len(room_ids)):
            for j in range(i + 1, len(room_ids)):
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

                # Enforce / reward shared wall contact for relationships
                rels = rel_by_pair.get(pair_key, [])
                if rels:
                    min_span = max(
                        (
                            r.min_opening_width
                            if r.min_opening_width is not None
                            else (
                                catalog.service_door_width
                                if r.relationship
                                in {
                                    RelationshipType.DOOR_CONNECTION,
                                    RelationshipType.OPEN_ARCH_CONNECTION,
                                }
                                else 24
                            )
                        )
                        for r in rels
                    )
                    any_mandatory = any(r.mandatory for r in rels)
                    self._add_shared_wall_constraint(
                        model=model,
                        a=a,
                        b=b,
                        id_a=id_a,
                        id_b=id_b,
                        gap=gap,
                        min_span=min_span,
                        plot_w=plot_w,
                        plot_l=plot_l,
                        b_left=b_left,
                        b_right=b_right,
                        b_above=b_above,
                        b_below=b_below,
                        mandatory=any_mandatory,
                        objective_terms=objective_terms,
                    )

        # 3. Ventilation / Natural Light boundary constraints
        vent_providers = [
            r.id for r in spec.rooms if catalog.get(r.type).provides_ventilation
        ]
        for req in spec.rooms:
            cfg = catalog.get(req.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation):
                continue
            rv = rvars[req.id]
            touch_opts: list[cp_model.IntVar] = []

            # Exterior boundary options
            t_ext_l = model.NewBoolVar(f"ext_l_{req.id}")
            t_ext_r = model.NewBoolVar(f"ext_r_{req.id}")
            t_ext_t = model.NewBoolVar(f"ext_t_{req.id}")
            t_ext_b = model.NewBoolVar(f"ext_b_{req.id}")
            model.Add(rv.x == ext_t).OnlyEnforceIf(t_ext_l)
            model.Add(rv.x + rv.w == plot_w - ext_t).OnlyEnforceIf(t_ext_r)
            model.Add(rv.y == ext_t).OnlyEnforceIf(t_ext_t)
            model.Add(rv.y + rv.l == plot_l - ext_t).OnlyEnforceIf(t_ext_b)
            touch_opts.extend([t_ext_l, t_ext_r, t_ext_t, t_ext_b])

            # Adjacent to O.T.S. or open ventilation provider options
            for vp_id in vent_providers:
                if vp_id == req.id:
                    continue
                vp = rvars[vp_id]
                vp_touch = model.NewBoolVar(f"vent_{req.id}_{vp_id}")
                self._link_touch_indicator(
                    model, rv, vp, f"v_{req.id}_{vp_id}", int_t, 24, plot_w, plot_l, vp_touch
                )
                touch_opts.append(vp_touch)

            model.AddBoolOr(touch_opts)

        # 4. Zone-aligned compactness & front/rear anchoring
        for req in spec.rooms:
            rv = rvars[req.id]
            _, pref_zones = self.rules_engine.effective_zones(req)
            if ZoneName.FRONT in pref_zones:
                # Pull front-entrance spaces (Porch, Verandah) toward bottom edge (plot_l)
                objective_terms.append((plot_l - rv.y - rv.l) * 2)
            elif ZoneName.REAR in pref_zones and ZoneName.CENTRAL not in pref_zones:
                # Pull private/rear spaces (Bedrooms) toward top edge (0)
                objective_terms.append(rv.y * 2)
            else:
                # Gently center central spaces
                dist_mid = model.NewIntVar(0, plot_l, f"mid_{req.id}")
                model.AddAbsEquality(dist_mid, 2 * rv.y + rv.l - plot_l)
                objective_terms.append(dist_mid)
            objective_terms.append(rv.x)

        if objective_terms:
            model.Minimize(sum(objective_terms))

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = self.timeout_seconds
        solver.parameters.num_search_workers = 4
        solver.parameters.random_seed = 42

        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise SolverError(
                f"OR-Tools CP-SAT failed to find a valid layout (status={solver.StatusName(status)})."
            )

        solved_rooms: list[SolvedRoom] = []
        staircases: list[StaircaseSpec] = []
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
                staircases.append(StaircaseSpec(room_id=req.id))

        return SolvedLayout(
            plot_width=plot_w,
            plot_length=plot_l,
            external_wall_thickness=ext_t,
            internal_wall_thickness=int_t,
            orientation=spec.orientation,
            floor=spec.floor,
            title=spec.title,
            rooms=solved_rooms,
            relationships=topology.relationships,
            staircases=staircases,
            metadata={"solver_status": solver.StatusName(status)},
        )

    @staticmethod
    def _add_shared_wall_constraint(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        id_a: str,
        id_b: str,
        gap: int,
        min_span: int,
        plot_w: int,
        plot_l: int,
        b_left: cp_model.IntVar,
        b_right: cp_model.IntVar,
        b_above: cp_model.IntVar,
        b_below: cp_model.IntVar,
        mandatory: bool,
        objective_terms: list[cp_model.LinearExpr],
    ) -> None:
        tl = model.NewBoolVar(f"tl_{id_a}_{id_b}")
        tr = model.NewBoolVar(f"tr_{id_a}_{id_b}")
        ta = model.NewBoolVar(f"ta_{id_a}_{id_b}")
        tb = model.NewBoolVar(f"tb_{id_a}_{id_b}")

        model.AddImplication(tl, b_left)
        model.AddImplication(tr, b_right)
        model.AddImplication(ta, b_above)
        model.AddImplication(tb, b_below)

        model.Add(a.x + a.w + gap == b.x).OnlyEnforceIf(tl)
        model.Add(b.x + b.w + gap == a.x).OnlyEnforceIf(tr)
        model.Add(a.y + a.l + gap == b.y).OnlyEnforceIf(ta)
        model.Add(b.y + b.l + gap == a.y).OnlyEnforceIf(tb)

        # Overlap span checks
        ov_y = model.NewIntVar(-plot_l, plot_l, f"ovy_{id_a}_{id_b}")
        model.Add(ov_y <= a.y + a.l - b.y)
        model.Add(ov_y <= b.y + b.l - a.y)
        model.Add(ov_y <= a.l)
        model.Add(ov_y <= b.l)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tl)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tr)

        ov_x = model.NewIntVar(-plot_w, plot_w, f"ovx_{id_a}_{id_b}")
        model.Add(ov_x <= a.x + a.w - b.x)
        model.Add(ov_x <= b.x + b.w - a.x)
        model.Add(ov_x <= a.w)
        model.Add(ov_x <= b.w)
        model.Add(ov_x >= min_span).OnlyEnforceIf(ta)
        model.Add(ov_x >= min_span).OnlyEnforceIf(tb)

        if mandatory:
            model.AddBoolOr([tl, tr, ta, tb])
        else:
            touched = model.NewBoolVar(f"touched_pref_{id_a}_{id_b}")
            model.AddBoolOr([tl, tr, ta, tb]).OnlyEnforceIf(touched)
            objective_terms.append(touched.Not() * 80)

    @staticmethod
    def _link_touch_indicator(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        prefix: str,
        gap: int,
        min_span: int,
        plot_w: int,
        plot_l: int,
        indicator: cp_model.IntVar,
    ) -> None:
        tl = model.NewBoolVar(f"{prefix}_tl")
        tr = model.NewBoolVar(f"{prefix}_tr")
        ta = model.NewBoolVar(f"{prefix}_ta")
        tb = model.NewBoolVar(f"{prefix}_tb")

        model.Add(a.x + a.w + gap == b.x).OnlyEnforceIf(tl)
        model.Add(b.x + b.w + gap == a.x).OnlyEnforceIf(tr)
        model.Add(a.y + a.l + gap == b.y).OnlyEnforceIf(ta)
        model.Add(b.y + b.l + gap == a.y).OnlyEnforceIf(tb)

        ov_y = model.NewIntVar(-plot_l, plot_l, f"{prefix}_ovy")
        model.Add(ov_y <= a.y + a.l - b.y)
        model.Add(ov_y <= b.y + b.l - a.y)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tl)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tr)

        ov_x = model.NewIntVar(-plot_w, plot_w, f"{prefix}_ovx")
        model.Add(ov_x <= a.x + a.w - b.x)
        model.Add(ov_x <= b.x + b.w - a.x)
        model.Add(ov_x >= min_span).OnlyEnforceIf(ta)
        model.Add(ov_x >= min_span).OnlyEnforceIf(tb)

        model.AddBoolOr([tl, tr, ta, tb]).OnlyEnforceIf(indicator)
