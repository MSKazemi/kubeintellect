"""
API key verification — extracts and validates the Bearer token from the
Authorization header and returns the caller's role.

Role model (four tiers):
  "superadmin" — all ops allowed, HITL-gated; bypasses infra namespace write block
  "admin"      — high + medium risk ops allowed, always HITL-gated; infra ns writes blocked
  "operator"   — medium risk ops allowed (create, apply, scale, exec…), HITL-gated;
                 high-risk ops (delete, drain, replace, taint) are blocked
  "readonly"   — read-only ops only; all write ops rejected before reaching the agent

When auth is disabled (no keys configured), all requests are treated as
"admin" to preserve backward compatibility with unauthenticated deployments.

AUTH_BACKEND modes:
  static — admin/operator/readonly keys all checked against the static lists in config
  hmac   — admin/operator keys still use static lists; readonly "ki-ro-*" keys are
           validated via HMAC-SHA256 so new keys are valid instantly without a restart.
           Key format: ki-ro-<base64url(email:exp_unix)>.<hmac_sha256_hex[:32]>
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

from fastapi import HTTPException, Request

from app.core.config import settings


def _verify_hmac_demo_key(token: str) -> bool:
    """Return True if token is a valid, unexpired HMAC-signed demo key."""
    secret = settings.DEMO_KEY_HMAC_SECRET
    if not secret or not token.startswith("ki-ro-"):
        return False

    rest = token[6:]  # strip "ki-ro-"
    if "." not in rest:
        return False

    payload, sig = rest.rsplit(".", 1)

    expected = hmac.digest(secret.encode(), payload.encode(), hashlib.sha256).hex()[:32]
    if not hmac.compare_digest(expected.encode(), sig.encode()):
        return False

    # Decode payload and check expiry
    padding = "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload + padding).decode()
        exp_str = decoded.rsplit(":", 1)[-1]
        return int(exp_str) > int(time.time())
    except Exception:
        return False


def mint_demo_key(email: str, ttl_seconds: int) -> tuple[str, int]:
    """Mint a ki-ro-<payload>.<sig> HMAC demo key. Returns (key, exp_unix)."""
    secret = settings.DEMO_KEY_HMAC_SECRET
    if not secret:
        raise RuntimeError("DEMO_KEY_HMAC_SECRET not configured")
    exp = int(time.time()) + ttl_seconds
    raw = f"{email}:{exp}".encode()
    payload = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    sig = hmac.digest(secret.encode(), payload.encode(), hashlib.sha256).hex()[:32]
    return f"ki-ro-{payload}.{sig}", exp


def _matches(token: str, keys: set[str]) -> bool:
    """Constant-time membership test.

    `token in keys` is a hash lookup, and `==` on the way to it compares byte-by-byte with an
    early exit, so response time varies with how many leading bytes of a valid key the attacker
    guessed. That is a practical oracle for recovering a key one byte at a time over enough
    samples. `hmac.compare_digest` takes the same time regardless of where the mismatch is.

    The loop itself still short-circuits — that leaks only WHICH ROLE matched, never key content,
    and the role is about to be returned to the caller anyway.

    Compared as bytes: `compare_digest` raises on a non-ASCII `str`, and a header can carry one.
    """
    supplied = token.encode()
    return any(hmac.compare_digest(supplied, k.encode()) for k in keys)


def is_dashboard_key(token: str) -> bool:
    """Whether `token` is a configured dashboard key.

    Compared as bytes: the rate limiter asks before authentication, and `compare_digest`
    raises on a non-ASCII `str`.
    """
    return any(hmac.compare_digest(token.encode(), k.encode()) for k in settings.dashboard_keys)


#: Everything a dashboard key may read. A list of exact paths, so a route added tomorrow is
#: closed to it until somebody decides otherwise.
DASHBOARD_PATHS = frozenset({"/v1/findings", "/v1/digest", "/v1/v5/status", "/v1/auth/whoami"})


def get_user_role(request: Request) -> str:
    """Return "superadmin", "admin", "operator", or "readonly", or raise HTTP 401."""
    if not settings.auth_enabled:
        # FAIL-OPEN, and deliberately so for local development: a first-run `kubeintellect serve`
        # with no keys configured must work. The danger is that the same default in a data centre
        # silently grants every unauthenticated caller `admin` — full HITL-gated write access to
        # the cluster — and nothing in the product would look wrong. REQUIRE_AUTH is the switch an
        # enterprise deployment sets so that configuration becomes a startup failure instead of a
        # silent privilege grant. Checked here too, not only at startup: config can be reloaded,
        # and a gate that exists in exactly one place is a gate with a single point of failure.
        if settings.REQUIRE_AUTH:
            raise HTTPException(
                status_code=401,
                detail=(
                    "REQUIRE_AUTH is set but no API keys are configured — refusing to treat an "
                    "unauthenticated caller as admin."
                ),
            )
        return "admin"

    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Authorization: Bearer <api_key> required",
        )

    token = auth.removeprefix("Bearer ").strip()

    # First, so that a key which is also listed under a role keeps the narrower grant.
    if is_dashboard_key(token):
        # `scope["path"]` is what the router matched. `request.url.path` is rebuilt from the
        # client's Host header, which is not something to authorize on.
        if request.method != "GET" or request.scope["path"] not in DASHBOARD_PATHS:
            raise HTTPException(
                status_code=403,
                detail="This is a dashboard key: it can only GET " + ", ".join(sorted(DASHBOARD_PATHS)),
            )
        return "readonly"

    if _matches(token, settings.superadmin_keys):
        return "superadmin"
    if _matches(token, settings.admin_keys):
        return "admin"
    if _matches(token, settings.operator_keys):
        return "operator"

    # Readonly: static list first, then HMAC (when AUTH_BACKEND=hmac)
    if _matches(token, settings.readonly_keys):
        return "readonly"
    if settings.AUTH_BACKEND == "hmac" and _verify_hmac_demo_key(token):
        return "readonly"

    raise HTTPException(status_code=401, detail="Invalid API key")
