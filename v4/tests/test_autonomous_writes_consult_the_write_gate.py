"""Autonomous A3 writes pass through `mutating.decide_write` at the tool boundary.

Previously, `mutating.decide_write` had no production caller on the live A3 path.
`kubectl_tool._requires_always_confirm` missed `pvc`, `statefulset`, `delete -f`, and unknown
mutating verbs, and did not consult `gate_write()` (kill switch / change freeze) at execution
time. Wiring `decide_write` into `run_kubectl` for autonomous (`hitl_bypass` +
`bound_namespace`) writes closes that gap.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from app.autonomy.budget import disengage_kill_switch, engage_kill_switch
from app.core.config import settings
from app.tools import kubectl_tool as kt
from app.tools.aci.mutating import (
    DECLARATIVE_REVERT,
    IRREVERSIBLE,
    VERSIONED_WORKLOAD,
    classify_rollback,
)


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    disengage_kill_switch()
    monkeypatch.setattr(settings, "KI_V5_KILL_SWITCH", False)
    monkeypatch.setattr(settings, "KI_V5_CHANGE_FREEZE", False)
    kt.reset_session_guard()
    yield
    disengage_kill_switch()
    kt.reset_session_guard()


def _send(
    command: str,
    *,
    stdin: str | None = None,
    role: str = "admin",
    bound_namespace: str = "a3-1",
    earned_rung: str | None = None,
    approve: bool = False,
):
    calls: list[list[str]] = []
    prompts: list[dict] = []

    def fake_run(argv, *a, **k):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    conf: dict = {
        "user_role": role,
        "hitl_bypass": True,
        "thread_id": "auto-write-gate",
        "bound_namespace": bound_namespace,
    }
    if earned_rung is not None:
        conf["earned_rung"] = earned_rung

    with (
        mock.patch.object(kt.subprocess, "run", fake_run),
        mock.patch.object(kt, "_capture_rollback_point", lambda *a, **k: None),
        mock.patch.object(kt, "interrupt", lambda p: prompts.append(p) or approve),
    ):
        out = kt.run_kubectl.invoke(
            {"command": command, "stdin": stdin},
            config={"configurable": conf},
        )
    return calls, prompts, out


class TestIrreversibleCommandsPauseForApprovalOnA3:
    @pytest.mark.parametrize(
        "command,stdin",
        [
            ("kubectl delete pvc data -n a3-1", None),
            ("kubectl -n a3-1 delete persistentvolumeclaim/data", None),
            ("kubectl delete statefulset db -n a3-1", None),
            ("kubectl delete sts/db -n a3-1", None),
            (
                "kubectl delete -f - -n a3-1",
                "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: cm\n  namespace: a3-1\n",
            ),
            ("kubectl frobnicate widget -n a3-1", None),
            ("kubectl --vmodule scale delete pvc data -n a3-1", None),
        ],
    )
    def test_irreversible_write_requires_human_approval(self, command, stdin):
        calls, prompts, out = _send(command, stdin=stdin, approve=False)
        assert prompts and prompts[0].get("always_confirm") is True
        assert prompts[0].get("risk_level") == "high"
        assert not calls, f"irreversible command {command!r} executed unattended"
        assert out == "Action cancelled by user."


class TestReversibleCommandsStayAutoApproved:
    @pytest.mark.parametrize(
        "command",
        [
            "kubectl delete pod web-0 -n a3-1",
            "kubectl -n a3-1 scale deployment/web --replicas=2",
            "kubectl -n a3-1 rollout restart deployment/web",
            "kubectl -n a3-1 patch deployment web -p '{}'",
            "kubectl create configmap cfg -n a3-1 --from-literal=k=v",
        ],
    )
    def test_reversible_write_runs_unattended(self, command):
        calls, prompts, _ = _send(command)
        assert calls and not prompts


class TestWriteGateBrakesAndRungAtToolBoundary:
    def test_runtime_kill_switch_denies_autonomous_write(self):
        engage_kill_switch()
        calls, prompts, out = _send("kubectl scale deployment/web --replicas=2 -n a3-1")
        assert not calls and not prompts
        assert out.startswith("[Denied]") and "kill switch" in out.lower()

    def test_change_freeze_denies_autonomous_write(self, monkeypatch):
        monkeypatch.setattr(settings, "KI_V5_CHANGE_FREEZE", True)
        calls, prompts, out = _send("kubectl scale deployment/web --replicas=2 -n a3-1")
        assert not calls and not prompts
        assert out.startswith("[Denied]") and "freeze" in out.lower()

    def test_rung_below_l4_requires_approval(self):
        calls, prompts, out = _send(
            "kubectl scale deployment/web --replicas=2 -n a3-1",
            earned_rung="L3",
            approve=False,
        )
        assert prompts and prompts[0].get("always_confirm") is True
        assert not calls
        assert out == "Action cancelled by user."


class TestClassifyRollbackLeadingFlagsAndCreate:
    @pytest.mark.parametrize(
        "command,expected",
        [
            ("kubectl -n prod scale deploy/web --replicas=2", VERSIONED_WORKLOAD),
            ("kubectl --namespace=prod rollout restart deploy/web", VERSIONED_WORKLOAD),
            ("kubectl -n apply apply -f -", DECLARATIVE_REVERT),
            ("kubectl -n prod delete pod/web", VERSIONED_WORKLOAD),
            ("kubectl -n prod delete pvc/data", IRREVERSIBLE),
            ("kubectl create configmap cfg -n prod --from-literal=a=b", DECLARATIVE_REVERT),
            ("kubectl create job stub -n prod --image=busybox", IRREVERSIBLE),
            ("kubectl create -f - -n prod", IRREVERSIBLE),
            # an unknown leading flag fails closed: its value must not be read as the verb
            ("kubectl --vmodule scale delete pvc data -n prod", IRREVERSIBLE),
            ("kubectl -v 6 delete pvc data -n prod", IRREVERSIBLE),
            ("kubectl --v=6 -n prod scale deploy/web --replicas=2", VERSIONED_WORKLOAD),
            ("kubectl --insecure-skip-tls-verify scale deploy/web --replicas=2", VERSIONED_WORKLOAD),
        ],
    )
    def test_leading_flags_and_create(self, command, expected):
        assert classify_rollback(command) == expected
