"""Domain errors. Services raise these; main.py maps them to HTTP responses."""

from __future__ import annotations


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.headers = headers


class NotAuthenticated(AppError):
    status_code = 401
    code = "not_authenticated"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class TurnInProgress(Conflict):
    code = "turn_in_progress"


class ImageInProgress(Conflict):
    code = "image_in_progress"


class EditsWouldBeLost(Conflict):
    """Undoing a turn needs the player's consent to discard their own edits."""

    code = "edits_would_be_lost"


class MatureNotConfirmed(Conflict):
    """A shared file asks for mature content, which only the player can agree to."""

    code = "mature_not_confirmed"


class InvalidBlueprint(AppError):
    status_code = 422
    code = "invalid_blueprint"


class PayloadTooLarge(AppError):
    status_code = 413
    code = "payload_too_large"


class InvalidArchive(AppError):
    status_code = 422
    code = "invalid_archive"


class InvalidCharacter(AppError):
    status_code = 422
    code = "invalid_character"


class InvalidImage(AppError):
    status_code = 422
    code = "invalid_image"


class TooManyAttempts(AppError):
    status_code = 429
    code = "too_many_attempts"


class LlmError(AppError):
    status_code = 502
    code = "llm_error"


class ImageError(AppError):
    status_code = 502
    code = "image_error"


class CampaignUnavailable(AppError):
    status_code = 503
    code = "campaign_unavailable"


class MigrationError(Exception):
    """A database could not be brought to the version this app supports."""
