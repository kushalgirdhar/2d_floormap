"""Independent Architectural CAD Symbol Generators.

Translates finalized integer GeometryModel entities into technology-agnostic
symbol primitives driven by StyleConfig (zero layout or placement decisions).
"""

from __future__ import annotations

from dataclasses import dataclass

from floorplan_gen.schema import (
    DoorOpening,
    GeometryModel,
    RoomType,
    SolvedRoom,
    StaircaseSpec,
    StyleConfig,
    WindowOpening,
)
from floorplan_gen.units import format_imperial, units_to_inches, units_to_sqft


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
    center_x: float
    center_y: float
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    radius: float
    sweep_flag: int  # 0 or 1 in SVG Y-down coordinates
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


def build_door_symbols(
    doors: list[DoorOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
) -> list[LinePrimitive | ArcPrimitive | TextPrimitive]:
    """Generate CAD door leaf + 90-degree swing arc (or dashed arch)."""
    st = style or StyleConfig()
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive] = []

    for d in doors:
        x1 = units_to_inches(d.x1)
        y1 = units_to_inches(d.y1)
        x2 = units_to_inches(d.x2)
        y2 = units_to_inches(d.y2)
        w = units_to_inches(d.width)

        if d.is_arch:
            cx1, cy1 = x1, (y1 + y2) / 2.0
            cx2, cy2 = x2, (y1 + y2) / 2.0
            if (y2 - y1) > (x2 - x1):
                cx1, cy1 = (x1 + x2) / 2.0, y1
                cx2, cy2 = (x1 + x2) / 2.0, y2
            out.append(
                LinePrimitive(
                    cx1, cy1, cx2, cy2,
                    stroke=st.arch_color,
                    stroke_width=0.9,
                    dasharray=st.arch_dasharray,
                    layer="DOORS",
                )
            )
            if show_tags and d.tag:
                out.append(
                    TextPrimitive(
                        (cx1 + cx2) / 2.0,
                        (cy1 + cy2) / 2.0 - 4.0,
                        d.tag,
                        font_size=7.0,
                        fill=st.label_color,
                        bold=True,
                        layer="DOORS",
                    )
                )
            continue

        is_horizontal = (x2 - x1) >= (y2 - y1)
        if is_horizontal:
            hx = x2 if d.hinge_at_end else x1
            latch_x = x1 if d.hinge_at_end else x2
            hy = y2 if d.opening_direction == "south" else y1
            tip_x = hx
            tip_y = hy + w if d.opening_direction == "south" else hy - w
            latch_y = hy
            if d.opening_direction == "south":
                sweep = 1 if d.hinge_at_end else 0
            else:
                sweep = 0 if d.hinge_at_end else 1
            tag_x = (x1 + x2) / 2.0
            tag_y = hy + (11.0 if d.opening_direction == "south" else -7.0)
        else:
            hx = x2 if d.opening_direction == "east" else x1
            hy = y2 if d.hinge_at_end else y1
            latch_y = y1 if d.hinge_at_end else y2
            tip_x = hx + w if d.opening_direction == "east" else hx - w
            tip_y = hy
            latch_x = hx
            if d.opening_direction == "east":
                sweep = 0 if d.hinge_at_end else 1
            else:
                sweep = 1 if d.hinge_at_end else 0
            tag_x = hx + (12.0 if d.opening_direction == "east" else -12.0)
            tag_y = (y1 + y2) / 2.0

        out.append(
            LinePrimitive(hx, hy, tip_x, tip_y, stroke=st.door_color, stroke_width=st.door_leaf_width, layer="DOORS")
        )
        out.append(
            ArcPrimitive(
                center_x=hx,
                center_y=hy,
                start_x=tip_x,
                start_y=tip_y,
                end_x=latch_x,
                end_y=latch_y,
                radius=w,
                sweep_flag=sweep,
                stroke=st.door_color,
                stroke_width=st.door_arc_width,
                layer="DOORS",
            )
        )
        if show_tags and d.tag:
            out.append(
                TextPrimitive(tag_x, tag_y, d.tag, font_size=6.5, fill=st.tag_color, bold=True, layer="DOORS")
            )

    return out


def build_window_symbols(
    windows: list[WindowOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
) -> list[LinePrimitive | TextPrimitive]:
    """Generate CAD multi-line window and ventilator symbols."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []

    for win in windows:
        x1 = units_to_inches(win.x1)
        y1 = units_to_inches(win.y1)
        x2 = units_to_inches(win.x2)
        y2 = units_to_inches(win.y2)
        is_horizontal = (x2 - x1) >= (y2 - y1)

        if is_horizontal:
            ym = (y1 + y2) / 2.0
            for y_line in (y1 + 1.0, ym, y2 - 1.0):
                out.append(LinePrimitive(x1, y_line, x2, y_line, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x1, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x2, y1, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                tag_y = y1 - 4.0 if y1 <= 12.0 else y2 + 9.0
                out.append(TextPrimitive((x1 + x2) / 2.0, tag_y, win.tag, font_size=6.5, fill=st.label_color, bold=True, layer="WINDOWS"))
        else:
            xm = (x1 + x2) / 2.0
            for x_line in (x1 + 1.0, xm, x2 - 1.0):
                out.append(LinePrimitive(x_line, y1, x_line, y2, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x2, y1, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y2, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                tag_x = x1 - 7.0 if x1 <= 12.0 else x2 + 7.0
                out.append(TextPrimitive(tag_x, (y1 + y2) / 2.0 + 2.0, win.tag, font_size=6.5, fill=st.label_color, bold=True, layer="WINDOWS"))

    return out


def build_staircase_symbols(
    rooms: list[SolvedRoom],
    staircases: list[StaircaseSpec],
    style: StyleConfig | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Draw adaptive straight, L-shaped, or U-shaped staircase treads based on room geometry."""
    st = style or StyleConfig()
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
        tread = min(units_to_inches(sc.tread_units), max(7.0, max(w, h) / 8.0))

        # 1. Straight-flight staircase for narrow shafts
        if w < st.narrow_stair_threshold_inches:
            y_cur = y1 + tread
            while y_cur < y2 - 2.0:
                out.append(LinePrimitive(x1, y_cur, x2, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
                y_cur += tread
            cx = (x1 + x2) / 2.0
            out.append(LinePrimitive(cx, y2 - 6.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(cx - 4.0, y1 + 14.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(cx + 4.0, y1 + 14.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(TextPrimitive(cx, y2 - 10.0, "UP", font_size=7.0, fill=st.label_color, bold=True, layer="STAIRS"))
            continue

        # 2. Wide shallow staircase -> L-shaped horizontal + turn
        if h < w * 0.85:
            landing_w = min(h * 0.65, w * 0.35)
            split_x = x2 - landing_w
            out.append(LinePrimitive(split_x, y1, split_x, y2, stroke=st.stair_stroke_color, stroke_width=0.8, layer="STAIRS"))
            x_cur = x1 + tread
            while x_cur < split_x - 2.0:
                out.append(LinePrimitive(x_cur, y1, x_cur, y2, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
                x_cur += tread
            ym = (y1 + y2) / 2.0
            out.append(LinePrimitive(x1 + 6.0, ym, split_x + landing_w * 0.5, ym, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(split_x + landing_w * 0.5, ym, split_x + landing_w * 0.5, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(TextPrimitive(x1 + 14.0, ym - 4.0, "UP", font_size=7.0, fill=st.label_color, bold=True, layer="STAIRS"))
            continue

        # 3. Classic U-shaped dog-leg / winder staircase
        landing_h = min(w * 0.45, h * 0.28)
        mid_x = (x1 + x2) / 2.0
        flight_bottom = y2
        flight_top = y1 + landing_h

        out.append(LinePrimitive(mid_x, flight_top, mid_x, flight_bottom, stroke=st.stair_stroke_color, stroke_width=0.9, layer="STAIRS"))
        out.append(LinePrimitive(x1, flight_top, x2, flight_top, stroke=st.stair_stroke_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(mid_x, flight_top, x1, y1, stroke=st.stair_stroke_color, stroke_width=0.7, layer="STAIRS"))
        out.append(LinePrimitive(mid_x, flight_top, x2, y1, stroke=st.stair_stroke_color, stroke_width=0.7, layer="STAIRS"))

        y_cur = flight_top + tread
        while y_cur < flight_bottom - 2.0:
            out.append(LinePrimitive(x1, y_cur, mid_x, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
            out.append(LinePrimitive(mid_x, y_cur, x2, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
            y_cur += tread

        rx_mid = (mid_x + x2) / 2.0
        lx_mid = (x1 + mid_x) / 2.0
        arrow_top = y1 + landing_h * 0.5
        out.append(LinePrimitive(rx_mid, flight_bottom - 6.0, rx_mid, arrow_top, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(rx_mid, arrow_top, lx_mid, arrow_top, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid, arrow_top, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid - 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid + 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(TextPrimitive(rx_mid, flight_bottom - 10.0, "UP", font_size=7.0, fill=st.label_color, bold=True, layer="STAIRS"))

    return out


def build_dimension_lines(
    geom: GeometryModel,
    style: StyleConfig | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Generate plot-scaled outer dimension chains (width on top, depth on right)."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)

    offset = min(st.dim_offset_max, max(st.dim_offset_min, min(pw, pl) * st.dim_offset_factor))
    tick = st.dim_tick_inches
    dim_font = min(14.0, max(9.0, min(pw, pl) * 0.03))

    dy = -offset
    out.append(LinePrimitive(0.0, 0.0, 0.0, dy - 6.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, 0.0, pw, dy - 6.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(0.0, dy, pw, dy, stroke=st.dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    out.append(LinePrimitive(-tick, dy + tick, tick, dy - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw - tick, dy + tick, pw + tick, dy - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(
        TextPrimitive(
            pw / 2.0,
            dy - 5.0,
            format_imperial(geom.layout.plot_width, compact=True),
            font_size=dim_font,
            fill=st.dim_text_color,
            layer="DIMENSIONS",
        )
    )

    dx = pw + offset
    out.append(LinePrimitive(pw, 0.0, dx + 6.0, 0.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, pl, dx + 6.0, pl, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx, 0.0, dx, pl, stroke=st.dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, tick, dx + tick, -tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, pl + tick, dx + tick, pl - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(
        TextPrimitive(
            dx + dim_font * 1.1,
            pl / 2.0,
            format_imperial(geom.layout.plot_length, compact=True),
            font_size=dim_font,
            fill=st.dim_text_color,
            rotate_deg=-90.0,
            layer="DIMENSIONS",
        )
    )

    return out


def build_room_labels(
    rooms: list[SolvedRoom],
    style: StyleConfig | None = None,
) -> list[TextPrimitive]:
    """Generate centered serif room labels auto-fitted inside clear room boundaries."""
    st = style or StyleConfig()
    out: list[TextPrimitive] = []
    for r in rooms:
        if r.type == RoomType.STAIRCASE:
            continue
        cx = units_to_inches(r.x + r.x2) / 2.0
        cy = units_to_inches(r.y + r.y2) / 2.0
        w_in = units_to_inches(r.width)
        h_in = units_to_inches(r.length)

        lines = r.label.split("\n")
        longest = max(len(line) for line in lines) if lines else 8
        font_sz = min(
            st.base_font_max,
            max(st.base_font_min, (w_in * 0.78) / max(1, longest * 0.58)),
            h_in * 0.25,
        )

        if len(lines) == 1:
            out.append(TextPrimitive(cx, cy + font_sz * 0.35, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
        else:
            out.append(TextPrimitive(cx, cy - font_sz * 0.25, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
            out.append(TextPrimitive(cx, cy + font_sz * 1.05, lines[1], font_size=font_sz * 0.95, fill=st.label_color, layer="LABELS"))

    return out


def build_extra_cad_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Generate O.T.S. cross dashes, optional title, and area footer."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)

    for r in geom.layout.rooms:
        if r.type == RoomType.OTS:
            x1 = units_to_inches(r.x) + 4.0
            y1 = units_to_inches(r.y) + 4.0
            x2 = units_to_inches(r.x2) - 4.0
            y2 = units_to_inches(r.y2) - 4.0
            if x2 > x1 and y2 > y1:
                out.append(LinePrimitive(x1, y1, x2, y2, stroke=st.ots_cross_color, stroke_width=st.ots_cross_width, dasharray="4,4", layer="EXTRAS"))
                out.append(LinePrimitive(x1, y2, x2, y1, stroke=st.ots_cross_color, stroke_width=st.ots_cross_width, dasharray="4,4", layer="EXTRAS"))

    if geom.layout.title:
        title_font = min(18.0, max(11.0, min(pw, pl) * 0.04))
        out.append(
            TextPrimitive(
                pw / 2.0,
                -42.0,
                geom.layout.title.upper(),
                font_size=title_font,
                fill=st.label_color,
                bold=True,
                layer="EXTRAS",
            )
        )

    area_sqft = units_to_sqft(geom.layout.plot_width, geom.layout.plot_length)
    footer_font = min(13.0, max(8.5, min(pw, pl) * 0.03))
    out.append(
        TextPrimitive(
            pw / 2.0,
            pl + 24.0,
            f"AREA = {area_sqft:.0f} SQFT  ({geom.layout.floor.upper()})",
            font_size=footer_font,
            fill=st.label_color,
            bold=True,
            layer="EXTRAS",
        )
    )
    return out


def build_all_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
    show_tags: bool = True,
) -> SymbolBundle:
    """Assemble complete symbol layers from a finalized GeometryModel."""
    st = style or StyleConfig()
    return SymbolBundle(
        doors=build_door_symbols(geom.doors, style=st, show_tags=show_tags),
        windows=build_window_symbols(geom.windows, style=st, show_tags=show_tags),
        stairs=build_staircase_symbols(geom.layout.rooms, geom.layout.staircases, style=st),
        dimensions=build_dimension_lines(geom, style=st),
        labels=build_room_labels(geom.layout.rooms, style=st),
        extras=build_extra_cad_symbols(geom, style=st),
    )
