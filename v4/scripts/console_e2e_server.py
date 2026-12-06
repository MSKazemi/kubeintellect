"""A real KubeIntellect server with a little made-up data, for the web console's browser tests.

It must never read a real configuration or reach a real cluster, so the environment is rebuilt from
nothing before `app` is imported: a temporary HOME and working directory, a kubeconfig path that
does not exist, SQLite, no watchers, and a model address on which nothing listens.
"""

from __future__ import annotations

import argparse
import os
import tempfile
from contextlib import asynccontextmanager

KEPT = ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR", "VIRTUAL_ENV", "SYSTEMROOT")
SESSION = "auto-fnd-e2e1"


def isolate(root: str) -> None:
    kept = {name: os.environ[name] for name in KEPT if name in os.environ}
    no_cluster = os.path.join(root, "no-kubeconfig")
    os.environ.clear()
    os.environ.update(kept)
    os.environ.update(
        HOME=root,
        SQLITE_PATH=os.path.join(root, "ki.db"),
        KUBECONFIG=no_cluster,
        KUBECONFIG_PATH=no_cluster,
        CLUSTER_ID="e2e-cluster",
        USE_SQLITE="true",
        SENSORIUM_ENABLED="false",
        WATCHTOWER_ENABLED="false",
        LANGFUSE_ENABLED="false",
        LLM_PROVIDER="openai",
        OPENAI_API_KEY="sk-e2e-dummy",
        OPENAI_BASE_URL="http://127.0.0.1:9",
        WEB_CONSOLE_ENABLED="true",
        KUBEINTELLECT_ADMIN_KEYS="ki-e2e-admin",
        KUBEINTELLECT_READONLY_KEYS="ki-e2e-ro",
        # One test run asks far more often than a person does.
        RATE_LIMIT_PER_MIN="6000",
        RATE_LIMIT_BURST="1000",
    )
    os.chdir(root)


async def seed() -> None:
    """One detection, the reads that followed it, and the answer that ended them."""
    from app.agent.workflow import get_graph
    from app.detectors import service
    from app.detectors.engine import DetectorEngine, Finding
    from app.streaming import emitter
    from ki_protocol.wire import ToolCallEvent, ToolResultEvent
    from langchain_core.messages import AIMessage, HumanMessage

    engine = DetectorEngine(detectors=(), cluster_id="e2e-cluster")
    engine.findings.append(
        Finding(
            playbook="CrashLoopBackOff",
            cluster_id="e2e-cluster",
            namespace="shop",
            object_name="checkout-7d9",
            evidence="restarted 5 times, last exit reason OOMKilled",
            id="fnd-e2e1",
        )
    )
    service._engine = engine
    service._absence = service.RUNNING

    await emitter.emit(
        SESSION,
        ToolCallEvent(
            tool="run_kubectl", command="get pods -n shop", session_id=SESSION
        ),
    )
    await emitter.emit(
        SESSION,
        ToolResultEvent(
            tool="run_kubectl",
            output="checkout-7d9   0/1   CrashLoopBackOff",
            session_id=SESSION,
        ),
    )
    await emitter.close_session(SESSION)

    # The image and the outside link are there to prove the page fetches neither.
    answer = (
        "The **memory limit** of checkout is too low.\n\n"
        "![graph](https://example.invalid/graph.png)\n\n"
        "See [the guide](https://example.invalid/guide)."
    )
    graph = await get_graph()
    await graph.aupdate_state(
        {"configurable": {"thread_id": SESSION}},
        {"messages": [HumanMessage("Why does checkout restart?"), AIMessage(answer)]},
        as_node="coordinator",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    port = parser.parse_args().port
    with tempfile.TemporaryDirectory(prefix="ki-console-e2e-") as root:
        isolate(root)
        import uvicorn
        from app.main import app

        started = app.router.lifespan_context

        @asynccontextmanager
        async def seeded(application):
            async with started(application) as state:
                await seed()  # before the port opens, so no test can arrive early
                yield state

        app.router.lifespan_context = seeded
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
