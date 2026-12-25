from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import RESOURCE_ROOT
from app.dependencies import require_session
from app.services.state_service import AMBIENCE_TRACKS

AUDIO_DIR = RESOURCE_ROOT / "static" / "audio"
# The first one found is used.
EXTENSIONS = ("ogg", "mp3")

router = APIRouter(
    prefix="/api/ambience", tags=["ambience"], dependencies=[Depends(require_session)]
)


@router.get("")
def list_tracks() -> dict[str, str]:
    """Addresses of the sounds the player has added, by ambience. Often none."""
    return {
        track: f"/static/audio/{track}.{extension}"
        for track in sorted(AMBIENCE_TRACKS)
        for extension in reversed(EXTENSIONS)
        if (AUDIO_DIR / f"{track}.{extension}").is_file()
    }
