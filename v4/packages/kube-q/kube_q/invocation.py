"""Which command the user typed: `kq`, or `kubectl <plugin>` when installed as a plugin.

kubectl runs a plugin through an executable named ``kubectl-<plugin>``; krew links the
release binary under that name. Someone who installed it that way has no ``kq`` on their
PATH, so usage lines and hints have to name what they typed.
"""

from __future__ import annotations

import os
import re
import sys

_PLUGIN_PREFIX = "kubectl-"
# `kq` as a command word: not `~/.kube-q`, `KUBE_Q_URL`, or a longer name containing it.
_COMMAND_WORD = re.compile(r"(?<![\w./~-])kq(?![\w-])")


def command_name() -> str:
    executable = os.path.basename(sys.argv[0]) if sys.argv else ""
    if not executable.startswith(_PLUGIN_PREFIX):
        return "kq"
    return "kubectl " + executable[len(_PLUGIN_PREFIX):].removesuffix(".exe")


def as_invoked(text: str) -> str:
    """*text*, written about `kq`, rewritten to name the command the user typed.

    Only for our own help and hints, never for anything a server sent.
    """
    name = command_name()
    return text if name == "kq" else _COMMAND_WORD.sub(name, text)
