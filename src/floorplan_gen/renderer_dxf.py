"""AutoCAD DXF Exporter driven by the exact same GeometryArtifacts and SymbolBundle."""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf

from floorplan_gen.geometry import GeometryArtifacts
from floorplan_gen.symbols import (
    ArcPrimitive,
    LinePrimitive,
    SymbolBundle,
    TextPrimitive,
    build_all_symbols,
)
from floorplan_gen.units import units_to_inches


class DXFRenderer:
    """Exports GeometryArtifacts and SymbolBundle to an AutoCAD R2010 DXF document."""

    def build_document(
        self,
        artifacts: GeometryArtifacts,
        symbols: SymbolBundle | None = None,
    ) -> ezdxf.document.Drawing:
        doc = ezdxf.new(dxfversion="R2010")
        msp = doc.modelspace()
        geom = artifacts.model
        sym = symbols or build_all_symbols(geom)
        pl = units_to_inches(geom.layout.plot_length)

        layer_colors = {
            "WALLS": 7,
            "DOORS": 1,
            "WINDOWS": 5,
            "STAIRS": 7,
            "DIMENSIONS": 3,
            "LABELS": 7,
            "EXTRAS": 8,
            "SYMBOLS": 7,
        }
        for lname, color in layer_colors.items():
            if lname not in doc.layers:
                doc.layers.add(lname, color=color)

        def _pt(x_in: float, y_in: float) -> tuple[float, float]:
            return (x_in, pl - y_in)

        # Solid wall polygons (exterior + inner hole loops)
        for poly in artifacts.wall_solid_polygons:
            if len(poly.exterior) >= 3:
                msp.add_lwpolyline([_pt(x, y) for x, y in poly.exterior], close=True, dxfattribs={"layer": "WALLS"})
            for hole in poly.interiors:
                if len(hole) >= 3:
                    msp.add_lwpolyline([_pt(x, y) for x, y in hole], close=True, dxfattribs={"layer": "WALLS"})

        # Dashed threshold walls
        for w in geom.walls:
            if not w.is_dashed:
                continue
            x1, y1 = units_to_inches(w.x1), units_to_inches(w.y1)
            x2, y2 = units_to_inches(w.x2), units_to_inches(w.y2)
            if w.orientation == "horizontal":
                ym = (y1 + y2) / 2.0
                msp.add_line(_pt(x1, ym), _pt(x2, ym), dxfattribs={"layer": "WALLS"})
            else:
                xm = (x1 + x2) / 2.0
                msp.add_line(_pt(xm, y1), _pt(xm, y2), dxfattribs={"layer": "WALLS"})

        # Export all SymbolBundle primitives (doors, windows, stairs, dimensions, labels, extras)
        for prim in (
            sym.extras
            + sym.stairs
            + sym.windows
            + sym.doors
            + sym.dimensions
            + sym.labels
        ):
            layer = prim.layer if prim.layer in layer_colors else "SYMBOLS"
            if isinstance(prim, LinePrimitive):
                msp.add_line(_pt(prim.x1, prim.y1), _pt(prim.x2, prim.y2), dxfattribs={"layer": layer})
            elif isinstance(prim, ArcPrimitive):
                cx, cy = _pt(prim.center_x, prim.center_y)
                sx, sy = _pt(prim.start_x, prim.start_y)
                ex, ey = _pt(prim.end_x, prim.end_y)
                a1 = math.degrees(math.atan2(sy - cy, sx - cx)) % 360.0
                a2 = math.degrees(math.atan2(ey - cy, ex - cx)) % 360.0
                # SVG sweep_flag=1 in Y-down corresponds to clockwise in Y-up (swap angles for CCW DXF arc)
                start_a, end_a = (a2, a1) if prim.sweep_flag == 1 else (a1, a2)
                msp.add_arc(
                    (cx, cy),
                    radius=prim.radius,
                    start_angle=start_a,
                    end_angle=end_a,
                    dxfattribs={"layer": layer},
                )
            elif isinstance(prim, TextPrimitive):
                msp.add_text(
                    prim.text,
                    dxfattribs={
                        "layer": layer,
                        "height": prim.font_size,
                        "rotation": -prim.rotate_deg,
                    },
                ).set_placement(_pt(prim.x, prim.y))

        return doc

    def export(
        self,
        artifacts: GeometryArtifacts,
        path: Path | str,
        symbols: SymbolBundle | None = None,
    ) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc = self.build_document(artifacts, symbols=symbols)
        doc.saveas(str(out_path))
        return out_path
