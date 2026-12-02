"""Unit tests for the integer half-inch measurement system."""

import pytest

from floorplan_gen.units import (
    UNITS_PER_FOOT,
    UNITS_PER_INCH,
    feet_inches_to_units,
    feet_to_units,
    format_dimension_pair,
    format_imperial,
    inches_to_units,
    parse_dimension_pair,
    parse_imperial,
    units_to_feet_inches,
    units_to_inches,
    units_to_sqft,
)


def test_core_unit_constants():
    assert UNITS_PER_INCH == 2
    assert UNITS_PER_FOOT == 24
    assert feet_to_units(1) == 24
    assert feet_to_units(10) == 240
    assert feet_to_units(25) == 600
    assert feet_to_units(50) == 1200


def test_wall_and_inch_conversions():
    assert inches_to_units(4.5) == 9
    assert inches_to_units(9) == 18
    assert feet_inches_to_units(10, 9) == 258
    assert feet_inches_to_units(10, 10.5) == 261
    with pytest.raises(ValueError):
        inches_to_units(4.25)


def test_parse_imperial_variants():
    assert parse_imperial("25'") == 600
    assert parse_imperial("25'-0\"") == 600
    assert parse_imperial("10'-9\"") == 258
    assert parse_imperial("10'-10½\"") == 261
    assert parse_imperial("10'-10 1/2\"") == 261
    assert parse_imperial("55ft 3in") == 55 * 24 + 6
    assert parse_dimension_pair("25'-0\" x 50'-0\"") == (600, 1200)
    assert parse_dimension_pair("10'-9\"X13'-9\"") == (258, 330)


def test_formatting_and_sqft():
    assert units_to_feet_inches(261) == (10, 10, True)
    assert format_imperial(258) == "10'-9\""
    assert format_imperial(261) == "10'-10½\""
    assert format_imperial(600, compact=True) == "25'"
    assert format_dimension_pair(258, 330) == "10'-9\"X13'-9\""
    assert units_to_inches(9) == 4.5
    assert units_to_sqft(240, 240) == 100.0
