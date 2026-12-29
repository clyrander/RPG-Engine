from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

from app.schemas.scene_image import SceneFilename

ImageType = Literal["scene", "portrait"]
ImageFilter = Literal["all", "scene", "portrait", "unused"]


class LockedImage(BaseModel):
    """A row of locked_images. Imported databases are untrusted."""

    filename: SceneFilename
    type: ImageType
    client_turn_id: Annotated[str, StringConstraints(max_length=200)] | None = None
    character_id: int | None = None
    class_name: Annotated[str, StringConstraints(max_length=200)] | None = None
    name: Annotated[str, StringConstraints(max_length=200)] = ""
    prompt: Annotated[str, StringConstraints(max_length=10_000)] = ""
    model: Annotated[str, StringConstraints(max_length=200)] | None = None
    created_at: Annotated[str, StringConstraints(max_length=40)]


class GalleryImage(BaseModel):
    slug: str
    campaign_name: str
    type: ImageType
    filename: str
    # The character of a portrait, if known.
    name: str
    prompt: str
    created_at: str
    size: int
    in_use: bool
    locked: bool
    # A locked image that is not in use, whose turn or character is still there.
    can_restore: bool


class DeletedOut(BaseModel):
    deleted: int
