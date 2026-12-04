"""Pure SVG Renderer driven entirely by GeometryArtifacts, SymbolBundle, and StyleConfig."""

from __future__ import annotations

import drawsvg as draw

from floorplan_gen.geometry import GeometryArtifacts
from floorplan_gen.schema import StyleConfig
from floorplan_gen.symbols import (
    ArcPrimitive,
    LinePrimitive,
    SymbolBundle,
    TextPrimitive,
)
from floorplan_gen.units import units_to_inches


class SVGRenderer:
    """Renders finalized CAD geometry and symbols into clean vector SVG."""

    def __init__(self, style: StyleConfig | None = None) -> None:
        self.style = style or StyleConfig()

    def render(self, artifacts: GeometryArtifacts, symbols: SymbolBundle) -> draw.Drawing:
        st = self.style
        geom = artifacts.model
        pw = units_to_inches(geom.layout.plot_width)
        pl = units_to_inches(geom.layout.plot_length)

        gate_pad = (
            (st.main_gate_ramp_depth_inches if st.show_main_gate_ramp else 0.0)
            + st.footer_base_offset_inches
            + st.footer_gate_clearance_inches
            + 20.0
            if st.show_main_gate
            else st.min_padding_inches
        )
        padding = min(
            st.max_padding_inches,
            max(st.min_padding_inches, gate_pad, max(pw, pl) * st.padding_factor),
        )
        total_w = pw + 2.0 * padding
        total_h = pl + 2.0 * padding
        canvas_w = total_w * st.scale_px_per_inch
        canvas_h = total_h * st.scale_px_per_inch

        d = draw.Drawing(
            canvas_w,
            canvas_h,
            origin=(-padding, -padding),
            viewBox=f"{-padding} {-padding} {total_w} {total_h}",
        )

        # Layer 1: Pure paper background
        d.append(draw.Rectangle(-padding, -padding, total_w, total_h, fill=st.paper_color))

        # Layer 2: Shapely-merged hollow CAD walls (holes preserved)
        for poly in artifacts.wall_solid_polygons:
            if len(poly.exterior) < 3:
                continue
            path = draw.Path(
                fill=st.wall_fill_color,
                fill_rule="evenodd",
                stroke=st.wall_stroke_color,
                stroke_width=st.wall_stroke_width,
                stroke_linejoin="miter",
            )
            _append_ring(path, poly.exterior)
            for hole in poly.interiors:
                if len(hole) >= 3:
                    _append_ring(path, hole)
            d.append(path)

        # Dashed threshold / overhang walls
        for w in geom.walls:
            if not w.is_dashed:
                continue
            x1 = units_to_inches(w.x1)
            y1 = units_to_inches(w.y1)
            x2 = units_to_inches(w.x2)
            y2 = units_to_inches(w.y2)
            if w.orientation == "horizontal":
                ym = (y1 + y2) / 2.0
                d.append(
                    draw.Line(
                        x1, ym, x2, ym,
                        stroke=st.dashed_wall_color,
                        stroke_width=st.dashed_wall_width,
                        stroke_dasharray=st.dashed_wall_pattern,
                    )
                )
            else:
                xm = (x1 + x2) / 2.0
                d.append(
                    draw.Line(
                        xm, y1, xm, y2,
                        stroke=st.dashed_wall_color,
                        stroke_width=st.dashed_wall_width,
                        stroke_dasharray=st.dashed_wall_pattern,
                    )
                )

        # Layers 3..7: Symbol primitives
        for prim in (
            symbols.extras
            + symbols.stairs
            + symbols.windows
            + symbols.doors
            + symbols.dimensions
            + symbols.labels
        ):
            self._append_primitive(d, prim, st.font_family)

        return d

    @staticmethod
    def _append_primitive(
        d: draw.Drawing,
        prim: LinePrimitive | ArcPrimitive | TextPrimitive,
        font_family: str,
    ) -> None:
        if isinstance(prim, LinePrimitive):
            kwargs = {"stroke": prim.stroke, "stroke_width": prim.stroke_width}
            if prim.dasharray:
                kwargs["stroke_dasharray"] = prim.dasharray
            d.append(draw.Line(prim.x1, prim.y1, prim.x2, prim.y2, **kwargs))
        elif isinstance(prim, ArcPrimitive):
            path = draw.Path(fill="none", stroke=prim.stroke, stroke_width=prim.stroke_width)
            path.M(prim.start_x, prim.start_y)
            path.A(prim.radius, prim.radius, 0, 0, prim.sweep_flag, prim.end_x, prim.end_y)
            d.append(path)
        elif isinstance(prim, TextPrimitive):
            kwargs = {
                "fill": prim.fill,
                "text_anchor": prim.anchor,
                "font_family": font_family,
            }
            if prim.bold:
                kwargs["font_weight"] = "bold"
            if abs(prim.rotate_deg) > 1e-3:
                kwargs["transform"] = f"rotate({prim.rotate_deg}, {prim.x}, {prim.y})"
            d.append(draw.Text(prim.text, prim.font_size, prim.x, prim.y, **kwargs))


def _append_ring(path: draw.Path, ring: list[tuple[float, float]]) -> None:
    path.M(ring[0][0], ring[0][1])
    for x, y in ring[1:]:
        path.L(x, y)
    path.Z()
