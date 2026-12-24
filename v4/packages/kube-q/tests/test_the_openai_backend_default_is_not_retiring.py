"""OpenAI shuts down `gpt-4o-mini` on 2027-01-14; `kq --backend openai` must not default to it."""
from __future__ import annotations

from kube_q.core.config import Config
from kube_q.core.retiring_models import retirement_warning


def test_the_openai_backend_default_has_no_shutdown_date():
    cfg = Config(backend="openai")
    assert retirement_warning(cfg.openai_model, cfg.openai_endpoint) is None
