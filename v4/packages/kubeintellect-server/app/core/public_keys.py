"""API keys that anyone can read, because they are text from our own docs and example files.

No imports from `app`: `kubeintellect init` uses this before there is a configuration to load.
"""
from __future__ import annotations

import re

# Example keys we have published, matched whole and case-sensitively.
_PUBLISHED = frozenset({
    "ki-su-rootkey",
    "ki-admin-abc123", "ki-admin-def456", "ki-admin-a1b2c3d4e5",
    "ki-admin-old", "ki-admin-new", "ki-admin-OLD", "ki-admin-NEW",
    "ki-op-def456", "ki-op-xyz789",
    "ki-ro-xyz789", "ki-ro-qwerty", "ki-ro-dev",
    "ki-dash-asdfgh",
})
# An unfilled `<...>`, such as `ki-admin-<run: openssl rand -hex 10>`.
_PLACEHOLDER = re.compile(r"<[A-Za-z][^<>]*>")
# A shortened or masked example, such as `ki-op-...` or `ki-admin-xxx`.
_FILLER = re.compile(r"ki-[a-z]+-(?:[a-z0-9]*\.\.\.|x{3,})")


def is_public_api_key(key: str) -> bool:
    """True when `key` can be read in our own files.

    A generated key does not match: hex and base64 have no `<`, `$(`, `#` or `.`, and the
    published examples are compared whole. `$(` is a shell command pasted into `.env`, where
    nothing runs it. A leading `#` is a hint that Docker Compose read as the value.
    """
    return (
        "$(" in key
        or key.startswith("#")
        or key in _PUBLISHED
        or _PLACEHOLDER.search(key) is not None
        or _FILLER.fullmatch(key) is not None
    )
