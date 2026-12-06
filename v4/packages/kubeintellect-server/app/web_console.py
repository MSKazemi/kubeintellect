"""Serve the built web console under /ui.

The files hold no data and need no key: every figure on a page comes from the authenticated `/v1`
API on this same origin. Nothing is mounted unless `WEB_CONSOLE_ENABLED` is on.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from starlette.responses import (
    FileResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)

from app.utils.logger import get_logger

logger = get_logger(__name__)

DIST_DIR = Path(__file__).resolve().parent / "web_dist"
PREFIX = "/ui"
SECURITY_HEADERS = {
    # Cluster output and model answers end up on these pages. Nothing on them may load, run or
    # send anything anywhere but this server.
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_FOREVER = "public, max-age=31536000, immutable"  # build assets carry a content hash in the name


def is_console_asset(method: str, path: str) -> bool:
    """A read of the console's own files, as opposed to an API call."""
    return method in ("GET", "HEAD") and (
        path == PREFIX or path.startswith(f"{PREFIX}/")
    )


def mount_console(app: FastAPI, dist: Path = DIST_DIR) -> None:
    """Add the /ui routes. A missing build is said out loud, here and on every page request."""
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        logger.error(
            f"web console: WEB_CONSOLE_ENABLED is on but {index} does not exist; "
            f"{PREFIX}/ will answer 503"
        )

    def _file_inside(path: str) -> Path | None:
        try:
            target = (root / path).resolve()
            return target if target.is_relative_to(root) and target.is_file() else None
        except (
            OSError,
            ValueError,
        ):  # a name the filesystem refuses is simply not a file here
            return None

    async def _to_slash() -> Response:
        return RedirectResponse(f"{PREFIX}/", status_code=308)

    async def _console(path: str) -> Response:
        if not index.is_file():
            return PlainTextResponse(
                "The web console is enabled but its files are missing from this installation.",
                status_code=503,
                headers=SECURITY_HEADERS,
            )
        target = _file_inside(path) if path else None
        if target is not None and target != index:
            cache = _FOREVER if target.is_relative_to(root / "assets") else "no-cache"
            return FileResponse(
                target, headers={**SECURITY_HEADERS, "Cache-Control": cache}
            )
        if path.startswith("assets/"):
            return PlainTextResponse(
                "Not found", status_code=404, headers=SECURITY_HEADERS
            )
        # Any other path is a page of the app; the app itself decides what it shows.
        return FileResponse(
            index, headers={**SECURITY_HEADERS, "Cache-Control": "no-cache"}
        )

    app.add_api_route(
        PREFIX, _to_slash, methods=["GET", "HEAD"], include_in_schema=False
    )
    app.add_api_route(
        PREFIX + "/{path:path}",
        _console,
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
