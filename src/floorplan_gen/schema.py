"""Pydantic schemas for the integer half-inch 2D floor plan model."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class RoomCategory(str, Enum):
    ENCLOSED = "enclosed"
    OPEN = "open"
    CIRCULATION = "circulation"


class RoomType(str, Enum):
    BEDROOM = "bedroom"
    PORCH = "porch"
    KITCHEN = "kitchen"
    LIVING_ROOM = "living_room"
    DINING_ROOM = "dining_room"
    STORE = "store"
    TOILET = "toilet"
    PUJA = "puja"
    OTS = "ots"
    LOBBY = "lobby"
    STAIRCASE = "staircase"


class ZoneName(str, Enum):
    FRONT = "front"
    CENTRAL = "central"
    REAR = "rear"
    PRIVATE = "private"
    PUBLIC = "public"
    SERVICE = "service"


class PlotSide(str, Enum):
    FRONT = "front"
    REAR = "rear"
    LEFT = "left"
    RIGHT = "right"


class RelationshipType(str, Enum):
    DOOR_CONNECTION = "DOOR_CONNECTION"
    OPEN_ARCH_CONNECTION = "OPEN_ARCH_CONNECTION"
    ADJACENCY = "ADJACENCY"
    WINDOW_CONNECTION = "WINDOW_CONNECTION"
    VENTILATION_CONNECTION = "VENTILATION_CONNECTION"


WALKABLE_RELATIONSHIPS: frozenset[RelationshipType] = frozenset({
    RelationshipType.DOOR_CONNECTION,
    RelationshipType.OPEN_ARCH_CONNECTION,
})


class WallKind(str, Enum):
    EXTERNAL = "external"
    INTERNAL = "internal"
    SHARED = "shared"
    OPEN_THRESHOLD = "open_threshold"


def _require_int(v: Any, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"{name} must be an integer (half-inch units), got {type(v).__name__}")
    return v


class RoomRuleConfig(BaseModel):
    category: RoomCategory
    minimum_width: int = Field(gt=0)
    minimum_length: int = Field(gt=0)
    max_dimension: int | None = Field(default=None, gt=0)
    max_width_plot_ratio: float | None = Field(default=None, gt=0.0, le=1.0)
    preferred_aspect_ratio_max: float = Field(default=2.5, gt=1.0)
    requires_access: bool = True
    requires_natural_light: bool = False
    requires_ventilation: bool = False
    provides_ventilation: bool = False
    is_open_to_sky: bool = False
    preferred_zones: list[ZoneName] = Field(default_factory=list)
    mandatory_zones: list[ZoneName] = Field(default_factory=list)
    door_width: int = Field(default=72, ge=0)
    window_width: int = Field(default=0, ge=0)
    label_prefix: str = ""


class RoomAliasRule(BaseModel):
    alias: str
    room_type: RoomType
    label: str


class AttachmentRule(BaseModel):
    parent_priority: list[RoomType]
    relationship: RelationshipType = RelationshipType.DOOR_CONNECTION
    mandatory: bool = True


class RelationshipTemplatesConfig(BaseModel):
    entrance_types: list[RoomType] = Field(default_factory=lambda: [RoomType.PORCH])
    reception_types: list[RoomType] = Field(default_factory=list)
    hub_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.LOBBY, RoomType.LIVING_ROOM, RoomType.DINING_ROOM]
    )
    lobby_door_hub_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.LIVING_ROOM, RoomType.DINING_ROOM]
    )
    primary_hub_labels: list[str] = Field(
        default_factory=lambda: ["LOBBY", "LIVING ROOM"]
    )
    non_adjacent_same_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.TOILET,
            RoomType.PUJA,
            RoomType.KITCHEN,
            RoomType.STORE,
        ]
    )
    non_adjacent_pairs: list[tuple[RoomType, RoomType]] = Field(
        default_factory=lambda: [(RoomType.PUJA, RoomType.TOILET), (RoomType.OTS, RoomType.PORCH)]
    )
    wall_partner_rules: dict[RoomType, RoomType] = Field(
        default_factory=lambda: {RoomType.TOILET: RoomType.BEDROOM}
    )
    attachments: dict[RoomType, AttachmentRule] = Field(default_factory=dict)
    open_arch_child_parent_pairs: list[tuple[RoomType, RoomType]] = Field(
        default_factory=lambda: [(RoomType.KITCHEN, RoomType.DINING_ROOM)]
    )
    ventilation_pairs: list[tuple[RoomType, RoomType]] = Field(default_factory=list)


class ZonesConfig(BaseModel):
    rear_band: tuple[float, float] = (0.0, 0.42)
    central_band: tuple[float, float] = (0.25, 0.78)
    front_band: tuple[float, float] = (0.60, 1.0)
    private_band: tuple[float, float] = (0.0, 0.55)
    public_band: tuple[float, float] = (0.35, 1.0)
    service_band: tuple[float, float] = (0.15, 0.80)


class DoorTagRule(BaseModel):
    max_width: int | None = None
    tag: str


class OpeningsConfig(BaseModel):
    main_door_width: int = 84
    room_door_width: int = 72
    service_door_width: int = 60
    arch_opening_width: int = 120
    door_jamb_margin: int = 6
    min_opening_span: int = 24
    window_width: int = 96
    kitchen_window_width: int = 72
    ventilator_width: int = 48
    window_height: int = 48
    ventilator_height: int = 24
    window_margin_threshold: int = 36
    window_margin: int = 12
    offset_step: int = 6
    arch_tag: str = "O"
    door_tags: list[DoorTagRule] = Field(
        default_factory=lambda: [
            DoorTagRule(max_width=60, tag="D3"),
            DoorTagRule(max_width=66, tag="D2"),
            DoorTagRule(max_width=None, tag="D1"),
        ]
    )
    ventilator_room_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.TOILET]
    )
    kitchen_window_tag: str = "KW"
    default_window_tag: str = "W"
    ventilator_tag: str = "V"
    enforce_window_constraints: bool = False


class SolverWeightsConfig(BaseModel):
    rotation_penalty: int = 20
    flex_target_deviation: int = 4
    auto_target_deviation: int = 2
    zone_miss_penalty: int = 1200
    preferred_rel_penalty: int = 80
    space_fill_reward: int = 24
    secondary_space_fill_reward: int = 18
    ots_space_fill_reward: int = 12
    zone_anchor_weight: int = 2
    flush_edge_reward: int = 18
    rear_edge_fill_weight: int = 18
    front_edge_fill_weight: int = 14
    left_edge_fill_weight: int = 8
    right_edge_fill_weight: int = 8
    ventilation_miss_penalty: int = 1200
    center_hub_weight: int = 3
    same_type_touch_penalty: int = 5000
    non_adjacent_pair_penalty: int = 2800
    wall_partner_miss_penalty: int = 9000
    sibling_area_balance_weight: int = 12
    over_cap_penalty: int = 8
    avoid_front_edge_penalty: int = 1800
    comfort_dimension_penalty: int = 900


class SolverConfig(BaseModel):
    timeout_seconds: float = 10.0
    num_search_workers: int = 1
    random_seed: int = 42
    usable_area_factor: float = 0.85
    area_scale_min: float = 0.65
    area_scale_max: float = 1.35
    snap_units: int = 6
    min_adjacency_overlap_units: int = 24
    min_entrance_overlap_units: int = 84
    min_habitable_door_overlap_units: int = 78
    min_ventilation_overlap_units: int = 24
    min_non_adjacent_gap_units: int = 144
    full_width_split_min_plot_width: int = 672
    bedroom_off_front_min_plot_length: int = 720
    fill_reward_target_multiplier: float = 1.35
    min_comfort_dimension_units: int = 84
    large_plot_comfort_min_area: int = 650000
    large_plot_comfort_dimension_units: int = 96
    outer_edge_sliver_relax_units: int = 72
    min_perimeter_wing_width_units: int = 48
    staircase_max_width: int = 264
    staircase_max_length: int = 288
    trap_aspect_ratio_max: float = 4.0
    min_aspect_ratio_floor: float = 2.0
    void_shaping_max_passes: int = 4
    enable_void_shaping: bool = True
    min_extension_width_units: int = 72
    shape_flexible_room_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.LOBBY,
            RoomType.LIVING_ROOM,
            RoomType.PORCH,
        ]
    )
    wing_host_priority_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.PORCH,
            RoomType.LOBBY,
            RoomType.LIVING_ROOM,
        ]
    )
    open_stair_threshold_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.PORCH,
            RoomType.LOBBY,
            RoomType.LIVING_ROOM,
        ]
    )
    front_open_room_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.PORCH]
    )
    front_anchored_room_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.PORCH, RoomType.LOBBY, RoomType.LIVING_ROOM]
    )
    avoid_front_edge_room_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.TOILET, RoomType.STORE, RoomType.BEDROOM, RoomType.OTS]
    )
    min_comfort_dimension_room_types: list[RoomType] = Field(
        default_factory=lambda: [RoomType.TOILET, RoomType.PUJA, RoomType.OTS]
    )
    expandable_room_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.LOBBY,
            RoomType.LIVING_ROOM,
            RoomType.DINING_ROOM,
            RoomType.BEDROOM,
            RoomType.PORCH,
        ]
    )
    secondary_expandable_room_types: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.KITCHEN,
            RoomType.TOILET,
            RoomType.STORE,
            RoomType.PUJA,
        ]
    )
    default_proportional_sizes: dict[RoomType, tuple[int, int]] = Field(default_factory=dict)
    weights: SolverWeightsConfig = Field(default_factory=SolverWeightsConfig)


class StyleConfig(BaseModel):
    paper_color: str = "#FFFFFF"
    wall_fill_color: str = "#000000"
    wall_stroke_color: str = "#000000"
    wall_stroke_width: float = 1.25
    dashed_wall_color: str = "#444444"
    dashed_wall_width: float = 0.9
    dashed_wall_pattern: str = "5,4"
    door_color: str = "#7A2E28"
    door_leaf_width: float = 1.0
    door_arc_width: float = 0.65
    arch_color: str = "#B22222"
    arch_dasharray: str = "4,3"
    window_color: str = "#1B3B8C"
    window_jamb_color: str = "#000000"
    window_stroke_width: float = 0.8
    stair_stroke_color: str = "#000000"
    stair_arrow_color: str = "#222222"
    ots_cross_color: str = "#CCCCCC"
    ots_cross_width: float = 0.45
    dim_color: str = "#5C3A2E"
    dim_text_color: str = "#5C1916"
    label_color: str = "#000000"
    tag_color: str = "#333333"
    font_family: str = "Liberation Serif, DejaVu Serif, Times New Roman, serif"
    padding_factor: float = 0.16
    min_padding_inches: float = 48.0
    max_padding_inches: float = 120.0
    scale_px_per_inch: float = 1.8
    dim_offset_factor: float = 0.06
    dim_offset_min: float = 18.0
    dim_offset_max: float = 40.0
    dim_tick_inches: float = 4.0
    stair_tread_units: int = 20
    narrow_stair_threshold_inches: float = 66.0
    stair_up_label: str = "UP"
    stair_font_size: float = 7.0
    tag_font_size: float = 6.5
    base_font_min: float = 5.5
    base_font_max: float = 11.5
    title_font_min: float = 11.0
    title_font_max: float = 18.0
    footer_font_min: float = 8.5
    footer_font_max: float = 13.0
    area_footer_template: str = "AREA = {area_sqft:.0f} SQFT  ({floor})"
    dxf_layer_colors: dict[str, int] = Field(
        default_factory=lambda: {
            "WALLS": 7,
            "DOORS": 1,
            "WINDOWS": 5,
            "STAIRS": 7,
            "DIMENSIONS": 3,
            "LABELS": 7,
            "EXTRAS": 8,
            "SYMBOLS": 7,
        }
    )
    png_scale: float = 2.0
    show_main_gate: bool = True
    main_gate_room_priority: list[RoomType] = Field(
        default_factory=lambda: [
            RoomType.PORCH,
            RoomType.LOBBY,
            RoomType.LIVING_ROOM,
        ]
    )
    main_gate_max_width_inches: float = 120.0
    main_gate_min_width_inches: float = 48.0
    main_gate_pillar_inches: float = 9.0
    main_gate_color: str = "#000000"
    main_gate_arc_color: str = "#7A2E28"
    main_gate_label: str = "MAIN GATE"
    show_main_gate_ramp: bool = True
    main_gate_ramp_depth_inches: float = 42.0
    main_gate_ramp_step_inches: float = 8.0
    main_gate_ramp_color: str = "#666666"
    main_gate_ramp_label: str = "RAMP UP"
    footer_base_offset_inches: float = 24.0
    footer_gate_clearance_inches: float = 28.0


class RoomRequirement(BaseModel):
    id: str
    type: RoomType
    label: str | None = None
    target_width: int | None = Field(default=None, gt=0)
    target_length: int | None = Field(default=None, gt=0)
    min_width: int | None = Field(default=None, gt=0)
    min_length: int | None = Field(default=None, gt=0)
    preferred_zones: list[ZoneName] = Field(default_factory=list)
    mandatory_zones: list[ZoneName] = Field(default_factory=list)
    allow_dimension_flex: bool = False
    allow_rotation: bool = True
    attached_to: str | None = None

    @field_validator("target_width", "target_length", "min_width", "min_length", mode="before")
    @classmethod
    def _check_int_dims(cls, v: Any, info) -> int | None:
        if v is None:
            return None
        return _require_int(v, info.field_name)


class RelationshipRule(BaseModel):
    source: str
    target: str
    relationship: RelationshipType
    mandatory: bool = True
    min_opening_width: int | None = Field(default=None, gt=0)


class PlotSpec(BaseModel):
    id: str = "custom"
    width: int = Field(gt=0)
    length: int = Field(gt=0)
    open_sides: list[PlotSide] = Field(default_factory=lambda: [PlotSide.FRONT])
    floor: str = "ground floor"
    external_wall_thickness: int = Field(default=18, ge=0)
    internal_wall_thickness: int = Field(default=9, ge=0)
    rooms: list[RoomRequirement]
    relationships: list[RelationshipRule] = Field(default_factory=list)
    title: str | None = None

    @field_validator("width", "length", "external_wall_thickness", "internal_wall_thickness", mode="before")
    @classmethod
    def _check_int_plot(cls, v: Any, info) -> int:
        return _require_int(v, info.field_name)

    @model_validator(mode="after")
    def _unique_room_ids(self) -> "PlotSpec":
        ids = [r.id for r in self.rooms]
        if len(ids) != len(set(ids)):
            raise ValueError("Room IDs in PlotSpec must be unique.")
        return self


class RoomRect(BaseModel):
    """Axis-aligned clear-internal sub-rectangle in half-inch integer units."""

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    length: int = Field(gt=0)

    @field_validator("x", "y", "width", "length", mode="before")
    @classmethod
    def _check_int_rect_coords(cls, v: Any, info) -> int:
        return _require_int(v, info.field_name)

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.length


class SolvedRoom(BaseModel):
    """Authoritative clear-internal room placement in half-inch integer units."""

    id: str
    type: RoomType
    category: RoomCategory
    label: str
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    length: int = Field(gt=0)
    rects: list[RoomRect] = Field(default_factory=list)
    dimension_type: Literal["clear_internal"] = "clear_internal"
    zones: list[ZoneName] = Field(default_factory=list)
    wall_ids: list[str] = Field(default_factory=list)
    door_ids: list[str] = Field(default_factory=list)
    window_ids: list[str] = Field(default_factory=list)

    @field_validator("x", "y", "width", "length", mode="before")
    @classmethod
    def _check_int_coords(cls, v: Any, info) -> int:
        return _require_int(v, info.field_name)

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.length

    @property
    def all_rects(self) -> list[RoomRect]:
        """Return all polygon component rectangles (defaults to primary core rect)."""
        return self.rects if self.rects else [RoomRect(x=self.x, y=self.y, width=self.width, length=self.length)]


class WallSegment(BaseModel):
    id: str
    kind: WallKind
    orientation: Literal["horizontal", "vertical"]
    x1: int
    y1: int
    x2: int
    y2: int
    thickness: int = Field(ge=0)
    room_ids: list[str] = Field(default_factory=list)
    exterior_side: PlotSide | None = None
    is_dashed: bool = False

    @field_validator("x1", "y1", "x2", "y2", "thickness", mode="before")
    @classmethod
    def _check_int_wall(cls, v: Any, info) -> int:
        return _require_int(v, info.field_name)


class DoorOpening(BaseModel):
    id: str
    tag: str = "D"
    wall_id: str
    width: int = Field(gt=0)
    position_along_wall: int = Field(ge=0)
    x1: int
    y1: int
    x2: int
    y2: int
    opening_direction: Literal["north", "south", "east", "west"]
    hinge_at_end: bool = False
    swing_direction: Literal["clockwise", "counterclockwise"] = "clockwise"
    connected_rooms: tuple[str, str]
    is_arch: bool = False
    is_double_leaf: bool = False


class WindowOpening(BaseModel):
    id: str
    tag: str = "W"
    wall_id: str
    width: int = Field(gt=0)
    height: int = Field(default=48, gt=0)
    position_along_wall: int = Field(ge=0)
    x1: int
    y1: int
    x2: int
    y2: int
    room_id: str
    exterior_or_ots: str
    is_ventilator: bool = False


class StaircaseSpec(BaseModel):
    room_id: str
    style: Literal["u_shape", "l_shape", "straight"] = "u_shape"
    tread_units: int = 20
    flight_width_units: int = 72
    up_direction: Literal["north", "south", "east", "west"] = "north"


class SolvedLayout(BaseModel):
    plot_width: int = Field(gt=0)
    plot_length: int = Field(gt=0)
    external_wall_thickness: int = Field(ge=0)
    internal_wall_thickness: int = Field(ge=0)
    open_sides: list[PlotSide] = Field(default_factory=lambda: [PlotSide.FRONT])
    floor: str = "ground floor"
    title: str | None = None
    rooms: list[SolvedRoom]
    relationships: list[RelationshipRule] = Field(default_factory=list)
    staircases: list[StaircaseSpec] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class GeometryModel(BaseModel):
    """Complete authoritative integer geometry model passed to Symbols/Renderer."""

    layout: SolvedLayout
    walls: list[WallSegment]
    doors: list[DoorOpening]
    windows: list[WindowOpening]
    plot_bounds: tuple[int, int, int, int]
    unplaced_door_connections: list[tuple[str, str]] = Field(default_factory=list)
    unplaced_required_windows: list[str] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    room_ids: list[str] = Field(default_factory=list)


class ValidationReport(BaseModel):
    issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def add_error(self, code: str, message: str, room_ids: list[str] | None = None) -> None:
        self.issues.append(
            ValidationIssue(
                severity="error",
                code=code,
                message=message,
                room_ids=room_ids or [],
            )
        )

    def add_warning(self, code: str, message: str, room_ids: list[str] | None = None) -> None:
        self.issues.append(
            ValidationIssue(
                severity="warning",
                code=code,
                message=message,
                room_ids=room_ids or [],
            )
        )
