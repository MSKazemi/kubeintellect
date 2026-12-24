"""What an exception may say on a surface that does not require a key.

A database driver quotes what it was given: a DSN with an unencoded `/` or `#` in its password
fails to parse with part of the password in the message. `/healthz` is unauthenticated, so only
operating-system errors (refused, timed out, unresolved) keep their text.
"""
from __future__ import annotations


def public_reason(exc: BaseException) -> str:
    """The message of a network or OS error; otherwise just the exception's class name."""
    if isinstance(exc, OSError) and str(exc):
        return str(exc)
    return f"{type(exc).__name__} (details are withheld here)"


def log_reason(exc: BaseException) -> str:
    """For the server log: full text, except for parse errors, which quote the input."""
    return public_reason(exc) if isinstance(exc, ValueError) else str(exc)
