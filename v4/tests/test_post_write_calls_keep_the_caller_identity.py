"""kubectl calls made after or around a write run with the caller's identity, role and namespace bound.

The post-fix verification reads took no run config, and two ACI seams passed a `configurable` of their own, which
replaces the inherited one instead of adding to it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda

from app.agent.nodes import coordinator
from app.core.config import settings
from app.cortex import graph as cortex
from app.tools import session_identity as si
from app.tools.aci import sandbox, transactional

SERVER = "/srv/admin.conf"
SCOPED = "/run/ki/b3-c1.kubeconfig"
HEALTHY = "web-1   1/1   Running   0   4h\n"


def _bound(**extra):
    return {"configurable": {"user_role": "admin", "bound_namespace": "b3-c1", **extra}}


@pytest.fixture
def identity_on(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_IDENTITY_ENABLED", True)
    monkeypatch.setattr(settings, "KUBECONFIG_PATH", SERVER)
    monkeypatch.setattr(settings, "REFLEXION_VERIFY_RESOLUTION", True)
    monkeypatch.setattr(si, "kubeconfig_for", lambda ns, base: f"/run/ki/{ns}.kubeconfig")


@pytest.fixture
def kubectl():
    """Every kubectl process started, as (argv, KUBECONFIG)."""
    seen: list[tuple[list[str], str]] = []

    def fake_run(argv, *a, env=None, **k):
        seen.append((list(argv), (env or {}).get("KUBECONFIG", "")))
        return SimpleNamespace(returncode=0, stdout=HEALTHY, stderr="")

    with mock.patch("subprocess.run", fake_run):
        yield seen


def _inside_a_turn(fn, config):
    """Call `fn` the way a graph node does: with `config` as the inherited run config."""
    return RunnableLambda(lambda _: fn()).invoke(None, config=config)


# ── post-fix verification ────────────────────────────────────────────────────


def test_the_rollout_poll_runs_as_the_session_identity(identity_on, kubectl):
    coordinator._wait_for_rollout("b3-c1", config=_bound())
    assert [k for _, k in kubectl] == [SCOPED]


def test_the_verification_reads_run_as_the_session_identity(identity_on, kubectl):
    assert coordinator._verify_resolution("b3-c1", config=_bound()) == (True, "resolved")
    assert kubectl and all(k == SCOPED and "b3-c1" in argv for argv, k in kubectl)


def test_a_bound_verification_with_no_inferred_namespace_stays_in_the_bound_one(identity_on, kubectl):
    coordinator._verify_resolution(None, config=_bound())
    assert kubectl and all(k == SCOPED and "--all-namespaces" not in argv for argv, k in kubectl)


def test_a_bound_verification_does_not_read_another_namespace(identity_on, kubectl):
    assert coordinator._verify_resolution("other", config=_bound()) == (None, None)
    assert kubectl == []


def test_no_identity_means_no_read_and_no_verdict(identity_on, kubectl, monkeypatch):
    def unavailable(ns, base):
        raise si.IdentityUnavailable("the token request was refused")

    monkeypatch.setattr(si, "kubeconfig_for", unavailable)
    assert coordinator._verify_resolution("b3-c1", config=_bound()) == (None, None)
    assert kubectl == []


def test_the_outcome_record_hands_the_run_config_to_the_verification(monkeypatch):
    monkeypatch.setattr(settings, "REFLEXION_ENABLED", True)
    monkeypatch.setattr(settings, "USE_SQLITE", False)
    monkeypatch.setattr(coordinator, "_ran_mutation", lambda m: (True, ["kubectl scale x -n b3-c1"]))
    verify = mock.Mock(side_effect=RuntimeError("stop here"))
    monkeypatch.setattr(coordinator, "_verify_resolution", verify)
    config = _bound()

    with pytest.raises(RuntimeError, match="stop here"):
        coordinator._maybe_record_direct_outcome({"user_role": "admin"}, [], config)

    assert verify.call_args.kwargs["config"] is config


async def test_the_direct_answer_hands_its_run_config_to_the_outcome_record(monkeypatch):
    async def reply(inputs, config):
        return {"messages": [*inputs["messages"], AIMessage(content="done")]}

    record = mock.Mock()
    monkeypatch.setattr(settings, "INVESTIGATION_PLAN_ENABLED", False)
    monkeypatch.setattr(coordinator, "get_coordinator_llm", lambda: object())
    monkeypatch.setattr(coordinator, "_maybe_record_direct_outcome", record)
    monkeypatch.setattr(coordinator, "emit", mock.AsyncMock())
    monkeypatch.setattr(
        "langgraph.prebuilt.create_react_agent", lambda *a, **k: SimpleNamespace(ainvoke=reply)
    )
    config = {"configurable": {"bound_namespace": "b3-c1"}}

    await coordinator._direct_answer({"messages": [HumanMessage(content="fix it")]}, config)

    assert record.call_args.args[2] is config


async def test_cortex_hands_its_run_config_to_the_outcome_record(monkeypatch):
    record = mock.Mock()
    monkeypatch.setattr(settings, "CORTEX_V5_ENABLED", False)
    monkeypatch.setattr(coordinator, "_ran_mutation", lambda m: (True, ["kubectl scale x"]))
    monkeypatch.setattr(coordinator, "_maybe_record_direct_outcome", record)
    config = _bound()

    await cortex.remember({"user_role": "admin", "messages": [AIMessage(content="done")]}, config)

    assert record.call_args.args[2] is config


# ── ACI seams that set their own configurable ────────────────────────────────

WRITE = "scale deployment web --replicas=2 -n b3-c1"


def test_the_transactional_apply_keeps_the_callers_role(kubectl):
    out = _inside_a_turn(
        lambda: transactional._default_apply(WRITE), {"configurable": {"user_role": "readonly"}}
    )
    assert out.startswith("[Permission Denied]")
    assert kubectl == []


def test_the_transactional_apply_keeps_the_namespace_bound(identity_on, kubectl):
    _inside_a_turn(lambda: transactional._default_apply("get pods -n b3-c1"), _bound())
    assert [k for _, k in kubectl] == [SCOPED]


def test_the_sandbox_keeps_the_callers_role(kubectl):
    out = _inside_a_turn(
        lambda: sandbox.run_as(WRITE, sandbox.NAMESPACE_WRITE),
        {"configurable": {"user_role": "readonly"}},
    )
    assert out.startswith("[Permission Denied]")
    assert kubectl == []


def test_the_sandbox_keeps_the_namespace_bound_and_its_impersonation(identity_on, kubectl):
    _inside_a_turn(lambda: sandbox.run_as("get pods -n b3-c1", sandbox.READ_ONLY), _bound())
    assert [k for _, k in kubectl] == [SCOPED]
    assert sandbox.impersonation_args(sandbox.READ_ONLY) in kubectl[0][0]
