from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from fastapi.responses import FileResponse

from app.db.campaign_db import campaign_db_path
from app.db.connection import open_db
from app.dependencies import AvailableSlug, GlobalConn, RowId, SettingsDep, require_session
from app.schemas.game import (
    CoinChange,
    CoinsOut,
    ItemCreate,
    ItemOut,
    ItemUpdate,
    JournalEntryOut,
    JournalPage,
    NoteRequest,
    RegenerateRequest,
    StateOut,
    TurnEdit,
    TurnOut,
    TurnPage,
    TurnRequest,
    UndoRequest,
)
from app.schemas.memory import SummaryEdit, SummaryOut
from app.schemas.rest import RestRequest
from app.schemas.scene_image import (
    DraftEdit,
    DraftQueue,
    DraftRequest,
    ImageDraft,
    SceneFilename,
)
from app.services import (
    campaign_service,
    image_draft_service,
    log_service,
    memory_service,
    scene_image_service,
    state_service,
    turn_service,
)

router = APIRouter(
    prefix="/api/campaigns/{slug}", tags=["game"], dependencies=[Depends(require_session)]
)


@router.get("/turns")
def list_turns(
    slug: AvailableSlug,
    settings: SettingsDep,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TurnPage:
    return turn_service.list_turns(settings, slug, before=before, limit=limit)


@router.post("/turns")
def play_turn(
    slug: AvailableSlug,
    body: TurnRequest,
    conn: GlobalConn,
    settings: SettingsDep,
    background: BackgroundTasks,
) -> TurnOut:
    """Play a turn and wait for the answer, which can take minutes."""
    turn = turn_service.play_turn(
        conn,
        settings,
        slug,
        client_turn_id=body.client_turn_id,
        text=body.text,
        ooc=body.ooc,
    )
    background.add_task(memory_service.update_summary, settings, slug)
    return turn


@router.post("/rest")
def take_rest(
    slug: AvailableSlug, body: RestRequest, conn: GlobalConn, settings: SettingsDep
) -> TurnOut:
    """Rest as a turn. With narrate it waits for the Dungeon Master's answer."""
    return turn_service.play_rest(conn, settings, slug, body)


@router.patch("/turns/{client_turn_id}")
def edit_turn(
    slug: AvailableSlug,
    client_turn_id: str,
    body: TurnEdit,
    conn: GlobalConn,
    settings: SettingsDep,
) -> TurnOut:
    """Reword the latest answer. Dice and state stay as they are."""
    return turn_service.edit_turn(
        conn, settings, slug, client_turn_id=client_turn_id, texts=body.messages
    )


@router.post("/turns/{client_turn_id}/undo", status_code=204)
def undo_turn(
    slug: AvailableSlug,
    client_turn_id: str,
    body: UndoRequest,
    conn: GlobalConn,
    settings: SettingsDep,
) -> None:
    turn_service.undo_turn(
        conn, settings, slug, client_turn_id=client_turn_id, discard_edits=body.discard_edits
    )


@router.post("/turns/{client_turn_id}/regenerate")
def regenerate_turn(
    slug: AvailableSlug,
    client_turn_id: str,
    body: RegenerateRequest,
    conn: GlobalConn,
    settings: SettingsDep,
) -> TurnOut:
    """Replace the latest turn and wait for the new answer, which can take minutes."""
    return turn_service.regenerate_turn(
        conn,
        settings,
        slug,
        client_turn_id=client_turn_id,
        new_client_turn_id=body.client_turn_id,
        discard_edits=body.discard_edits,
    )


@router.post("/turns/{client_turn_id}/image-draft")
def draft_image(
    slug: AvailableSlug,
    client_turn_id: str,
    conn: GlobalConn,
    settings: SettingsDep,
    body: DraftRequest | None = None,
) -> ImageDraft | None:
    """Write an image prompt for the player to review. Nothing is painted. null if an
    automatic request found no scene brief."""
    body = body or DraftRequest()
    return image_draft_service.create(
        conn,
        settings,
        slug,
        client_turn_id=client_turn_id,
        generalize=body.generalize,
        automatic=body.automatic,
    )


@router.get("/image-drafts")
def list_image_drafts(slug: AvailableSlug, settings: SettingsDep) -> list[ImageDraft]:
    return image_draft_service.list_drafts(settings, slug)


@router.post("/image-drafts/queue", status_code=202)
def queue_image_drafts(
    slug: AvailableSlug,
    body: DraftQueue,
    conn: GlobalConn,
    settings: SettingsDep,
    background: BackgroundTasks,
) -> list[ImageDraft]:
    """Approve drafts and paint them in the background."""
    jobs = image_draft_service.queue(conn, settings, slug, body.client_turn_ids)
    background.add_task(image_draft_service.paint, settings, slug, jobs)
    return jobs


@router.patch("/image-drafts/{client_turn_id}")
def edit_image_draft(
    slug: AvailableSlug,
    client_turn_id: str,
    body: DraftEdit,
    conn: GlobalConn,
    settings: SettingsDep,
) -> ImageDraft:
    return image_draft_service.edit(
        conn, settings, slug, client_turn_id=client_turn_id, changes=body
    )


@router.delete("/image-drafts/{client_turn_id}", status_code=204)
def discard_image_draft(
    slug: AvailableSlug, client_turn_id: str, conn: GlobalConn, settings: SettingsDep
) -> None:
    image_draft_service.discard(conn, settings, slug, client_turn_id=client_turn_id)


@router.get("/scene-images/{filename}")
def get_scene_image(
    slug: AvailableSlug, filename: SceneFilename, settings: SettingsDep
) -> FileResponse:
    path = scene_image_service.find_file(settings, slug, filename)
    # A new picture gets a new name, so the browser never has to ask again.
    return FileResponse(
        path, headers={"Cache-Control": "private, max-age=31536000, immutable"}
    )


@router.get("/state")
def get_state(slug: AvailableSlug, settings: SettingsDep) -> StateOut:
    with open_db(campaign_db_path(settings, slug)) as db:
        return state_service.read_overview(db)


@router.post("/coins")
def change_coins(
    slug: AvailableSlug, body: CoinChange, conn: GlobalConn, settings: SettingsDep
) -> CoinsOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.add_coins(db, body.total_cp)


@router.post("/items", status_code=201)
def create_item(
    slug: AvailableSlug, body: ItemCreate, conn: GlobalConn, settings: SettingsDep
) -> ItemOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.create_item(db, **body.model_dump())


@router.patch("/items/{item_id}")
def update_item(
    slug: AvailableSlug,
    item_id: RowId,
    body: ItemUpdate,
    conn: GlobalConn,
    settings: SettingsDep,
) -> ItemOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.update_item(db, item_id, body.model_dump(exclude_unset=True))


@router.delete("/items/{item_id}", status_code=204)
def delete_item(
    slug: AvailableSlug, item_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        state_service.delete_item(db, item_id)


@router.get("/summary")
def get_summary(slug: AvailableSlug, settings: SettingsDep) -> SummaryOut:
    """What the Dungeon Master remembers of the older story."""
    with open_db(campaign_db_path(settings, slug)) as db:
        return memory_service.read(db)


@router.patch("/summary")
def update_summary(
    slug: AvailableSlug, body: SummaryEdit, conn: GlobalConn, settings: SettingsDep
) -> SummaryOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return memory_service.edit(db, body.text)


@router.get("/journal")
def list_journal(
    slug: AvailableSlug,
    settings: SettingsDep,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> JournalPage:
    with open_db(campaign_db_path(settings, slug)) as db:
        return state_service.list_journal(db, before=before, limit=limit)


@router.post("/journal", status_code=201)
def create_note(
    slug: AvailableSlug, body: NoteRequest, conn: GlobalConn, settings: SettingsDep
) -> JournalEntryOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.create_note(db, body.text)


@router.patch("/journal/{entry_id}")
def update_note(
    slug: AvailableSlug,
    entry_id: RowId,
    body: NoteRequest,
    conn: GlobalConn,
    settings: SettingsDep,
) -> JournalEntryOut:
    with campaign_service.editing(conn, settings, slug) as db:
        return state_service.update_note(db, entry_id, body.text)


@router.delete("/journal/{entry_id}", status_code=204)
def delete_note(
    slug: AvailableSlug, entry_id: RowId, conn: GlobalConn, settings: SettingsDep
) -> None:
    with campaign_service.editing(conn, settings, slug) as db:
        state_service.delete_note(db, entry_id)


@router.get("/log")
def download_log(
    slug: AvailableSlug,
    conn: GlobalConn,
    settings: SettingsDep,
    log_format: Annotated[Literal["md", "json"], Query(alias="format")] = "md",
) -> Response:
    campaign = campaign_service.require_campaign(conn, slug)
    if log_format == "json":
        content = log_service.json_log(settings, campaign)
        media_type = "application/json"
    else:
        content = log_service.markdown_log(settings, campaign)
        media_type = "text/markdown"
    filename = f"{slug}_log_{datetime.now(UTC):%Y%m%d}.{log_format}"
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
