"""GET /v1/digest — the morning digest, rendered from the flight recorder."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.api.v1.auth import get_user_role
from app.api.v1.change_details import digest_for_role
from app.digest.builder import build_digest, render_markdown

router = APIRouter()


@router.get("/digest")
async def get_digest(
    request: Request,
    hours: float = Query(default=24.0, gt=0, le=168),
    format: str = Query(default="json", pattern="^(json|markdown)$"),
):
    # A captured change's command is shown only to keys that can decide changes (change_details).
    digest = digest_for_role(await build_digest(hours=hours), get_user_role(request))
    if format == "markdown":
        return {"markdown": render_markdown(digest)}
    return digest
