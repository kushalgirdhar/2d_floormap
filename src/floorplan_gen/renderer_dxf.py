"""Optional DXF CAD Exporter driven by the same finalized GeometryModel."""

from __future__ import annotations

from pathlib import Path

import ezdxf

from floorplan_gen.geometry import GeometryArtifacts
from floorplan_gen.units import format_imperial, units_to_inches


class DXFRenderer:
    """Exports GeometryArtifacts to an AutoCAD-compatible DXF document."""

    def build_document(self, artifacts: GeometryArtifacts) -> ezdxf.document.Drawing:
        doc = ezdxf.new(dxfversion="R2010")
        msp = doc.modelspace()
        geom = artifacts.model
        pl = units_to_inches(geom.layout.plot_length)

        doc.layers.add("WALLS", color=7)
        doc.layers.add("DOORS", color=1)
        doc.layers.add("WINDOWS", color=5)
        doc.layers.add("STAIRS", color=7)
        doc.layers.add("DIMENSIONS", color=3)
        doc.layers.add("LABELS", color=7)

        # Flip Y when exporting to standard CAD Y-up coordinates
        def _pt(x_in: float, y_in: float) -> tuple[float, float]:
            return (x_in, pl - y_in)

        for poly in artifacts.wall_solid_polygons:
            if len(poly.exterior) >= 3:
                msp.add_lwpolyline([_pt(x, y) for x, y in poly.exterior], close=True, dxfattribs={"layer": "WALLS"})
            for hole in poly.interiors:
                if len(hole) >= 3:
                    msp.add_lwpolyline([_pt(x, y) for x, y in hole], close=True, dxfattribs={"layer": "WALLS"})

        for d in geom.doors:
            x1, y1 = units_to_inches(d.x1), units_to_inches(d.y1)
            x2, y2 = units_to_inches(d.x2), units_to_inches(d.y2)
            w = units_to_inches(d.width)
            if d.is_arch:
                msp.add_line(_pt(x1, (y1 + y2) / 2.0), _pt(x2, (y1 + y2) / 2.0), dxfattribs={"layer": "DOORS"})
                continue
            if (x2 - x1) >= (y2 - y1):
                hy = y2 if d.opening_direction == "south" else y1
                tip_y = hy + w if d.opening_direction == "south" else hy - w
                msp.add_line(_pt(x1, hy), _pt(x1, tip_y), dxfattribs={"layer": "DOORS"})
                start_a, end_a = (270, 360) if d.opening_direction == "south" else (0, 90)
                msp.add_arc(_pt(x1, hy), radius=w, start_angle=start_a, end_angle=end_a, dxfattribs={"layer": "DOORS"})
            else:
                hx = x2 if d.opening_direction == "east" else x1
                tip_x = hx + w if d.opening_direction == "east" else hx - w
                msp.add_line(_pt(hx, y1), _pt(tip_x, y1), dxfattribs={"layer": "DOORS"})
                start_a, end_a = (270, 360) if d.opening_direction == "east" else (180, 270)
                msp.add_arc(_pt(hx, y1), radius=w, start_angle=start_a, end_angle=end_a, dxfattribs={"layer": "DOORS"})

        for win in geom.windows:
            x1, y1 = units_to_inches(win.x1), units_to_inches(win.y1)
            x2, y2 = units_to_inches(win.x2), units_to_inches(win.y2)
            if (x2 - x1) >= (y2 - y1):
                ym = (y1 + y2) / 2.0
                msp.add_line(_pt(x1, ym), _pt(x2, ym), dxfattribs={"layer": "WINDOWS"})
            else:
                xm = (x1 + x2) / 2.0
                msp.add_line(_pt(xm, y1), _pt(xm, y2), dxfattribs={"layer": "WINDOWS"})

        for r in geom.layout.rooms:
            cx = units_to_inches(r.x + r.x2) / 2.0
            cy = units_to_inches(r.y + r.y2) / 2.0
            msp.add_text(
                r.label.replace("\n", " "),
                dxfattribs={"layer": "LABELS", "height": 7.0},
            ).set_placement(_pt(cx, cy))

        # Overall dimension annotation
        pw = units_to_inches(geom.layout.plot_width)
        msp.add_text(
            f"{format_imperial(geom.layout.plot_width, compact=True)} x {format_imperial(geom.layout.plot_length, compact=True)}",
            dxfattribs={"layer": "DIMENSIONS", "height": 9.0},
        ).set_placement(_pt(pw / 2.0, -24.0))

        return doc

    def export(self, artifacts: GeometryArtifacts, path: Path | str) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc = self.build_document(artifacts)
        doc.saveas(str(out_path))
        return out_path
