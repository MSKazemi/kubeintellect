"""
safe_output.py — one boundary between untrusted text and the terminal.

Almost everything kq prints came from somewhere else: the model's answer, pod logs it quotes,
Kubernetes event messages, resource names, an HTTP error body. Whoever can write a log line or an
annotation can put bytes there, and a terminal obeys bytes: an escape sequence can clear the
screen, rewrite earlier lines or the window title, and a bidirectional override can make a command
read differently from what runs.

Two classes close that:

* :class:`SafeConsole` removes control characters from every piece of *text* Rich is about to
  write. Rich's own colour and cursor codes are added later (or travel as control segments) and
  are untouched.
* :class:`SafeMarkdown` renders Markdown without letting it hide anything: raw HTML stays visible
  (Rich silently drops it, so ``<pod-name>`` or a comment in a log would vanish) and a link shows
  its destination instead of becoming a clickable label.

Rich *console markup* (``[bold]…``) is a separate matter: a string built with untrusted values
must pass them through :func:`rich.markup.escape`, or print a :class:`rich.text.Text`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from markdown_it import MarkdownIt
from rich.console import Console
from rich.markdown import Markdown
from rich.segment import Segment

# C0 and C1 controls except tab and newline, DEL, and the bidirectional embedding/override/isolate
# characters. ESC (0x1B) and CSI (0x9B) are the ones a terminal acts on.
_UNSAFE_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    """Return *text* without characters that make a terminal do something other than show it."""
    return _UNSAFE_RE.sub("", text)


class SafeConsole(Console):
    """A Rich console that cannot be steered by the text it prints."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # ":name:" emoji codes would rewrite names such as image tags; kq uses real characters.
        kwargs.setdefault("emoji", False)
        super().__init__(*args, **kwargs)

    # Private Rich hook, chosen because it is the one place every print, Live refresh and pager
    # passes through. `test_safe_output.py` fails if a Rich upgrade stops calling it.
    def _render_buffer(self, buffer: Iterable[Segment]) -> str:
        return super()._render_buffer(
            segment if segment.control else Segment(clean(segment.text), segment.style)
            for segment in buffer
        )


class SafeMarkdown(Markdown):
    """Markdown that shows raw HTML and link destinations."""

    def __init__(self, markup: str, **kwargs: Any) -> None:
        kwargs["hyperlinks"] = False
        super().__init__(markup, **kwargs)
        parser = MarkdownIt("commonmark", {"html": False}).enable("strikethrough").enable("table")
        self.parsed = parser.parse(markup)
