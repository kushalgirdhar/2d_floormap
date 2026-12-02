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
    KITCHEN = "kitchen"
    DRAWING_ROOM = "drawing_room"
    LIVING_ROOM = "living_room"
    DINING_ROOM = "dining_room"
    STORE = "store"
    TOILET = "toilet"
    BATHROOM = "bathroom"
    PUJA = "puja"
    WARDROBE = "wardrobe"
    OTS = "ots"
    PORCH = "porch"
    VERANDAH = "verandah"
    BALCONY = "balcony"
    UTILITY = "utility"
    LOBBY = "lobby"
    CORRIDOR = "corridor"
    STAIRCASE = "staircase"


class ZoneName(str, Enum):
    FRONT = "front"
    CENTRAL = "central"
    REAR = "rear"
    PRIVATE = "private"
    PUBLIC = "public"
    SERVICE = "service"


class RelationshipType(str, Enum):
    DOOR_CONNECTION = "DOOR_CONNECTION"
    OPEN_ARCH_CONNECTION = "OPEN_ARCH_CONNECTION"
    ADJACENCY = "ADJACENCY"
    WINDOW_CONNECTION = "WINDOW_CONNECTION"
    VENTILATION_CONNECTION = "VENTILATION_CONNECTION"


class WallKind(str, Enum):
    EXTERNAL = "external"
    INTERNAL = "internal"
    SHARED = "shared"
    OPEN_THRESHOLD = "open_threshold"


class Orientation(str, Enum):
    NORTH = "north"
    SOUTH = "south"
    EAST = "east"
    WEST = "west"


def _require_int(v: Any, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"{name} must be an integer (half-inch units), got {type(v).__name__}")
    return v


class RoomRuleConfig(BaseModel):
    category: RoomCategory
    minimum_width: int = Field(gt=0)
    minimum_length: int = Field(gt=0)
    preferred_aspect_ratio_max: float = Field(default=2.5, gt=1.0)
    requires_access: bool = True
    requires_natural_light: bool = False
    requires_ventilation: bool = False
    provides_ventilation: bool = False
    preferred_zones: list[ZoneName] = Field(default_factory=list)
    mandatory_zones: list[ZoneName] = Field(default_factory=list)
    door_width: int = Field(default=72, ge=0)
    window_width: int = Field(default=0, ge=0)
    label_prefix: str = ""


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
    orientation: Orientation | None = None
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
    orientation: Orientation | None = None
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
