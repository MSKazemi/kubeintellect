"""Tool results told the model to run commands with placeholders in them (#173).

`run_kubectl` refuses an unresolved placeholder, yet its own error hints and refusal messages said
`-n <namespace>` or `kubectl get <kind> <name> -n <ns>`. The model reads those at the moment it is
most likely to copy them, right after a command failed.

This covers what a tool can return. Prompts and playbook templates are not tool results.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import app.tools
import pytest
from app.tools import kubectl_errors
from app.tools.kubectl_tool import _unresolved_placeholder

TOOLS = Path(app.tools.__file__).parent
ANGLE = re.compile(r"<[A-Za-z_][\w. |-]{0,40}>")


def _messages(path: Path) -> list[tuple[int, str]]:
    """Every string literal in `path` that is not a docstring."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    scopes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, scopes) and node.body and isinstance(node.body[0], ast.Expr)
    }
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]


@pytest.mark.parametrize("path", sorted(TOOLS.rglob("*.py")), ids=lambda p: str(p.relative_to(TOOLS)))
def test_no_message_carries_a_metavariable(path):
    offered = [
        f"{path.name}:{line}: {found.group(0)}"
        for line, text in _messages(path)
        for found in ANGLE.finditer(text)
        if found.group(0) != text  # a literal that is only `<root>` is a label, not advice
    ]
    assert offered == []


@pytest.mark.parametrize("pattern", kubectl_errors._PATTERNS, ids=lambda p: p.name)
def test_every_command_a_hint_suggests_would_pass_the_guard(pattern):
    for command in re.findall(r"`(kubectl [^`]*)`", pattern.hint):
        assert _unresolved_placeholder(command) is None, command
