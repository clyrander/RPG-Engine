"""A campaign blueprint: the portable file a campaign is made from.

Hand-written text is never shortened or left out, so everything here is strict. The limits
of the story match those in schemas/notebook.py, which would otherwise cut it.
Files are shared, so keys, server addresses and workflows have no place in them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, model_validator

from app.schemas.campaigns import MAX_PARTY, Description, DisplayName, SystemTag
from app.schemas.character import ClassName, Disposition, PartyMemberCreate, Species
from app.schemas.common import ContentRating, Name, StrictModel
from app.schemas.notebook import MAX_STEPS
from app.schemas.world import Seed, StartTerrain, WorldPreview
from app.services.hexgrid import Direction
from app.services.world_generator import PlaceKind, Terrain

SCHEMA_VERSION = 1
MAX_BYTES = 512 * 1024

# Even a chain of every location, each as far as possible from the one before, stays inside
# the world. No place can therefore be outside it.
MAX_LOCATIONS = 150
MAX_PIN_DISTANCE = 40
MAX_OFFSET = 1_000

LocationType = Literal["continent", "region", "settlement", "poi", "dungeon"]
Stance = Literal["allied", "friendly", "neutral", "rival", "war"]


def _stripped(value: Any) -> Any:
    """As Python does it, which counts more characters as whitespace than pydantic."""
    return value.strip() if isinstance(value, str) else value


def _text(limit: int, *, required: bool = False) -> Any:
    return Annotated[
        str,
        BeforeValidator(_stripped),
        StringConstraints(min_length=1 if required else 0, max_length=limit),
    ]


# May be empty. A reference is the name of something else in the blueprint.
Short = _text(120)
Reference = _text(120)
Tags = _text(500)
Line = _text(500)
Truth = _text(1200)
Prose = _text(1500)
LongProse = _text(4000)
# As an entry in a list.
Entry = _text(500, required=True)
Names = Annotated[list[_text(120, required=True)], Field(max_length=8)]
Entries = Annotated[list[Entry], Field(max_length=12)]


# --- About the file, and how it looks ----------------------------------------


class Metadata(StrictModel):
    title: DisplayName
    author: Short = ""
    summary: Line = ""
    tags: Annotated[list[_text(40, required=True)], Field(max_length=20)] = Field(
        default_factory=list
    )
    language: Annotated[
        str, StringConstraints(max_length=35, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
    ] = "en"


PictureSize = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, pattern=r"^[1-9][0-9]{2,3}[xX][1-9][0-9]{2,3}$"
    ),
]


class StyleProfile(StrictModel):
    """How pictures should look. None leaves the choice to the player's own settings."""

    positive: _text(2000) = ""
    negative: _text(2000) = ""
    rating_tags: bool = False
    checkpoint: _text(200, required=True) | None = None
    scene_size: PictureSize | None = None
    portrait_size: PictureSize | None = None
    steps: Annotated[int, Field(ge=1, le=150)] | None = None
    cfg: Annotated[float, Field(ge=0, le=30, allow_inf_nan=False)] | None = None


class Tone(StrictModel):
    description: Prose = ""
    # What never appears, and what only happens out of sight.
    lines: Entries = Field(default_factory=list)
    veils: Entries = Field(default_factory=list)


# --- The setting -------------------------------------------------------------


class Era(StrictModel):
    era: Name
    text: Prose = ""


class Setting(StrictModel):
    summary: Prose = ""
    history: Annotated[list[Era], Field(max_length=20)] = Field(default_factory=list)
    cosmology: LongProse = ""
    magic: LongProse = ""
    technology: LongProse = ""
    calendar: LongProse = ""


class Offset(StrictModel):
    """Hexes from the start, in the coordinates of hexgrid."""

    q: Annotated[int, Field(ge=-MAX_OFFSET, le=MAX_OFFSET)]
    r: Annotated[int, Field(ge=-MAX_OFFSET, le=MAX_OFFSET)]


class MapPin(StrictModel):
    """Where a location is on the hex map."""

    kind: PlaceKind | None = None
    terrain: Terrain | None = None
    # What the direction is measured from. None means the start.
    from_: Annotated[Reference | None, Field(alias="from")] = None
    direction: Direction | None = None
    distance: Annotated[int, Field(ge=0, le=MAX_PIN_DISTANCE)] | None = None
    # Only for regions.
    radius: Annotated[int, Field(ge=1, le=10)] | None = None
    # An exact place, which comes before the direction. Meant for imported maps.
    at: Offset | None = None


class LocalRumor(StrictModel):
    text: Entry
    truth: Line = ""


class Encounter(StrictModel):
    text: Entry
    weight: Annotated[int, Field(ge=1, le=100)] = 1


class Location(StrictModel):
    name: Name
    type: LocationType = "poi"
    parent: Reference = ""
    description: Prose = ""
    mood: Line = ""
    dangers: Line = ""
    economy: Line = ""
    visual_tags: Tags = ""
    secret: Prose = ""
    known: bool = True
    map: MapPin | None = None
    rumors: Annotated[list[LocalRumor], Field(max_length=12)] = Field(default_factory=list)
    encounters: Annotated[list[Encounter], Field(max_length=20)] = Field(default_factory=list)


# --- Factions and people -----------------------------------------------------


class Faction(StrictModel):
    name: Name
    goal: Line = ""
    public_front: Prose = ""
    hidden_agenda: Prose = ""
    leaders: Names = Field(default_factory=list)
    resources: Line = ""
    influence: Annotated[int, Field(ge=0, le=5)] = 3
    headquarters: Reference = ""


class FactionRelation(StrictModel):
    between: Annotated[list[Name], Field(min_length=2, max_length=2)]
    stance: Stance = "neutral"
    note: Line = ""
    secret: Line = ""


class NpcSecrets(StrictModel):
    motive: Line = ""
    betrayal: Line = ""
    ties: Line = ""


class CastMember(StrictModel):
    name: Name
    role: Short = ""
    age: _text(60) = ""
    # What the player sees at once.
    public: Prose = ""
    appearance: Prose = ""
    visual_tags: Tags = ""
    voice: Line = ""
    location: Reference = ""
    factions: Names = Field(default_factory=list)
    disposition: Disposition = "neutral"
    # Whether the party has met them when the story begins.
    known: bool = False
    secrets: NpcSecrets = Field(default_factory=NpcSecrets)


# --- The story ---------------------------------------------------------------


class MainStory(StrictModel):
    truth: Truth = ""
    hook: Line = ""
    actors: Annotated[list[Entry], Field(max_length=8)] = Field(default_factory=list)
    endings: Annotated[list[Entry], Field(max_length=8)] = Field(default_factory=list)


class Milestone(StrictModel):
    text: Entry
    if_failed: Line = ""


class Escalation(StrictModel):
    trigger: Line = ""
    effect: Line = ""


class Act(StrictModel):
    title: Name
    summary: Prose = ""
    reveals: Entries = Field(default_factory=list)
    milestones: Annotated[list[Milestone], Field(max_length=12)] = Field(default_factory=list)
    escalation: Escalation = Field(default_factory=Escalation)


class ThreatClock(StrictModel):
    title: Name
    goal: Line = ""
    about: Names = Field(default_factory=list)
    pace: Literal["fast", "normal", "slow"] = "slow"
    # Visible signs in order. The last one is the event itself.
    steps: Annotated[list[Entry], Field(max_length=MAX_STEPS)] = Field(default_factory=list)


class SideQuest(StrictModel):
    title: Name
    hook: Line = ""
    truth: Line = ""
    location: Reference = ""
    # Known ones are in the player's list of quests from the start.
    known: bool = False


class Story(StrictModel):
    # None lets the Dungeon Master plan it.
    main: MainStory | None = None
    acts: Annotated[list[Act], Field(max_length=12)] = Field(default_factory=list)
    clocks: Annotated[list[ThreatClock], Field(max_length=12)] = Field(default_factory=list)
    side_quests: Annotated[list[SideQuest], Field(max_length=60)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _without_an_empty_plot(self) -> Story:
        if self.main == MainStory():
            self.main = None
        return self


# --- The players and the start -----------------------------------------------


class ClassLimit(StrictModel):
    mode: Literal["any", "allow", "forbid"] = "any"
    names: Annotated[list[ClassName], Field(max_length=40)] = Field(default_factory=list)


class SpeciesLimit(StrictModel):
    mode: Literal["any", "allow", "forbid"] = "any"
    names: Annotated[list[Species], Field(max_length=40)] = Field(default_factory=list)


class BackstoryTie(StrictModel):
    text: Entry
    # Who it suits, such as "a cleric".
    for_: Annotated[Short, Field(alias="for")] = ""


class Players(StrictModel):
    session_zero: LongProse = ""
    character_guidance: LongProse = ""
    house_rules: LongProse = ""
    classes: ClassLimit = Field(default_factory=ClassLimit)
    species: SpeciesLimit = Field(default_factory=SpeciesLimit)
    starting_hook: Prose = ""
    backstory_ties: Annotated[list[BackstoryTie], Field(max_length=20)] = Field(
        default_factory=list
    )


class Start(StrictModel):
    location: Reference = ""
    world: bool = True
    terrain: StartTerrain | None = None
    seed: Seed | None = None


# --- The whole file ----------------------------------------------------------


def _empty_if_null(value: Any) -> Any:
    return {} if value is None else value


class Blueprint(StrictModel):
    format: Literal["rpg-engine-campaign"]
    schema_version: Literal[1]
    metadata: Metadata
    system_tag: SystemTag = "dnd5e"
    premise: Description = ""
    content_rating: ContentRating = "general"
    style_profile: StyleProfile = Field(default_factory=StyleProfile)
    tone: Tone = Field(default_factory=Tone)
    setting: Setting = Field(default_factory=Setting)
    locations: Annotated[list[Location], Field(max_length=MAX_LOCATIONS)] = Field(
        default_factory=list
    )
    factions: Annotated[list[Faction], Field(max_length=40)] = Field(default_factory=list)
    faction_relations: Annotated[list[FactionRelation], Field(max_length=200)] = Field(
        default_factory=list
    )
    npcs: Annotated[list[CastMember], Field(max_length=150)] = Field(default_factory=list)
    story: Annotated[Story, BeforeValidator(_empty_if_null)] = Field(default_factory=Story)
    players: Players = Field(default_factory=Players)
    start: Start = Field(default_factory=Start)

    @model_validator(mode="before")
    @classmethod
    def _not_from_the_future(cls, value: Any) -> Any:
        """Say so, instead of listing every field this version does not know."""
        version = value.get("schema_version") if isinstance(value, dict) else None
        if isinstance(version, int) and version > SCHEMA_VERSION:
            raise ValueError("This campaign file was made with a newer version of the app")
        return value

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True)


# --- Requests and responses --------------------------------------------------


class Issue(BaseModel):
    # Such as npcs.2.location, as in the errors about invalid fields.
    path: str
    message: str
    # It tells something that the player may not want to know.
    spoiler: bool = False


class BlueprintReview(BaseModel):
    """A valid file may be an unfinished draft. Only errors keep a campaign from being made."""

    blueprint: Blueprint
    errors: list[Issue]
    warnings: list[Issue]


class MapPlace(BaseModel):
    name: str
    kind: PlaceKind
    q: int
    r: int


class BlueprintMap(WorldPreview):
    """The world a blueprint would get, with only the places that the players know."""

    places: list[MapPlace]
    # About where things ended up. They block nothing.
    warnings: list[Issue]


class PresetOut(BaseModel):
    id: str
    title: str
    author: str
    summary: str
    tags: list[str]
    language: str
    content_rating: ContentRating


class BlueprintApply(StrictModel):
    blueprint: Blueprint
    characters: Annotated[list[PartyMemberCreate], Field(max_length=MAX_PARTY)] = Field(
        default_factory=list
    )
    # The player's own word that they are an adult and want this. A file cannot give it.
    confirm_mature: bool = False


# --- Drafting with the LLM ---------------------------------------------------

# In the order they are written, as the later ones build on the earlier.
Section = Literal[
    "metadata",
    "premise",
    "tone",
    "setting",
    "locations",
    "factions",
    "start",
    "faction_relations",
    "npcs",
    "story",
    "players",
]
# The lists where one entry can be written again by itself.
ENTRY_LISTS = (
    "setting.history",
    "locations",
    "factions",
    "faction_relations",
    "npcs",
    "story.acts",
    "story.clocks",
    "story.side_quests",
    "players.backstory_ties",
)
EntryPath = Annotated[
    str,
    StringConstraints(
        pattern=rf"^({'|'.join(name.replace('.', '[.]') for name in ENTRY_LISTS)})[.][0-9]{{1,3}}$"
    ),
]


class DraftMetadata(Metadata):
    title: Short = ""


class DraftBlueprint(Blueprint):
    """One that may not have a name yet, as the name can be drafted too."""

    metadata: DraftMetadata = Field(default_factory=DraftMetadata)


class DraftRequest(StrictModel):
    # The player's idea in their own words.
    pitch: LongProse = ""
    blueprint: DraftBlueprint
    sections: Annotated[list[Section], Field(min_length=1, max_length=11)]
    # generate fills empty sections, expand adds to them and regenerate replaces them.
    mode: Literal["generate", "expand", "regenerate"] = "generate"
    # Such as npcs.2, to replace only that.
    entry: EntryPath | None = None
    confirm_mature: bool = False

    @model_validator(mode="after")
    def _has_one_target(self) -> DraftRequest:
        if len(set(self.sections)) < len(self.sections):
            raise ValueError("Each section can only be listed once")
        if self.entry is not None:
            if self.mode != "regenerate" or self.sections != [self.entry.partition(".")[0]]:
                raise ValueError("An entry can only be regenerated, in its own section")
        return self


class DraftOut(BaseModel):
    # The whole new value of each section that was written, and nothing about the others.
    sections: dict[Section, Any]
