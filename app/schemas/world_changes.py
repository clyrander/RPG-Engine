"""What the Dungeon Master may report about the world.

Anything that cannot be read is left out by itself, so a bad entry never costs the turn
its other changes.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, get_args

from pydantic import BeforeValidator, Field, ValidationError

from app.schemas.common import LlmModel, Name
from app.schemas.world import Coordinate
from app.services.hexgrid import Direction
from app.services.world_generator import PlaceKind

# More than this in one reply is noise.
MAX_NEW_LANDMARKS = 3
MAX_STEPS = 40
MAX_LANDMARK_DISTANCE = 12
MAX_NOTE_LENGTH = 300
# 30 days.
MAX_HOURS = 720

_DIRECTION_WORDS = {"north": "N", "east": "E", "south": "S", "west": "W"}


def _known_direction(value: Any) -> Any:
    """Accept ne, North-East and northeast as NE. Anything else is no direction."""
    if not isinstance(value, str):
        return None
    text = "".join(char for char in value.casefold() if char.isalpha())
    for word, letter in _DIRECTION_WORDS.items():
        text = text.replace(word, letter)
    text = text.upper()
    return text if text in get_args(Direction) else None


def _known_kind(value: Any) -> Any:
    text = value.strip().lower() if isinstance(value, str) else ""
    text = {"harbour": "harbor", "port": "harbor", "city": "town", "ruins": "ruin"}.get(text, text)
    return text if text in get_args(PlaceKind) else "other"


def _whole(limit: int) -> BeforeValidator:
    """Round and limit any number. What is not a number is left for pydantic to refuse."""

    def convert(value: Any) -> Any:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return value
        if isinstance(value, bool) or math.isnan(number):
            return None
        return round(max(0, min(number, limit)))

    return BeforeValidator(convert)


def _shortened(value: Any) -> Any:
    return " ".join(value.split())[:MAX_NOTE_LENGTH].strip() if isinstance(value, str) else ""


KnownDirection = Annotated[Direction | None, BeforeValidator(_known_direction)]


class Travel(LlmModel):
    """Where the party goes: a known place, a direction and a distance, or a hex."""

    to: Name | None = None
    direction: KnownDirection = None
    distance: Annotated[int, _whole(MAX_STEPS), Field(ge=0)] = 1
    q: Coordinate | None = None
    r: Coordinate | None = None
    boat: bool = False

    @property
    def has_hex(self) -> bool:
        return self.q is not None and self.r is not None


class NewLandmark(LlmModel):
    name: Name
    kind: Annotated[PlaceKind, BeforeValidator(_known_kind)] = "other"
    # From the party. Without a direction, the place is where the party is.
    direction: KnownDirection = None
    distance: Annotated[int, _whole(MAX_LANDMARK_DISTANCE), Field(ge=0)] = 1
    note: Annotated[str, BeforeValidator(_shortened)] = ""


def _readable_travel(value: Any) -> Travel | None:
    if isinstance(value, str):
        value = {"to": value}
    try:
        travel = Travel.model_validate(value)
    except ValidationError:
        return None
    return travel if travel.to or travel.direction or travel.has_hex else None


def _readable_landmarks(value: Any) -> list[NewLandmark]:
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            item = {"name": item}
        try:
            found.append(NewLandmark.model_validate(item))
        except ValidationError:
            continue
        if len(found) == MAX_NEW_LANDMARKS:
            break
    return found


def _readable_hours(value: Any) -> float | None:
    try:
        hours = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, bool) or not math.isfinite(hours) or hours < 0:
        return None
    return min(hours, MAX_HOURS)


TravelChange = Annotated[Travel | None, BeforeValidator(_readable_travel)]
NewLandmarks = Annotated[list[NewLandmark], BeforeValidator(_readable_landmarks)]
HoursPassed = Annotated[float | None, BeforeValidator(_readable_hours)]
