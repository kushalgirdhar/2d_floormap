"""Independent Architectural CAD Symbol Generators.

Translates finalized integer GeometryModel entities into technology-agnostic
symbol primitives driven by StyleConfig (zero layout or placement decisions).
"""

from __future__ import annotations

from dataclasses import dataclass

from floorplan_gen.geometry import select_main_gate_span_units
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
    extras: list[LinePrimitive | ArcPrimitive | TextPrimitive]


def build_door_symbols(
    doors: list[DoorOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
    room_map: dict[str, SolvedRoom] | None = None,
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
                        font_size=st.stair_font_size,
                        fill=st.label_color,
                        bold=True,
                        layer="DOORS",
                    )
                )
            continue

        is_horizontal = (x2 - x1) >= (y2 - y1)
        swing_in_micro = False
        if room_map and len(d.connected_rooms) >= 2:
            # Flip door tag onto parent side when swinging into a compact utility/micro room (< 62 in)
            target_r = room_map.get(d.connected_rooms[1])
            if target_r is not None:
                tw_in = units_to_inches(target_r.width)
                th_in = units_to_inches(target_r.length)
                if (tw_in < 44.0 and th_in < 44.0) or (
                    target_r.type in {RoomType.TOILET, RoomType.PUJA} and min(tw_in, th_in) < 60.0 and max(tw_in, th_in) < 72.0
                ):
                    swing_in_micro = True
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
            if swing_in_micro:
                tag_y = y1 - 6.0 if d.opening_direction == "south" else y2 + 9.0
            else:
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
            if swing_in_micro:
                tag_x = x1 - 9.0 if d.opening_direction == "east" else x2 + 9.0
            else:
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
                TextPrimitive(tag_x, tag_y, d.tag, font_size=st.tag_font_size, fill=st.tag_color, bold=True, layer="DOORS")
            )

    return out


def build_window_symbols(
    windows: list[WindowOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
    room_map: dict[str, SolvedRoom] | None = None,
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
        host = room_map.get(win.room_id) if room_map else None
        other = room_map.get(win.exterior_or_ots) if (room_map and win.exterior_or_ots != "exterior") else None
        prefer_host_side = other is not None and other.type == RoomType.OTS

        if is_horizontal:
            ym = (y1 + y2) / 2.0
            for y_line in (y1 + 1.0, ym, y2 - 1.0):
                out.append(LinePrimitive(x1, y_line, x2, y_line, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x1, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x2, y1, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                if host is not None:
                    host_cy = units_to_inches(host.y + host.y2) / 2.0
                    host_above = host_cy < ym
                    tag_y = (y1 - 4.0 if host_above else y2 + 9.0) if prefer_host_side else (y2 + 9.0 if host_above else y1 - 4.0)
                else:
                    tag_y = y1 - 4.0 if y1 <= 12.0 else y2 + 9.0
                out.append(TextPrimitive((x1 + x2) / 2.0, tag_y, win.tag, font_size=st.tag_font_size, fill=st.label_color, bold=True, layer="WINDOWS"))
        else:
            xm = (x1 + x2) / 2.0
            for x_line in (x1 + 1.0, xm, x2 - 1.0):
                out.append(LinePrimitive(x_line, y1, x_line, y2, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x2, y1, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y2, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                if host is not None:
                    host_cx = units_to_inches(host.x + host.x2) / 2.0
                    host_left = host_cx < xm
                    tag_x = (x1 - 7.0 if host_left else x2 + 7.0) if prefer_host_side else (x2 + 7.0 if host_left else x1 - 7.0)
                else:
                    tag_x = x1 - 7.0 if x1 <= 12.0 else x2 + 7.0
                out.append(TextPrimitive(tag_x, (y1 + y2) / 2.0 + 2.0, win.tag, font_size=st.tag_font_size, fill=st.label_color, bold=True, layer="WINDOWS"))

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
            out.append(TextPrimitive(cx, y2 - 12.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))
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
            up_x = min(split_x - 10.0, max(x1 + 22.0, (x1 + split_x) * 0.5))
            out.append(TextPrimitive(up_x, ym - 5.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))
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
        out.append(TextPrimitive(rx_mid, flight_bottom - 10.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))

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
    gate_room_id: str | None = None,
    gate_leaf_len: float = 0.0,
    doors: list[DoorOpening] | None = None,
    windows: list[WindowOpening] | None = None,
) -> list[TextPrimitive]:
    """Generate centered serif room labels auto-fitted inside clear room boundaries."""
    st = style or StyleConfig()
    out: list[TextPrimitive] = []
    room_map = {rm.id: rm for rm in rooms}
    for r in rooms:
        if r.type == RoomType.STAIRCASE:
            continue
        rx1 = units_to_inches(r.x)
        ry1 = units_to_inches(r.y)
        rx2 = units_to_inches(r.x2)
        ry2 = units_to_inches(r.y2)
        cx = (rx1 + rx2) / 2.0
        cy = (ry1 + ry2) / 2.0
        w_in = units_to_inches(r.width)
        h_in = units_to_inches(r.length)

        # Nudge room labels in compact rooms clear of intruding inward door swings and O.T.S. window tags
        clear_w_in = w_in
        clear_h_in = h_in
        if (doors or windows) and (w_in < 110.0 or h_in < 90.0):
            clear_x1, clear_x2 = rx1 + 4.0, rx2 - 4.0
            clear_y1, clear_y2 = ry1 + 4.0, ry2 - 4.0
            for d in (doors or ()):
                if d.is_arch or r.id not in d.connected_rooms:
                    continue
                dx1, dy1 = units_to_inches(d.x1), units_to_inches(d.y1)
                dx2, dy2 = units_to_inches(d.x2), units_to_inches(d.y2)
                dw = units_to_inches(d.width)
                # Determine swing bounding box in inches
                if d.opening_direction == "south":
                    sx1, sy1, sx2, sy2 = dx1, dy2, dx2, dy2 + dw
                elif d.opening_direction == "north":
                    sx1, sy1, sx2, sy2 = dx1, dy1 - dw, dx2, dy1
                elif d.opening_direction == "east":
                    sx1, sy1, sx2, sy2 = dx2, dy1, dx2 + dw, dy2
                else:
                    sx1, sy1, sx2, sy2 = dx1 - dw, dy1, dx1, dy2
                # Check if this swing actually enters room r
                ix1, iy1 = max(rx1, sx1), max(ry1, sy1)
                ix2, iy2 = min(rx2, sx2), min(ry2, sy2)
                if ix2 - ix1 <= 4.0 or iy2 - iy1 <= 4.0:
                    continue
                # Try carving clear side horizontally first if sufficient width remains
                left_free = sx1 - rx1
                right_free = rx2 - sx2
                top_free = sy1 - ry1
                bot_free = ry2 - sy2
                best_horiz = max(left_free, right_free)
                best_vert = max(top_free, bot_free)
                if best_horiz >= best_vert and best_horiz >= 14.0:
                    if right_free >= left_free:
                        clear_x1 = max(clear_x1, sx2 + 2.0)
                    else:
                        clear_x2 = min(clear_x2, sx1 - 2.0)
                elif best_vert >= 12.0:
                    if bot_free >= top_free:
                        clear_y1 = max(clear_y1, sy2 + 2.0)
                    else:
                        clear_y2 = min(clear_y2, sy1 - 2.0)
            for win in (windows or ()):
                if win.room_id != r.id or win.exterior_or_ots == "exterior":
                    continue
                other_r = room_map.get(win.exterior_or_ots)
                if other_r is None or other_r.type != RoomType.OTS:
                    continue
                wx1, wy1 = units_to_inches(win.x1), units_to_inches(win.y1)
                wx2, wy2 = units_to_inches(win.x2), units_to_inches(win.y2)
                if (wx2 - wx1) >= (wy2 - wy1):
                    if cy < (wy1 + wy2) / 2.0:
                        clear_y2 = min(clear_y2, wy1 - 12.0)
                    else:
                        clear_y1 = max(clear_y1, wy2 + 12.0)
                else:
                    if cx < (wx1 + wx2) / 2.0:
                        clear_x2 = min(clear_x2, wx1 - 12.0)
                    else:
                        clear_x1 = max(clear_x1, wx2 + 12.0)
            if clear_x2 - clear_x1 >= 14.0:
                cx = (clear_x1 + clear_x2) / 2.0
                clear_w_in = clear_x2 - clear_x1
            if clear_y2 - clear_y1 >= 12.0:
                cy = (clear_y1 + clear_y2) / 2.0
                clear_h_in = clear_y2 - clear_y1

        avail_w = max(16.0, clear_w_in * 0.85)
        lines = r.label.split("\n")
        title_len = len(lines[0]) if lines else 8
        dim_len = max((len(l) for l in lines[1:]), default=title_len)
        height_cap = max(st.base_font_min * 0.85, clear_h_in * 0.25)
        font_sz = min(
            st.base_font_max,
            max(st.base_font_min * 0.9, avail_w / max(1, title_len * 0.58)),
            height_cap,
        )
        dim_sz = min(
            font_sz * 0.95,
            max(st.base_font_min * 0.8, avail_w / max(1, dim_len * 0.56)),
            height_cap * 0.95,
        )

        # Keep front entrance room label cleanly above inward Main Gate swing arcs
        if gate_room_id is not None and r.id == gate_room_id and gate_leaf_len > 0.0:
            clear_h = h_in - min(h_in * 0.65, gate_leaf_len)
            if clear_h >= font_sz * 2.8 and (cy + font_sz * 1.2) > (units_to_inches(r.y2) - gate_leaf_len):
                cy = units_to_inches(r.y) + clear_h / 2.0

        if len(lines) == 1:
            out.append(TextPrimitive(cx, cy + font_sz * 0.35, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
        else:
            out.append(TextPrimitive(cx, cy - font_sz * 0.25, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
            out.append(TextPrimitive(cx, cy + font_sz * 1.0, lines[1], font_size=dim_sz, fill=st.label_color, layer="LABELS"))

    return out


def build_extra_cad_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
) -> list[LinePrimitive | ArcPrimitive | TextPrimitive]:
    """Generate O.T.S. cross dashes, front Main Gate + driveway ramp, optional title, and area footer."""
    st = style or StyleConfig()
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive] = []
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
        title_font = min(st.title_font_max, max(st.title_font_min, min(pw, pl) * 0.04))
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

    extra_footer_drop = _add_main_gate_and_ramp(geom, st, out)

    area_sqft = units_to_sqft(geom.layout.plot_width, geom.layout.plot_length)
    footer_font = min(st.footer_font_max, max(st.footer_font_min, min(pw, pl) * 0.03))
    out.append(
        TextPrimitive(
            pw / 2.0,
            pl + st.footer_base_offset_inches + extra_footer_drop,
            st.area_footer_template.format(area_sqft=area_sqft, floor=geom.layout.floor.upper()),
            font_size=footer_font,
            fill=st.label_color,
            bold=True,
            layer="EXTRAS",
        )
    )
    return out


def _select_main_gate_geometry(
    geom: GeometryModel,
    st: StyleConfig,
) -> tuple[SolvedRoom, float, float, float, float, float, float] | None:
    """Resolve front Main Gate room and (gx1, gx2, gy, gate_w, leaf_len, pillar) in inches."""
    gate_units = select_main_gate_span_units(geom.layout, st)
    if gate_units is None:
        return None
    gate_room, gx1_u, gx2_u, gate_w_u, pillar_u = gate_units
    pl = units_to_inches(geom.layout.plot_length)
    gate_w = units_to_inches(gate_w_u)
    return (
        gate_room,
        units_to_inches(gx1_u),
        units_to_inches(gx2_u),
        pl,
        gate_w,
        gate_w / 2.0,
        units_to_inches(pillar_u),
    )


def _add_main_gate_and_ramp(
    geom: GeometryModel,
    st: StyleConfig,
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive],
) -> float:
    """Draw front Main Gate (pillars + double-leaf inward swing) and driveway Ramp; return footer Y offset."""
    gate_geom = _select_main_gate_geometry(geom, st)
    if gate_geom is None:
        return 0.0

    gate_room, gx1, gx2, gy, gate_w, leaf_len, pillar = gate_geom
    rx1 = units_to_inches(gate_room.x)
    rx2 = units_to_inches(gate_room.x2)
    mid_x = (gx1 + gx2) / 2.0

    # Gate pillars at jambs
    p_l = max(rx1, gx1 - pillar)
    p_r = min(rx2, gx2 + pillar)
    for px1, px2 in ((p_l, gx1), (gx2, p_r)):
        if px2 - px1 > 0.5:
            out.append(LinePrimitive(px1, gy - pillar, px2, gy - pillar, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px1, gy, px2, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px1, gy - pillar, px1, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px2, gy - pillar, px2, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))

    # Double-leaf inward gate panels + 90-degree swing arcs
    out.append(LinePrimitive(gx1, gy, gx1, gy - leaf_len, stroke=st.main_gate_arc_color, stroke_width=st.door_leaf_width, layer="DOORS"))
    out.append(
        ArcPrimitive(
            center_x=gx1,
            center_y=gy,
            start_x=gx1,
            start_y=gy - leaf_len,
            end_x=mid_x,
            end_y=gy,
            radius=leaf_len,
            sweep_flag=1,
            stroke=st.main_gate_arc_color,
            stroke_width=st.door_arc_width,
            layer="DOORS",
        )
    )
    out.append(LinePrimitive(gx2, gy, gx2, gy - leaf_len, stroke=st.main_gate_arc_color, stroke_width=st.door_leaf_width, layer="DOORS"))
    out.append(
        ArcPrimitive(
            center_x=gx2,
            center_y=gy,
            start_x=gx2,
            start_y=gy - leaf_len,
            end_x=mid_x,
            end_y=gy,
            radius=leaf_len,
            sweep_flag=0,
            stroke=st.main_gate_arc_color,
            stroke_width=st.door_arc_width,
            layer="DOORS",
        )
    )

    ramp_d = 0.0
    if st.show_main_gate_ramp and st.main_gate_ramp_depth_inches > 0:
        ramp_d = st.main_gate_ramp_depth_inches
        ry_end = gy + ramp_d
        # Ramp side kerbs and road base
        out.append(LinePrimitive(gx1, gy, gx1, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(gx2, gy, gx2, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(gx1, ry_end, gx2, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))

        # Subtle ramp slope lines
        step = max(4.0, st.main_gate_ramp_step_inches)
        y_line = gy + step
        while y_line < ry_end - 2.0:
            out.append(LinePrimitive(gx1 + 1.5, y_line, gx2 - 1.5, y_line, stroke=st.main_gate_ramp_color, stroke_width=0.45, dasharray="3,3", layer="EXTRAS"))
            y_line += step

        # Upward slope arrow (road -> porch)
        arr_y1 = ry_end - 4.0
        arr_y2 = gy + 4.0
        out.append(LinePrimitive(mid_x, arr_y1, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x - 3.5, arr_y2 + 6.0, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x + 3.5, arr_y2 + 6.0, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))

        ramp_font = min(8.0, max(5.5, gate_w * 0.07))
        ramp_mid_y = (gy + ry_end) / 2.0 + ramp_font * 0.35
        ramp_lbl_dx = max(11.0, gate_w * 0.20)
        parts = st.main_gate_ramp_label.split(None, 1)
        if len(parts) == 2:
            out.append(TextPrimitive(mid_x - ramp_lbl_dx, ramp_mid_y, parts[0], font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
            out.append(TextPrimitive(mid_x + ramp_lbl_dx, ramp_mid_y, parts[1], font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
        else:
            out.append(TextPrimitive(mid_x - ramp_lbl_dx, ramp_mid_y, st.main_gate_ramp_label, font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
    else:
        # Inward entry arrow when ramp is disabled
        out.append(LinePrimitive(mid_x, gy + 10.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x - 3.5, gy - 2.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x + 3.5, gy - 2.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))

    gate_font = min(9.5, max(6.5, gate_w * 0.08))
    label_y = gy + ramp_d + 13.0
    out.append(
        TextPrimitive(
            mid_x,
            label_y,
            st.main_gate_label,
            font_size=gate_font,
            fill=st.label_color,
            bold=True,
            layer="LABELS",
        )
    )
    return ramp_d + st.footer_gate_clearance_inches


def build_all_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
    show_tags: bool = True,
) -> SymbolBundle:
    """Assemble complete symbol layers from a finalized GeometryModel."""
    st = style or StyleConfig()
    gate_geom = _select_main_gate_geometry(geom, st)
    gate_room_id = gate_geom[0].id if gate_geom is not None else None
    gate_leaf_len = gate_geom[5] if gate_geom is not None else 0.0
    room_map = {r.id: r for r in geom.layout.rooms}
    return SymbolBundle(
        doors=build_door_symbols(geom.doors, style=st, show_tags=show_tags, room_map=room_map),
        windows=build_window_symbols(geom.windows, style=st, show_tags=show_tags, room_map=room_map),
        stairs=build_staircase_symbols(geom.layout.rooms, geom.layout.staircases, style=st),
        dimensions=build_dimension_lines(geom, style=st),
        labels=build_room_labels(
            geom.layout.rooms,
            style=st,
            gate_room_id=gate_room_id,
            gate_leaf_len=gate_leaf_len,
            doors=geom.doors,
            windows=geom.windows,
        ),
        extras=build_extra_cad_symbols(geom, style=st),
    )
