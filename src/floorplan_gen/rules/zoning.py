"""Configurable building zone mappings for top-left (0, 0) Y-down coordinates."""

from __future__ import annotations

from dataclasses import dataclass

from floorplan_gen.schema import Orientation, ZoneName


@dataclass(frozen=True)
class ZoneConfig:
    """Normalized [0.0, 1.0] fractional Y-bands along the plot depth.

    In top-left (0, 0) Y-down convention:
      - Rear zone sits near Y = 0 (top of drawing)
      - Central zone sits in the middle
      - Front zone (entrance/porch) sits near Y = plot_length (bottom of drawing)
    """

    rear_band: tuple[float, float] = (0.0, 0.42)
    central_band: tuple[float, float] = (0.25, 0.78)
    front_band: tuple[float, float] = (0.60, 1.0)
    private_band: tuple[float, float] = (0.0, 0.55)
    public_band: tuple[float, float] = (0.35, 1.0)
    service_band: tuple[float, float] = (0.15, 0.80)


def evaluate_zone_bounds(
    zone: ZoneName,
    plot_length: int,
    config: ZoneConfig | None = None,
    orientation: Orientation | None = None,
) -> tuple[int, int]:
    """Return inclusive (min_y, max_y) in integer half-inch units for a zone."""
    cfg = config or ZoneConfig()
    band_map = {
        ZoneName.REAR: cfg.rear_band,
        ZoneName.CENTRAL: cfg.central_band,
        ZoneName.FRONT: cfg.front_band,
        ZoneName.PRIVATE: cfg.private_band,
        ZoneName.PUBLIC: cfg.public_band,
        ZoneName.SERVICE: cfg.service_band,
    }
    low_f, high_f = band_map[zone]
    return int(round(low_f * plot_length)), int(round(high_f * plot_length))
