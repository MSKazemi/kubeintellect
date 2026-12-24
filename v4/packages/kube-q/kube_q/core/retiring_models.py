"""
retiring_models.py — OpenAI models with an announced shutdown date.

Only the direct OpenAI backend (``--backend openai``) is affected: with the default backend the
server chooses the model and warns about it itself.

The dates and replacements are the same ones the server carries in
``app/core/config.py``, read 2026-12-10 from https://developers.openai.com/api/docs/deprecations.
Keep the two in step.
"""

from __future__ import annotations

from urllib.parse import urlsplit

_PAGE = "https://developers.openai.com/api/docs/deprecations"

# model or listed snapshot → (shutdown date, replacement OpenAI names)
RETIRING_OPENAI_MODELS: dict[str, tuple[str, str]] = {
    name: (date, replacement)
    for date, replacement, names in (
        ("2027-01-14", "gpt-6-luna", (
            "gpt-4o", "gpt-4o-2024-08-06", "gpt-4o-2024-11-20",
            "gpt-4o-mini", "gpt-4o-mini-2024-07-18",
            "gpt-4.1", "gpt-4.1-2025-04-14",
            "gpt-4.1-mini", "gpt-4.1-mini-2025-04-14",
        )),
        ("2026-12-11", "gpt-6.2-sol", (
            "gpt-5", "gpt-5-2025-08-07", "gpt-5-pro", "gpt-5-pro-2025-10-06",
            "o3", "o3-2025-04-16", "o3-pro", "o3-pro-2025-06-10",
        )),
        ("2026-12-11", "gpt-6.1-terra", ("gpt-5-mini", "gpt-5-mini-2025-08-07")),
        ("2026-12-11", "gpt-6-luna", ("gpt-5-nano", "gpt-5-nano-2025-08-07")),
        ("2027-04-01", "gpt-6.2-sol", ("gpt-5.1", "gpt-5.1-2025-11-13", "gpt-5.3-codex")),
        ("2027-04-01", "gpt-6-luna", ("gpt-5.4-nano", "gpt-5.4-nano-2026-03-17")),
    )
    for name in names
}


def retirement_warning(model: str, endpoint: str) -> str | None:
    """The warning to print for *model* on *endpoint*, or None when there is nothing to say.

    Silent for any endpoint other than OpenAI's own: a compatible server may keep a model of the
    same name for as long as it likes.
    """
    host = urlsplit(endpoint or "https://api.openai.com").hostname or ""
    if host != "api.openai.com" and not host.endswith(".api.openai.com"):
        return None
    # A fine-tuned model ("ft:<base>:...") shuts down with its base model.
    base = model.split(":")[1] if model.startswith("ft:") else model
    if base not in RETIRING_OPENAI_MODELS:
        return None
    date, replacement = RETIRING_OPENAI_MODELS[base]
    return (
        f"OpenAI's shutdown date for {base} is {date} ({_PAGE}). Before then, set "
        f"KUBE_Q_OPENAI_MODEL (or --model) to a model that is not retiring. OpenAI names "
        f"{replacement} as the replacement; kq has not been tested with it."
    )
