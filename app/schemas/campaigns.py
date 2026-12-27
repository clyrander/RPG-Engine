from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, computed_field

from app.schemas.character import PartyMemberCreate
from app.schemas.common import MATURE_RATINGS, ContentRating, StrictModel
from app.schemas.world import Seed, StartTerrain

# When a campaign is created. More characters can be added later.
MAX_PARTY = 12

DisplayName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
SystemTag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,62}$")]


class CampaignCreate(StrictModel):
    display_name: DisplayName
    description: Description = ""
    system_tag: SystemTag = "dnd5e"
    content_rating: ContentRating = "general"
    # Whether to make a world, and where in it to start. None lets the app choose.
    world: bool = True
    start_terrain: StartTerrain | None = None
    # From the preview. None lets the app choose here too.
    seed: Seed | None = None
    characters: Annotated[list[PartyMemberCreate], Field(max_length=MAX_PARTY)] = Field(
        default_factory=list
    )


class CampaignUpdate(StrictModel):
    """Partial update; read with exclude_unset, so the defaults are never stored.

    Fields are not nullable, and the slug is immutable, so both are rejected.
    """

    display_name: DisplayName = ""
    description: Description = ""
    system_tag: SystemTag = ""
    content_rating: ContentRating = "general"


class CampaignOut(BaseModel):
    slug: str
    display_name: str
    description: str
    system_tag: str
    content_rating: ContentRating
    created_at: str
    last_played_at: str | None
    available: bool

    @computed_field
    @property
    def mature(self) -> bool:
        return self.content_rating in MATURE_RATINGS


class ImportOut(CampaignOut):
    # The archive had mature content on, which an import never turns on by itself.
    mature_turned_off: bool


class ExportManifest(BaseModel):
    """manifest.json inside an exported zip."""

    format_version: Literal[1] = 1
    slug: Slug
    display_name: DisplayName
    description: Description = ""
    system_tag: SystemTag = "dnd5e"
    # All that older versions of the app know about the rating.
    mature: bool = False
    # Missing in their archives.
    content_rating: ContentRating | None = None
    exported_at: str
    schema_version: int

    @property
    def rating(self) -> ContentRating:
        return self.content_rating or ("explicit" if self.mature else "general")
