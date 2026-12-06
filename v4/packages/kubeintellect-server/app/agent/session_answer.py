"""The answer a stored conversation ended its last turn with.

The flight recorder skips streamed tokens, so a replay shows what was looked at but not what was
answered. The graph checkpoint keeps the messages, in Postgres and SQLite mode alike. This picks the
answer out of them, and redacts it: what is read back here may be shown to somebody who never saw
the live reply.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from langchain_core.messages import BaseMessage

from app.utils.redact import redact_secrets


@dataclass(frozen=True)
class StoredAnswer:
    status: Literal["answered", "no_answer", "awaiting_approval", "unfinished"]
    question: str | None
    answer: str | None
    redaction_changed: bool


def _redacted(text: str | None) -> tuple[str | None, bool]:
    if text is None:
        return None, False
    clean = redact_secrets(text, max_chars=None)
    return clean, clean != text


def read_stored_answer(
    messages: Sequence[BaseMessage], awaiting_approval: bool, unfinished: bool = False
) -> StoredAnswer:
    """The last turn's question and answer.

    Only messages after the last question count: an earlier turn's answer is never offered as the
    answer to a later one. A turn paused on an approval has no answer, and the pending call is not
    returned here. Nor has a turn that still has work to do (running, or stopped by a failure):
    its latest text may be a remark made on the way, before the answer was written or checked.
    """
    asked = next(
        (i for i in range(len(messages) - 1, -1, -1) if messages[i].type == "human"),
        None,
    )
    question, question_changed = _redacted(
        None if asked is None else str(messages[asked].text)
    )
    if awaiting_approval:
        return StoredAnswer("awaiting_approval", question, None, question_changed)
    if unfinished:
        return StoredAnswer("unfinished", question, None, question_changed)
    replies = () if asked is None else messages[asked + 1 :]
    text = next(
        (
            str(m.text)
            for m in reversed(replies)
            if m.type == "ai"
            and not getattr(m, "tool_calls", None)
            and str(m.text).strip()
        ),
        None,
    )
    answer, answer_changed = _redacted(text)
    status: Literal["answered", "no_answer"] = (
        "no_answer" if answer is None else "answered"
    )
    return StoredAnswer(status, question, answer, question_changed or answer_changed)
