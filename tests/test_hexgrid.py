from __future__ import annotations

from typing import get_args

import pytest

from app.services import hexgrid


@pytest.mark.parametrize("start", [(0, 0), (5, -3), (-2, 7)])
@pytest.mark.parametrize("direction", get_args(hexgrid.Direction))
def test_directions_lead_where_they_say(start, direction):
    path = hexgrid.walk(start, direction, 6)
    assert hexgrid.direction_to(start, path[-1]) == direction
    assert all(
        hexgrid.distance(a, b) == 1 for a, b in zip([start, *path], path, strict=False)
    )


def test_north_and_back_ends_where_it_began():
    north = hexgrid.walk((0, 0), "N", 4)[-1]
    assert north == (2, -4)
    assert hexgrid.walk(north, "S", 4)[-1] == (0, 0)
    assert hexgrid.direction_to((1, 1), (1, 1)) is None


def test_areas_have_the_right_size():
    for radius in range(5):
        area = set(hexgrid.in_range((4, -9), radius))
        assert len(area) == 1 + 3 * radius * (radius + 1)
        assert all(hexgrid.distance((4, -9), place) <= radius for place in area)
