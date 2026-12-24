"""The database pods get no API token, and the schema Job runs without root.

Static assertions over the shipped templates, so they hold without a `helm` binary.
"""
from __future__ import annotations

from pathlib import Path

import pytest

_TEMPLATES = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect" / "templates"
_JOB = _TEMPLATES / "job-db-init.yaml"
_STATEFULSET = _TEMPLATES / "postgres" / "statefulset.yaml"


@pytest.mark.parametrize("template", [_JOB, _STATEFULSET], ids=["db-init", "postgres"])
def test_no_api_token_and_no_new_privileges(template: Path) -> None:
    text = template.read_text(encoding="utf-8")
    assert "automountServiceAccountToken: false" in text
    assert "allowPrivilegeEscalation: false" in text
    assert "RuntimeDefault" in text


def test_the_schema_job_is_not_root_in_either_container() -> None:
    text = _JOB.read_text(encoding="utf-8")
    assert "runAsNonRoot: true" in text
    assert "runAsUser: 70" in text
    assert text.count("drop: [ALL]") == 2
