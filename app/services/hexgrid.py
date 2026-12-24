"""Hexes on the world map: distances, directions and areas. Pure calculations.

Hexes are pointy-top with axial coordinates (q, r). East is +q, and +r is southeast.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Literal

Hex = tuple[int, int]
Direction = Literal["N", "NE", "E", "SE", "S", "SW", "W", "NW"]

HEX_MILES = 6
MAX_COORDINATE = 10_000
ROW_HEIGHT = 0.8660254037844386
# The tangent of 22.5 degrees, half of what each of the eight directions covers.
_HALF_DIRECTION = 0.41421356237309503

STEPS: dict[str, Hex] = {
    "NE": (1, -1),
    "E": (1, 0),
    "SE": (0, 1),
    "SW": (-1, 1),
    "W": (-1, 0),
    "NW": (0, -1),
}


def to_plane(place: Hex) -> tuple[float, float]:
    """The middle of a hex, where 1 is the distance between neighbours."""
    return place[0] + place[1] / 2, place[1] * ROW_HEIGHT


def distance(a: Hex, b: Hex) -> int:
    dq, dr = b[0] - a[0], b[1] - a[1]
    return (abs(dq) + abs(dr) + abs(dq + dr)) // 2


def in_bounds(place: Hex) -> bool:
    return max(abs(place[0]), abs(place[1])) <= MAX_COORDINATE


def neighbours(place: Hex) -> list[Hex]:
    return [(place[0] + dq, place[1] + dr) for dq, dr in STEPS.values()]


def in_range(center: Hex, radius: int) -> Iterator[Hex]:
    """Every hex within a distance, always in the same order."""
    for dq in range(-radius, radius + 1):
        for dr in range(max(-radius, -dq - radius), min(radius, -dq + radius) + 1):
            yield center[0] + dq, center[1] + dr


def step(place: Hex, direction: str) -> Hex:
    """The next hex in a direction. No neighbour is straight north or south, so going
    there zigzags by row and stays in the same column."""
    if direction in ("N", "S"):
        direction += "E" if place[1] % 2 == 0 else "W"
    dq, dr = STEPS[direction]
    return place[0] + dq, place[1] + dr


def walk(place: Hex, direction: str, steps: int) -> list[Hex]:
    path = []
    for _ in range(steps):
        place = step(place, direction)
        path.append(place)
    return path


def direction_to(start: Hex, end: Hex) -> str | None:
    """The nearest of the eight directions, or None for the same hex."""
    if start == end:
        return None
    x, y = to_plane((end[0] - start[0], end[1] - start[1]))
    vertical = "" if abs(y) <= abs(x) * _HALF_DIRECTION else "S" if y > 0 else "N"
    horizontal = "" if abs(x) <= abs(y) * _HALF_DIRECTION else "E" if x > 0 else "W"
    return vertical + horizontal
