"""The Dungeon Master's secret notebook: as stored, as planned and as updated by a reply.

Nothing here may reach the player. Never add it to a response model.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from app.schemas.common import LlmModel

MIN_STEPS = 3
MAX_STEPS = 6


def _shortened(limit: int) -> BeforeValidator:
    """Cut long texts instead of refusing them, as LLMs count badly."""

    def shorten(value: Any) -> Any:
        return " ".join(value.split())[:limit].strip() if isinstance(value, str) else value

    return BeforeValidator(shorten)


def _list_of(item: Any, limit: int) -> Any:
    """A list that leaves out what cannot be read, so it costs nothing else."""
    adapter = TypeAdapter(item)

    def only_valid(value: Any) -> list[Any]:
        found = []
        for entry in value if isinstance(value, list) else []:
            try:
                found.append(adapter.validate_python(entry))
            except ValidationError:
                continue
        return found[:limit]

    return Annotated[list[item], BeforeValidator(only_valid)]


def _optional(item: Any) -> Any:
    """One value, or None if it cannot be read."""
    adapter = TypeAdapter(item)

    def valid_or_none(value: Any) -> Any:
        try:
            return adapter.validate_python(value)
        except ValidationError:
            return None

    return Annotated[item | None, BeforeValidator(valid_or_none)]


Title = Annotated[str, _shortened(120), StringConstraints(min_length=1)]
Text = Annotated[str, _shortened(500), StringConstraints(min_length=1)]
Truth = Annotated[str, _shortened(1200), StringConstraints(min_length=1)]
Counter = Annotated[int, Field(ge=0, le=2**53)]
Flag = Annotated[bool, BeforeValidator(lambda value: value is True)]
Pace = Annotated[
    Literal["fast", "normal", "slow"],
    BeforeValidator(lambda value: value if value in ("fast", "normal", "slow") else "normal"),
]

Names = _list_of(Title, 8)
Texts = _list_of(Text, 8)
Steps = _list_of(Text, MAX_STEPS)
Ids = _list_of(Counter, 20)


# --- Stored ------------------------------------------------------------------


class Lead(BaseModel):
    """Something the player may be offered, and how often that has happened."""

    id: Counter
    hook: Text
    offers: Counter = 0
    # Not offered again before this turn.
    rests_until: Counter = 0


class Reveal(BaseModel):
    id: Counter
    text: Text
    known: bool = False


class MainPlot(Lead):
    """What is true behind the story. It has no clock: only the player moves it."""

    truth: Truth
    actors: list[Text]
    reveals: list[Reveal]
    endings: list[Text]
    over: bool = False


class SidePlot(Lead):
    title: Title
    truth: Text
    status: Literal["waiting", "open", "done", "dropped"] = "waiting"


class Threat(BaseModel):
    id: Counter
    title: Title
    goal: Text
    about: list[Title]
    pace: Literal["fast", "normal", "slow"]
    # Visible signs in order. The last one is the event itself.
    steps: list[Text] = Field(min_length=1, max_length=MAX_STEPS)
    done: Counter = 0
    status: Literal["waiting", "active", "stopped", "finished"] = "waiting"
    # What since counts: days of the world, or turns without one.
    unit: Literal["day", "turn"] = "turn"
    since: Counter = 0
    # The latest step may show in the story up to and including this turn.
    sign_until: Counter = 0

    @model_validator(mode="after")
    def _has_a_next_step(self) -> Threat:
        left = len(self.steps) - self.done
        if left < 0 or (left == 0 and self.status in ("waiting", "active")):
            raise ValueError("A threat has no step left")
        return self


class Fact(BaseModel):
    id: Counter
    about: list[Title]
    text: Text
    # From the story before the plan was made, or by the author, so the last to be dropped to
    # make room.
    established: bool = False


class ActProgress(BaseModel):
    """How far the story has come in the acts of the bible, which has their texts."""

    # Counted from 0. After the last act it is the number of acts.
    number: Counter = 0
    # Those of this act, in the author's order.
    milestones: list[Literal["open", "reached", "failed"]] = Field(default_factory=list)
    escalated: bool = False


class Notebook(BaseModel):
    # None until a plan has been made.
    main: MainPlot | None = None
    # None without acts, and until the first turn that follows them; see story_acts.progress().
    act: ActProgress | None = None
    side_plots: list[SidePlot] = Field(default_factory=list)
    threats: list[Threat] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    next_id: Counter = 1
    next_hook_turn: Counter = 0
    # After a failed plan, no new try before this many turns have been played.
    retry_at: Counter = 0


# --- The plan, as written by the LLM -----------------------------------------


class PlannedMain(LlmModel):
    truth: Truth
    hook: Text
    actors: Texts = Field(default_factory=list)
    reveals: Annotated[Texts, Field(min_length=2)]
    endings: Texts = Field(default_factory=list)


class PlannedSidePlot(LlmModel):
    title: Title
    hook: Text
    truth: Text


class PlannedThreat(LlmModel):
    title: Title
    goal: Text
    about: Names = Field(default_factory=list)
    pace: Pace = "normal"
    steps: Annotated[Steps, Field(min_length=MIN_STEPS)]


class NewFact(LlmModel):
    about: Names = Field(default_factory=list)
    text: Text


class StoryPlan(LlmModel):
    established: _list_of(NewFact, 20) = Field(default_factory=list)
    main: PlannedMain
    side_plots: Annotated[_list_of(PlannedSidePlot, 6), Field(min_length=2)]
    threats: Annotated[_list_of(PlannedThreat, 3), Field(min_length=1)]


# --- Updates in a turn's reply -----------------------------------------------


class SidePlotUpdate(LlmModel):
    id: Counter
    status: Literal["open", "done", "dropped"]


class MilestoneUpdate(LlmModel):
    id: Counter
    status: Literal["reached", "failed"]


class ThreatUpdate(LlmModel):
    change: Literal["setback", "delayed", "hastened", "stopped"]
    reason: Text
    # Replaces the next step, if what the player did makes it impossible.
    next: _optional(Text) = None


class NotebookUpdate(LlmModel):
    """Every field is lenient, so any object can be read."""

    hook_used: Flag = False
    revealed: Ids = Field(default_factory=list)
    main_plot_over: Flag = False
    # As many as an act can have.
    milestones: _list_of(MilestoneUpdate, 12) = Field(default_factory=list)
    escalated: Flag = False
    side_plots: _list_of(SidePlotUpdate, 5) = Field(default_factory=list)
    threat: _optional(ThreatUpdate) = None
    facts: _list_of(NewFact, 3) = Field(default_factory=list)
    remove_facts: Ids = Field(default_factory=list)
    new_side_plot: _optional(PlannedSidePlot) = None
    new_threat: _optional(PlannedThreat) = None
