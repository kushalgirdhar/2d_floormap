"""Independent Architectural CAD Symbol Generators.

Each generator translates finalized integer GeometryModel entities into
technology-agnostic symbol primitives (lines, arcs, texts, paths) in inches.
"""

from __future__ import annotations

from dataclasses import dataclass

from floorplan_gen.schema import (
    DoorOpening,
    GeometryModel,
    SolvedRoom,
    StaircaseSpec,
    WindowOpening,
)
from floorplan_gen.units import format_imperial, units_to_inches


@dataclass(frozen=True)
class LinePrimitive:
    x1: float
    y1: float
    x2: float
    y2: float
    stroke: str = "#000000"
    stroke_width: float = 0.8
    dasharray: str | None = None
    layer: str = "SYMBOLS"


@dataclass(frozen=True)
class ArcPrimitive:
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    radius: float
    sweep_flag: int  # 0 or 1 in SVG
    stroke: str = "#7A2E28"
    stroke_width: float = 0.7
    layer: str = "DOORS"


@dataclass(frozen=True)
class TextPrimitive:
    x: float
    y: float
    text: str
    font_size: float = 9.0
    fill: str = "#000000"
    anchor: str = "middle"
    rotate_deg: float = 0.0
    bold: bool = False
    layer: str = "LABELS"


@dataclass(frozen=True)
class SymbolBundle:
    doors: list[LinePrimitive | ArcPrimitive | TextPrimitive]
    windows: list[LinePrimitive | TextPrimitive]
    stairs: list[LinePrimitive | TextPrimitive]
    dimensions: list[LinePrimitive | TextPrimitive]
    labels: list[TextPrimitive]
    extras: list[LinePrimitive | TextPrimitive]


def build_door_symbols(doors: list[DoorOpening], show_tags: bool = True) -> list[LinePrimitive | ArcPrimitive | TextPrimitive]:
    """Generate CAD door leaf + 90-degree quarter-circle swing arc (or dashed arch)."""
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive] = []
    door_color = "#7A2E28"

    for d in doors:
        x1 = units_to_inches(d.x1)
        y1 = units_to_inches(d.y1)
        x2 = units_to_inches(d.x2)
        y2 = units_to_inches(d.y2)
        w = units_to_inches(d.width)

        if d.is_arch:
            # Dashed arch threshold matching floorplan_000378.png
            cx1, cy1 = x1, (y1 + y2) / 2.0
            cx2, cy2 = x2, (y1 + y2) / 2.0
            if (y2 - y1) > (x2 - x1):
                cx1, cy1 = (x1 + x2) / 2.0, y1
                cx2, cy2 = (x1 + x2) / 2.0, y2
            out.append(LinePrimitive(cx1, cy1, cx2, cy2, stroke="#B22222", stroke_width=0.9, dasharray="4,3", layer="DOORS"))
            if show_tags:
                out.append(TextPrimitive((cx1 + cx2) / 2.0, (cy1 + cy2) / 2.0 - 4.0, "O", font_size=7.0, fill="#000000", bold=True, layer="DOORS"))
            continue

        is_horizontal = (x2 - x1) >= (y2 - y1)
        if is_horizontal:
            hx = x1
            hy = y2 if d.opening_direction == "south" else y1
            tip_x = hx
            tip_y = hy + w if d.opening_direction == "south" else hy - w
            latch_x = x2
            latch_y = hy
            sweep = 0 if d.opening_direction == "south" else 1
            tag_x, tag_y = (x1 + x2) / 2.0, hy + (12.0 if d.opening_direction == "south" else -8.0)
        else:
            hx = x2 if d.opening_direction == "east" else x1
            hy = y1
            tip_x = hx + w if d.opening_direction == "east" else hx - w
            tip_y = hy
            latch_x = hx
            latch_y = y2
            sweep = 1 if d.opening_direction == "east" else 0
            tag_x, tag_y = hx + (14.0 if d.opening_direction == "east" else -14.0), (y1 + y2) / 2.0

        # Door leaf + swing arc
        out.append(LinePrimitive(hx, hy, tip_x, tip_y, stroke=door_color, stroke_width=1.0, layer="DOORS"))
        out.append(ArcPrimitive(tip_x, tip_y, latch_x, latch_y, radius=w, sweep_flag=sweep, stroke=door_color, stroke_width=0.65, layer="DOORS"))
        if show_tags and d.tag:
            out.append(TextPrimitive(tag_x, tag_y, d.tag, font_size=6.5, fill="#333333", bold=True, layer="DOORS"))

    return out


def build_window_symbols(windows: list[WindowOpening], show_tags: bool = True) -> list[LinePrimitive | TextPrimitive]:
    """Generate CAD multi-line blue window and ventilator symbols."""
    out: list[LinePrimitive | TextPrimitive] = []
    win_color = "#1B3B8C"

    for win in windows:
        x1 = units_to_inches(win.x1)
        y1 = units_to_inches(win.y1)
        x2 = units_to_inches(win.x2)
        y2 = units_to_inches(win.y2)
        is_horizontal = (x2 - x1) >= (y2 - y1)

        if is_horizontal:
            ym = (y1 + y2) / 2.0
            for y_line in (y1 + 1.0, ym, y2 - 1.0):
                out.append(LinePrimitive(x1, y_line, x2, y_line, stroke=win_color, stroke_width=0.8, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x1, y2, stroke="#000000", stroke_width=0.8, layer="WINDOWS"))
            out.append(LinePrimitive(x2, y1, x2, y2, stroke="#000000", stroke_width=0.8, layer="WINDOWS"))
            if show_tags:
                tag_y = y1 - 4.0 if y1 <= 12.0 else y2 + 9.0
                out.append(TextPrimitive((x1 + x2) / 2.0, tag_y, win.tag, font_size=6.5, fill="#000000", bold=True, layer="WINDOWS"))
        else:
            xm = (x1 + x2) / 2.0
            for x_line in (x1 + 1.0, xm, x2 - 1.0):
                out.append(LinePrimitive(x_line, y1, x_line, y2, stroke=win_color, stroke_width=0.8, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x2, y1, stroke="#000000", stroke_width=0.8, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y2, x2, y2, stroke="#000000", stroke_width=0.8, layer="WINDOWS"))
            if show_tags:
                tag_x = x1 - 7.0 if x1 <= 12.0 else x2 + 7.0
                out.append(TextPrimitive(tag_x, (y1 + y2) / 2.0 + 2.0, win.tag, font_size=6.5, fill="#000000", bold=True, layer="WINDOWS"))

    return out


def build_staircase_symbols(rooms: list[SolvedRoom], staircases: list[StaircaseSpec]) -> list[LinePrimitive | TextPrimitive]:
    """Draw parametric U-shaped / L-shaped CAD staircase treads and UP arrow."""
    out: list[LinePrimitive | TextPrimitive] = []
    room_map = {r.id: r for r in rooms}

    for sc in staircases:
        r = room_map.get(sc.room_id)
        if not r:
            continue
        x1 = units_to_inches(r.x)
        y1 = units_to_inches(r.y)
        x2 = units_to_inches(r.x2)
        y2 = units_to_inches(r.y2)
        w = x2 - x1
        h = y2 - y1

        tread = min(units_to_inches(sc.tread_units), max(7.0, h / 8.0))
        landing_h = min(w * 0.45, h * 0.28)
        mid_x = (x1 + x2) / 2.0
        flight_bottom = y2
        flight_top = y1 + landing_h

        # Center stringer & landing divider
        out.append(LinePrimitive(mid_x, flight_top, mid_x, flight_bottom, stroke="#000000", stroke_width=0.9, layer="STAIRS"))
        out.append(LinePrimitive(x1, flight_top, x2, flight_top, stroke="#000000", stroke_width=0.8, layer="STAIRS"))

        # Diagonal winder lines in landing (matching floorplan_000378.png)
        out.append(LinePrimitive(mid_x, flight_top, x1, y1, stroke="#000000", stroke_width=0.7, layer="STAIRS"))
        out.append(LinePrimitive(mid_x, flight_top, x2, y1, stroke="#000000", stroke_width=0.7, layer="STAIRS"))

        # Steps along both flights
        y_cur = flight_top + tread
        while y_cur < flight_bottom - 2.0:
            out.append(LinePrimitive(x1, y_cur, mid_x, y_cur, stroke="#000000", stroke_width=0.65, layer="STAIRS"))
            out.append(LinePrimitive(mid_x, y_cur, x2, y_cur, stroke="#000000", stroke_width=0.65, layer="STAIRS"))
            y_cur += tread

        # UP direction polyline + arrowhead
        rx_mid = (mid_x + x2) / 2.0
        lx_mid = (x1 + mid_x) / 2.0
        arrow_top = y1 + landing_h * 0.5
        out.append(LinePrimitive(rx_mid, flight_bottom - 6.0, rx_mid, arrow_top, stroke="#222222", stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(rx_mid, arrow_top, lx_mid, arrow_top, stroke="#222222", stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid, arrow_top, lx_mid, flight_bottom - 12.0, stroke="#222222", stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid - 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke="#222222", stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid + 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke="#222222", stroke_width=0.8, layer="STAIRS"))
        out.append(TextPrimitive(rx_mid, flight_bottom - 10.0, "UP", font_size=7.0, fill="#000000", bold=True, layer="STAIRS"))

    return out


def build_dimension_lines(geom: GeometryModel) -> list[LinePrimitive | TextPrimitive]:
    """Generate outer plot width (top) and plot depth (right) dimension chains."""
    out: list[LinePrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)
    dim_color = "#5C3A2E"
    offset = 24.0
    tick = 4.0

    # Top horizontal dimension
    dy = -offset
    out.append(LinePrimitive(0.0, 0.0, 0.0, dy - 6.0, stroke=dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, 0.0, pw, dy - 6.0, stroke=dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(0.0, dy, pw, dy, stroke=dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    # Architectural diagonal ticks
    out.append(LinePrimitive(-tick, dy + tick, tick, dy - tick, stroke=dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw - tick, dy + tick, pw + tick, dy - tick, stroke=dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(
        TextPrimitive(
            pw / 2.0,
            dy - 5.0,
            format_imperial(geom.layout.plot_width, compact=True),
            font_size=11.0,
            fill="#5C1916",
            bold=False,
            layer="DIMENSIONS",
        )
    )

    # Right vertical dimension
    dx = pw + offset
    out.append(LinePrimitive(pw, 0.0, dx + 6.0, 0.0, stroke=dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, pl, dx + 6.0, pl, stroke=dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx, 0.0, dx, pl, stroke=dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, tick, dx + tick, -tick, stroke=dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, pl + tick, dx + tick, pl - tick, stroke=dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(
        TextPrimitive(
            dx + 12.0,
            pl / 2.0,
            format_imperial(geom.layout.plot_length, compact=True),
            font_size=11.0,
            fill="#5C1916",
            rotate_deg=-90.0,
            layer="DIMENSIONS",
        )
    )

    return out


def build_room_labels(rooms: list[SolvedRoom]) -> list[TextPrimitive]:
    """Generate centered serif room labels auto-fitted inside clear room boundaries."""
    out: list[TextPrimitive] = []
    for r in rooms:
        if r.type.value == "staircase":
            continue
        cx = units_to_inches(r.x + r.x2) / 2.0
        cy = units_to_inches(r.y + r.y2) / 2.0
        w_in = units_to_inches(r.width)
        h_in = units_to_inches(r.length)

        lines = r.label.split("\n")
        longest = max(len(line) for line in lines) if lines else 8
        # Scale font so label fits cleanly inside room width & height
        font_sz = min(10.5, max(5.5, (w_in * 0.78) / max(1, longest * 0.58)), h_in * 0.25)

        if len(lines) == 1:
            out.append(TextPrimitive(cx, cy + font_sz * 0.35, lines[0], font_size=font_sz, layer="LABELS"))
        else:
            out.append(TextPrimitive(cx, cy - font_sz * 0.25, lines[0], font_size=font_sz, layer="LABELS"))
            out.append(TextPrimitive(cx, cy + font_sz * 1.05, lines[1], font_size=font_sz * 0.95, layer="LABELS"))

        # Add O.T.S. cross diagonal indicator if room is O.T.S.
    return out


def build_extra_cad_symbols(geom: GeometryModel) -> list[LinePrimitive | TextPrimitive]:
    """Generate O.T.S. dashed cross / plot title / orientation compass primitives."""
    out: list[LinePrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)

    for r in geom.layout.rooms:
        if r.type.value == "ots":
            x1 = units_to_inches(r.x) + 4.0
            y1 = units_to_inches(r.y) + 4.0
            x2 = units_to_inches(r.x2) - 4.0
            y2 = units_to_inches(r.y2) - 4.0
            if x2 > x1 and y2 > y1:
                out.append(LinePrimitive(x1, y1, x2, y2, stroke="#CCCCCC", stroke_width=0.45, dasharray="4,4", layer="EXTRAS"))
                out.append(LinePrimitive(x1, y2, x2, y1, stroke="#CCCCCC", stroke_width=0.45, dasharray="4,4", layer="EXTRAS"))

    if geom.layout.title:
        out.append(
            TextPrimitive(
                pw / 2.0,
                -44.0,
                geom.layout.title.upper(),
                font_size=14.0,
                fill="#000000",
                bold=True,
                layer="EXTRAS",
            )
        )

    if geom.layout.orientation is not None:
        # Compass rose in top-right corner outside plot boundary
        cx, cy, r = pw + 34.0, -34.0, 14.0
        out.append(LinePrimitive(cx, cy - r, cx, cy + r, stroke="#000000", stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(cx - r, cy, cx + r, cy, stroke="#000000", stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(cx - r * 0.6, cy - r * 0.6, cx + r * 0.6, cy + r * 0.6, stroke="#555555", stroke_width=0.6, layer="EXTRAS"))
        out.append(LinePrimitive(cx - r * 0.6, cy + r * 0.6, cx + r * 0.6, cy - r * 0.6, stroke="#555555", stroke_width=0.6, layer="EXTRAS"))
        # Labels N/S/E/W based on front entrance facing orientation
        ori = geom.layout.orientation.value
        labels_map = {
            "north": ("S", "N", "W", "E"),
            "south": ("N", "S", "E", "W"),
            "east": ("W", "E", "N", "S"),
            "west": ("E", "W", "S", "N"),
        }
        top_l, bot_l, right_l, left_l = labels_map[ori]
        out.append(TextPrimitive(cx, cy - r - 4.0, top_l, font_size=8.0, bold=True, layer="EXTRAS"))
        out.append(TextPrimitive(cx, cy + r + 9.0, bot_l, font_size=8.0, bold=True, layer="EXTRAS"))
        out.append(TextPrimitive(cx + r + 7.0, cy + 3.0, right_l, font_size=8.0, bold=True, layer="EXTRAS"))
        out.append(TextPrimitive(cx - r - 7.0, cy + 3.0, left_l, font_size=8.0, bold=True, layer="EXTRAS"))

    area_sqft = (geom.layout.plot_width * geom.layout.plot_length) / (24.0 * 24.0)
    out.append(
        TextPrimitive(
            pw / 2.0,
            pl + 26.0,
            f"AREA = {area_sqft:.0f} SQFT  ({geom.layout.floor.upper()})",
            font_size=10.0,
            fill="#000000",
            bold=True,
            layer="EXTRAS",
        )
    )
    return out


def build_all_symbols(geom: GeometryModel, show_tags: bool = True) -> SymbolBundle:
    """Assemble complete symbol layers from a finalized GeometryModel."""
    return SymbolBundle(
        doors=build_door_symbols(geom.doors, show_tags=show_tags),
        windows=build_window_symbols(geom.windows, show_tags=show_tags),
        stairs=build_staircase_symbols(geom.layout.rooms, geom.layout.staircases),
        dimensions=build_dimension_lines(geom),
        labels=build_room_labels(geom.layout.rooms),
        extras=build_extra_cad_symbols(geom),
    )
