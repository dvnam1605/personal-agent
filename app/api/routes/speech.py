"""Speech-to-text endpoint for the web composer's microphone."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from pydantic import BaseModel

from app.api.dependencies import get_current_user_id
from app.domain.errors import ValidationError
from app.services.speech import SpeechTranscriber, Transcript, get_shared_transcriber

router = APIRouter(prefix="/speech", tags=["speech"])


class SpeechStatus(BaseModel):
    """Whether the server can transcribe, so the app knows to show the microphone."""

    available: bool


@router.get("/status", response_model=SpeechStatus)
async def speech_status(
    _user_id: str = Depends(get_current_user_id),
    transcriber: SpeechTranscriber = Depends(get_shared_transcriber),  # noqa: B008
) -> SpeechStatus:
    """Whether voice input is available on this server."""
    return SpeechStatus(available=transcriber.available)


@router.post("/warm-up", status_code=status.HTTP_202_ACCEPTED)
async def warm_up(
    background: BackgroundTasks,
    _user_id: str = Depends(get_current_user_id),
    transcriber: SpeechTranscriber = Depends(get_shared_transcriber),  # noqa: B008
) -> None:
    """The user started talking: load the models meanwhile."""
    background.add_task(transcriber.warm_up)


@router.post("/transcribe", response_model=Transcript)
async def transcribe(
    request: Request,
    _user_id: str = Depends(get_current_user_id),
    transcriber: SpeechTranscriber = Depends(get_shared_transcriber),  # noqa: B008
) -> Transcript:
    """Transcribe the recording sent as the raw request body; nothing is stored.

    The text goes back to the composer for the user to check; it is not run as a request.
    """
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > transcriber.max_bytes:
            raise ValidationError("Đoạn ghi âm quá lớn.")
    return await transcriber.transcribe(bytes(data))
