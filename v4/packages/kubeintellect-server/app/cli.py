"""KubeIntellect CLI — manage and run the server on your local machine.

Commands:
  kubeintellect init          Interactive setup wizard; writes ~/.kubeintellect/.env
  kubeintellect serve         Start the API server (default: http://localhost:8000)
  kubeintellect db-init       Initialize the database schema
  kubeintellect status        Show current configuration and connectivity status
  kubeintellect kind-setup    Create a local Kind cluster for testing
  kubeintellect service <action>  Manage the background systemd service
"""
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
from collections import namedtuple
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit, urlunsplit

_CONFIG_DIR = Path.home() / ".kubeintellect"
_CONFIG_FILE = _CONFIG_DIR / ".env"

try:
    __version__ = _pkg_version("kubeintellect")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "unknown"


# ── ANSI colours (degrade gracefully on non-TTY) ──────────────────────────────

def _c(code: str, text: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


_ok   = lambda t: _c("32", t)   # green
_warn = lambda t: _c("33", t)   # yellow
_err  = lambda t: _c("31", t)   # red
_dim  = lambda t: _c("2",  t)   # dim/grey
_bold = lambda t: _c("1",  t)   # bold


# ── Config validation ─────────────────────────────────────────────────────────

_Issue = namedtuple("_Issue", ["field", "level", "message", "fix"])

# Keys whose values are masked in displayed output
_MASK_KEYS = frozenset({
    "OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "POSTGRES_PASSWORD",
    "KUBEINTELLECT_ADMIN_KEYS", "KUBEINTELLECT_OPERATOR_KEYS",
    "KUBEINTELLECT_READONLY_KEYS", "KUBEINTELLECT_DASHBOARD_KEYS",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "DATABASE_URL",
})


def _mask(key: str, value: str) -> str:
    # Shows nothing of the value. The old form kept the first and last four characters, which
    # put a quarter of a live key into every screen-share, recording and pasted bug report.
    # An unset secret stays empty so callers can still tell "unset" from "set".
    if key not in _MASK_KEYS or not value:
        return value
    return "***"


def _validate_config(cfg: dict) -> list[_Issue]:
    """Check a config dict for problems. Never raises — returns a list of issues."""
    issues: list[_Issue] = []

    # LLM provider ─────────────────────────────────────────────────────────────
    provider = cfg.get("LLM_PROVIDER", "azure").strip().lower()
    if provider not in ("azure", "openai", "local"):
        issues.append(_Issue(
            "LLM_PROVIDER", "error",
            f"Invalid value {provider!r} — must be 'openai' or 'azure' "
            "(or 'local' for a self-hosted endpoint).",
            "Edit ~/.kubeintellect/.env:\n"
            "         LLM_PROVIDER=openai    # or: LLM_PROVIDER=azure / LLM_PROVIDER=local",
        ))
    # `local` has no key to check -- a self-hosted endpoint usually has none. Reachability and
    # tool calling are proven by the server itself before it opens its port.
    elif provider == "openai":
        if not cfg.get("OPENAI_API_KEY", "").strip():
            issues.append(_Issue(
                "OPENAI_API_KEY", "error",
                "LLM_PROVIDER=openai but OPENAI_API_KEY is not set.",
                "Get your key at: https://platform.openai.com/api-keys\n"
                "         Then add to ~/.kubeintellect/.env:\n"
                "           OPENAI_API_KEY=sk-proj-...",
            ))
    elif provider == "azure":
        if not cfg.get("AZURE_OPENAI_API_KEY", "").strip():
            issues.append(_Issue(
                "AZURE_OPENAI_API_KEY", "error",
                "LLM_PROVIDER=azure but AZURE_OPENAI_API_KEY is not set.",
                "Azure Portal → your OpenAI resource → Keys and Endpoint → KEY 1\n"
                "         Then add to ~/.kubeintellect/.env:\n"
                "           AZURE_OPENAI_API_KEY=<your-key>",
            ))
        ep = cfg.get("AZURE_OPENAI_ENDPOINT", "").strip()
        if not ep:
            issues.append(_Issue(
                "AZURE_OPENAI_ENDPOINT", "error",
                "LLM_PROVIDER=azure but AZURE_OPENAI_ENDPOINT is not set.",
                "Azure Portal → your OpenAI resource → Keys and Endpoint → Endpoint\n"
                "         Example:\n"
                "           AZURE_OPENAI_ENDPOINT=https://my-resource.openai.azure.com/",
            ))
        elif not ep.startswith("https://"):
            issues.append(_Issue(
                "AZURE_OPENAI_ENDPOINT", "error",
                f"AZURE_OPENAI_ENDPOINT must start with https://, got: {ep!r}",
                "Correct format:\n"
                "         AZURE_OPENAI_ENDPOINT=https://my-resource.openai.azure.com/",
            ))

    # DATABASE_URL format ───────────────────────────────────────────────────────
    db_url = cfg.get("DATABASE_URL", "").strip()
    if db_url and not (db_url.startswith(("postgresql://", "postgres://"))):
        issues.append(_Issue(
            "DATABASE_URL", "error",
            "DATABASE_URL does not look like a valid PostgreSQL DSN.",
            "Must start with postgresql:// or postgres://\n"
            "         Example:\n"
            "           DATABASE_URL=postgresql://user:password@localhost:5432/dbname",
        ))

    # Observability URLs (optional but must be well-formed if set) ─────────────
    for key, example in (
        ("PROMETHEUS_URL", "http://prometheus.monitoring.svc.cluster.local:9090"),
        ("LOKI_URL",       "http://loki.monitoring.svc.cluster.local:3100"),
        ("LANGFUSE_HOST",  "http://langfuse-web.monitoring.svc.cluster.local:3000"),
    ):
        url = cfg.get(key, "").strip()
        if url and not (url.startswith(("http://", "https://"))):
            issues.append(_Issue(
                key, "warn",
                f"{key} is set but does not look like a valid URL: {url!r}",
                f"Must start with http:// or https://\n"
                f"         Example: {key}={example}",
            ))

    # Kubeconfig file ───────────────────────────────────────────────────────────
    kube_path = cfg.get("KUBECONFIG_PATH", "~/.kube/config").strip()
    if not Path(kube_path).expanduser().exists():
        issues.append(_Issue(
            "KUBECONFIG_PATH", "warn",
            f"Kubeconfig not found at {Path(kube_path).expanduser()}",
            "If you don't have a cluster yet:\n"
            "         kubeintellect kind-setup       # creates a local Kind cluster\n"
            "         kubectl config view --minify   # verify your current context",
        ))

    # Auth disabled ─────────────────────────────────────────────────────────────
    if not cfg.get("KUBEINTELLECT_ADMIN_KEYS", "").strip():
        issues.append(_Issue(
            "KUBEINTELLECT_ADMIN_KEYS", "warn",
            "No admin API key configured — server runs in open-access mode.",
            "To enable authentication, run 'openssl rand -hex 20' and put its output in\n"
            "         ~/.kubeintellect/.env as KUBEINTELLECT_ADMIN_KEYS.\n"
            "         Run 'kubeintellect init' to generate a key automatically.",
        ))

    return issues


def _print_issues(issues: list[_Issue]) -> None:
    """Print config issues with coloured severity labels and fix hints."""
    if not issues:
        return
    for issue in issues:
        label = _err("  [error]") if issue.level == "error" else _warn("   [warn]")
        print(f"{label}  {_bold(issue.field)}: {issue.message}")
        for line in issue.fix.splitlines():
            print(f"           {_dim(line)}")
    print()


def _print_config_summary(cfg: dict) -> None:
    """Print a categorised, masked summary of an existing config file."""
    sections = [
        ("LLM", [
            "LLM_PROVIDER",
            "OPENAI_API_KEY", "OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL",
            "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
            "AZURE_COORDINATOR_DEPLOYMENT", "AZURE_SUBAGENT_DEPLOYMENT",
        ]),
        ("Database", [
            "DATABASE_URL", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB",
            "POSTGRES_USER", "POSTGRES_PASSWORD", "USE_SQLITE",
        ]),
        ("Kubernetes", ["KUBECONFIG_PATH"]),
        ("Auth", [
            "KUBEINTELLECT_ADMIN_KEYS",
            "KUBEINTELLECT_OPERATOR_KEYS",
            "KUBEINTELLECT_READONLY_KEYS",
            "KUBEINTELLECT_DASHBOARD_KEYS",
        ]),
        ("Observability", [
            "PROMETHEUS_URL", "LOKI_URL",
            "LANGFUSE_ENABLED", "LANGFUSE_HOST",
        ]),
    ]
    print(_bold(f"\n  Existing configuration found: {_CONFIG_FILE}"))
    for section_name, keys in sections:
        present = [(k, cfg[k]) for k in keys if cfg.get(k)]
        if not present:
            continue
        divider = "─" * max(1, 28 - len(section_name))
        print(f"\n  {_dim('─── ' + section_name + ' ' + divider)}")
        for k, v in present:
            print(f"    {k:<40} {_dim(_mask(k, v))}")
    print()


# ── Kind cluster + sample workloads ──────────────────────────────────────────

_SAMPLE_MANIFEST = """
apiVersion: v1
kind: Namespace
metadata:
  name: demo
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: nginx
  namespace: demo
spec:
  replicas: 2
  selector:
    matchLabels:
      app: nginx
  template:
    metadata:
      labels:
        app: nginx
    spec:
      containers:
      - name: nginx
        image: nginx:alpine
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: nginx
  namespace: demo
spec:
  selector:
    app: nginx
  ports:
  - port: 80
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: httpbin
  namespace: demo
spec:
  replicas: 1
  selector:
    matchLabels:
      app: httpbin
  template:
    metadata:
      labels:
        app: httpbin
    spec:
      containers:
      - name: httpbin
        image: kennethreitz/httpbin
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: httpbin
  namespace: demo
spec:
  selector:
    app: httpbin
  ports:
  - port: 80
"""


_DEMO_RCA_MANIFEST = """
apiVersion: v1
kind: Namespace
metadata:
  name: demo-rca
---
# Scenario 1: CrashLoopBackOff — container exits with error immediately
apiVersion: apps/v1
kind: Deployment
metadata:
  name: crash-loop
  namespace: demo-rca
  labels:
    scenario: crashloop
spec:
  replicas: 1
  selector:
    matchLabels:
      app: crash-loop
  template:
    metadata:
      labels:
        app: crash-loop
        scenario: crashloop
    spec:
      containers:
      - name: crash-loop
        image: busybox:latest
        command: ["/bin/sh", "-c", "echo 'FATAL: database connection refused'; exit 1"]
---
# Scenario 2: OOMKilled — memory limit too low for the workload
apiVersion: apps/v1
kind: Deployment
metadata:
  name: oom-killer
  namespace: demo-rca
  labels:
    scenario: oomkilled
spec:
  replicas: 1
  selector:
    matchLabels:
      app: oom-killer
  template:
    metadata:
      labels:
        app: oom-killer
        scenario: oomkilled
    spec:
      containers:
      - name: oom-killer
        image: busybox:latest
        command: ["/bin/sh", "-c", "dd if=/dev/zero bs=1M count=200 | tail"]
        resources:
          limits:
            memory: "10Mi"
---
# Scenario 3: ImagePullBackOff — image tag does not exist on Docker Hub
apiVersion: apps/v1
kind: Deployment
metadata:
  name: bad-image
  namespace: demo-rca
  labels:
    scenario: imagepull
spec:
  replicas: 1
  selector:
    matchLabels:
      app: bad-image
  template:
    metadata:
      labels:
        app: bad-image
        scenario: imagepull
    spec:
      containers:
      - name: bad-image
        image: nginx:version-does-not-exist-99999
---
# Scenario 4: Pending — requests more CPU/RAM than any node has
apiVersion: apps/v1
kind: Deployment
metadata:
  name: resource-hog
  namespace: demo-rca
  labels:
    scenario: pending
spec:
  replicas: 1
  selector:
    matchLabels:
      app: resource-hog
  template:
    metadata:
      labels:
        app: resource-hog
        scenario: pending
    spec:
      containers:
      - name: resource-hog
        image: nginx:alpine
        resources:
          requests:
            cpu: "100"
            memory: "100Gi"
---
# Scenario 5: No endpoints — service selector does not match any pods
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api-server
  namespace: demo-rca
  labels:
    scenario: noendpoints
spec:
  replicas: 2
  selector:
    matchLabels:
      app: api-server
  template:
    metadata:
      labels:
        app: api-server
        scenario: noendpoints
    spec:
      containers:
      - name: api-server
        image: nginx:alpine
        ports:
        - containerPort: 80
---
apiVersion: v1
kind: Service
metadata:
  name: api-server
  namespace: demo-rca
spec:
  selector:
    app: api-server-v2   # intentionally wrong — no pods match
  ports:
  - port: 80
"""


def _run_quietly(cmd: list[str], timeout: int = 300) -> tuple[bool, str]:
    """Run a command and say whether it worked — never raises, never prints.

    ``subprocess.run(..., check=False)`` with the result thrown away is the shape that lets a
    command print a success line for work that failed; every caller here needs the returncode,
    and several also need what the tool said in order to be useful about it. A missing binary
    or a hung call is a failure like any other, not a traceback out of a best-effort helper.
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{cmd[0]}: {exc}"
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()


def _get_kind_node_ip() -> str:
    try:
        result = subprocess.run(
            ["kubectl", "get", "nodes", "-o",
             "jsonpath={.items[0].status.addresses[?(@.type==\"InternalIP\")].address}"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def _setup_observability() -> None:
    """Install Prometheus, Grafana, and Loki on the Kind cluster. Best-effort — never raises."""
    _ensure_tool("helm", _install_helm)

    print("\n  Setting up observability stack (Prometheus + Grafana + Loki)...")

    for name, url in [
        ("prometheus-community", "https://prometheus-community.github.io/helm-charts"),
        ("grafana",              "https://grafana.github.io/helm-charts"),
    ]:
        subprocess.run(["helm", "repo", "add", name, url],
                       capture_output=True, check=False)
    subprocess.run(["helm", "repo", "update"], capture_output=True, check=False)

    subprocess.run(["kubectl", "create", "namespace", "monitoring"],
                   capture_output=True, check=False)

    # Prometheus + Grafana — exposed via NodePort so the host can reach them
    print("  Installing Prometheus + Grafana (2-3 min) ...")
    prom_ok = subprocess.run([
        "helm", "upgrade", "--install", "kube-prometheus-stack",
        "prometheus-community/kube-prometheus-stack",
        "--namespace", "monitoring",
        "--set", "alertmanager.enabled=false",
        "--set", "prometheus.service.type=NodePort",
        "--set", "prometheus.service.nodePort=30090",
        "--set", "grafana.service.type=NodePort",
        "--set", "grafana.service.nodePort=30080",
        "--set", "prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false",
        "--wait", "--timeout", "5m",
    ], check=False).returncode == 0

    if prom_ok:
        print(f"  {_ok('✓')}  Prometheus + Grafana installed.")
    else:
        print(_warn("  ⚠  Prometheus/Grafana install failed — KubeIntellect still works without it."))
        print(_dim("     To retry: helm upgrade --install kube-prometheus-stack "
                   "prometheus-community/kube-prometheus-stack --namespace monitoring"))
        print(_dim("     Docs: https://github.com/prometheus-community/helm-charts"))

    # Loki (single binary, no auth) + Promtail for log collection
    print("  Installing Loki (log aggregation) ...")
    loki_ok = subprocess.run([
        "helm", "upgrade", "--install", "loki",
        "grafana/loki",
        "--namespace", "monitoring",
        "--set", "loki.auth_enabled=false",
        "--set", "loki.commonConfig.replication_factor=1",
        "--set", "loki.storage.type=filesystem",
        "--set", "loki.useTestSchema=true",
        "--set", "singleBinary.replicas=1",
        "--set", "read.replicas=0",
        "--set", "write.replicas=0",
        "--set", "backend.replicas=0",
        "--wait", "--timeout", "5m",
    ], check=False).returncode == 0

    if loki_ok:
        # Patch loki service to NodePort so the host can reach it
        subprocess.run([
            "kubectl", "patch", "svc", "loki", "-n", "monitoring",
            "-p", ('{"spec":{"type":"NodePort","ports":[{"port":3100,"targetPort":3100,'
                   '"nodePort":30100,"protocol":"TCP","name":"http-metrics"}]}}'),
        ], capture_output=True, check=False)
        print(f"  {_ok('✓')}  Loki installed.")
    else:
        print(_warn("  ⚠  Loki install failed — KubeIntellect still works without it."))
        print(_dim("     To retry: helm upgrade --install loki grafana/loki --namespace monitoring"))
        print(_dim("     Docs: https://grafana.com/docs/loki/latest/setup/install/helm/"))

    print("  Installing Grafana Alloy (log shipper) ...")
    # Add Alloy repo if not already present
    subprocess.run(["helm", "repo", "add", "grafana", "https://grafana.github.io/helm-charts"],
                   capture_output=True, check=False)
    subprocess.run(["helm", "repo", "update"], capture_output=True, check=False)
    alloy_ok = subprocess.run([
        "helm", "upgrade", "--install", "alloy",
        "grafana/alloy",
        "--namespace", "monitoring",
        "--set", "alloy.configMap.content=logging { level = \"info\" format = \"logfmt\" }\nloki.write \"default\" { endpoint { url = \"http://loki:3100/loki/api/v1/push\" } }",
        "--wait", "--timeout", "3m",
    ], check=False).returncode == 0

    if alloy_ok:
        print(f"  {_ok('✓')}  Grafana Alloy installed (shipping logs → Loki).")
    else:
        print(_warn("  ⚠  Alloy install failed — logs won't be collected, but Loki queries still work."))
        print(_dim("     To retry: helm upgrade --install alloy grafana/alloy --namespace monitoring"))

    node_ip = _get_kind_node_ip()
    if not node_ip:
        print(_warn("  ⚠  Could not detect Kind node IP — set PROMETHEUS_URL / LOKI_URL manually."))
        return

    prom_url    = f"http://{node_ip}:30090"
    loki_url    = f"http://{node_ip}:30100"
    grafana_url = f"http://{node_ip}:30080"

    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    additions = ""
    if prom_ok and "PROMETHEUS_URL=" not in existing:
        additions += f"PROMETHEUS_URL={prom_url}\n"
    if loki_ok and "LOKI_URL=" not in existing:
        additions += f"LOKI_URL={loki_url}\n"
    if prom_ok and "GRAFANA_URL=" not in existing:
        additions += f"GRAFANA_URL={grafana_url}\n"
    if additions:
        if existing and not existing.endswith("\n"):
            additions = "\n" + additions
        with _CONFIG_FILE.open("a", encoding="utf-8") as f:
            f.write(additions)

    if prom_ok:
        print(f"  {_ok('✓')}  Prometheus: {prom_url}")
        print(f"  {_ok('✓')}  Grafana:    {grafana_url}  {_dim('(user: admin / pass: prom-operator)')}")
    if loki_ok:
        print(f"  {_ok('✓')}  Loki:       {loki_url}")


def _setup_demo_rca() -> None:
    """Deploy intentionally broken workloads for RCA practice. Best-effort — never raises."""
    print("\n  Creating RCA demo scenarios in namespace 'demo-rca' ...")
    import tempfile
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(_DEMO_RCA_MANIFEST)
            manifest_path = f.name
        applied, detail = _run_quietly(["kubectl", "apply", "-f", manifest_path])
        Path(manifest_path).unlink(missing_ok=True)
        if not applied:
            print(_warn("  ⚠  kubectl would not apply the RCA scenarios — none were created."))
            if detail:
                print(_dim(f"     kubectl: {detail}"))
            print(_dim("     Run 'kubeintellect kind-setup' later to retry."))
            return

        print(f"  {_ok('✓')}  5 RCA scenarios deployed to namespace 'demo-rca':\n")
        rows = [
            ("crash-loop",   "CrashLoopBackOff", "container exits with non-zero code"),
            ("oom-killer",   "OOMKilled",         "memory limit too low"),
            ("bad-image",    "ImagePullBackOff",  "image tag does not exist"),
            ("resource-hog", "Pending",           "requests 100 CPU / 100 Gi"),
            ("api-server",   "No endpoints",      "service selector does not match pods"),
        ]
        for name, state, reason in rows:
            print(f"    {name:<16} {_warn(state):<22} {_dim(reason)}")
        print()
        print(f"  {_dim('Try asking KubeIntellect:')}")
        print(f"  {_dim('  → \"what pods are broken in the demo-rca namespace?\"')}")
        print(f"  {_dim('  → \"why is crash-loop crashing and how do I fix it?\"')}")
        print(f"  {_dim('  → \"why is resource-hog pending?\"')}")
        print(f"  {_dim('  → \"why does the api-server service have no endpoints?\"')}")
    except Exception as exc:
        print(_warn(f"  ⚠  Could not create RCA demo scenarios: {exc}"))
        print(_dim("     Run 'kubeintellect kind-setup' later to retry."))


def _setup_kind_with_samples() -> None:
    _ensure_tool("kind", _install_kind)
    _ensure_tool("kubectl", _install_kubectl)

    print("\n  Creating 1-node Kind cluster 'kubeintellect' ...")
    result = subprocess.run(
        ["kind", "create", "cluster", "--name", "kubeintellect"],
        check=False,
    )
    if result.returncode != 0:
        print(_err("  Failed to create Kind cluster — run 'kubeintellect kind-setup' manually."))
        return
    print(f"  {_ok('✓')}  Cluster created.")

    # Update kubeconfig path in our config
    kube_path = str(Path.home() / ".kube" / "config")
    existing_text = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    lines = [l for l in existing_text.splitlines(keepends=True)
             if not l.startswith("KUBECONFIG_PATH=")]
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(f"KUBECONFIG_PATH={kube_path}\n")
    _CONFIG_FILE.write_text("".join(lines), encoding="utf-8")

    # Deploy sample workloads
    print("  Deploying sample workloads (nginx × 2, httpbin × 1) in namespace 'demo' ...")
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        f.write(_SAMPLE_MANIFEST)
        manifest_path = f.name
    applied, detail = _run_quietly(["kubectl", "apply", "-f", manifest_path])
    Path(manifest_path).unlink(missing_ok=True)
    if applied:
        print(f"  {_ok('✓')}  Sample pods deployed. Try asking: 'list pods in demo namespace'")
    else:
        print(_warn("  ⚠  kubectl would not apply the sample workloads — namespace 'demo' is empty."))
        if detail:
            print(_dim(f"     kubectl: {detail}"))


# ── systemd user service ──────────────────────────────────────────────────────

_SERVICE_NAME = "kubeintellect"
_SERVICE_DIR  = Path.home() / ".config" / "systemd" / "user"
_SERVICE_FILE = _SERVICE_DIR / f"{_SERVICE_NAME}.service"


def _systemd_available() -> bool:
    """Third of a family: a predicate named "available" must not raise because the thing is
    absent. `systemctl` does not exist in a container, on macOS, or on a non-systemd Linux,
    and the exec raised `FileNotFoundError` before any return code existed — which escaped
    out of `kubeintellect init` *after* it had printed "Setup complete" and written both
    `.env` files. Measured on a clean `python:3.12-slim` container, 2026-08-29, and
    identical in shape to `_docker_available()` below. A wedged systemd trips the timeout
    instead; every one of these means "no service manager here".
    """
    try:
        return subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True,
            timeout=5,
        ).returncode in (0, 1)  # 0=running, 1=degraded — both mean systemd is present
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False


def _service_installed() -> bool:
    return _SERVICE_FILE.exists()


class _ServiceInstall(NamedTuple):
    """Whether systemd actually took the unit, and what it said if it did not."""
    ok: bool
    detail: str


def _install_service() -> _ServiceInstall:
    """Write the unit and ask systemd to enable it. Reports what happened; never raises.

    Both systemctl calls used to run with `check=False, capture_output=True` — return code
    discarded, stderr swallowed — and every caller then printed "Service installed — server will
    start automatically on login." The most common failure is not exotic: over SSH with no login
    session, `systemctl --user` answers "Failed to connect to bus" and enables nothing. The user
    is told the server starts on login; it does not, and the message that said so is gone.
    """
    kubeintellect_bin = subprocess.run(
        ["which", "kubeintellect"], capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip() or str(Path(sys.executable).parent / "kubeintellect")

    _SERVICE_DIR.mkdir(parents=True, exist_ok=True)
    # `EnvironmentFile=-` — the leading dash makes a missing file non-fatal. Without it a
    # `kubeintellect service install` run before `kubeintellect init` produces a unit that can
    # never start ("Failed to load environment files"), and `serve` reads this same file itself.
    _SERVICE_FILE.write_text(f"""\
[Unit]
Description=KubeIntellect AI Server
After=network.target

[Service]
ExecStart={kubeintellect_bin} serve
Restart=on-failure
RestartSec=5
EnvironmentFile=-{_CONFIG_FILE}

[Install]
WantedBy=default.target
""", encoding="utf-8")
    for command in (
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", _SERVICE_NAME],
    ):
        try:
            proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _ServiceInstall(False, f"{' '.join(command)}: {exc}")
        if proc.returncode != 0:
            return _ServiceInstall(False, (proc.stderr or proc.stdout).strip())
    return _ServiceInstall(True, "")


def _print_service_failure(result: _ServiceInstall) -> None:
    """Say what failed, in systemd's own words, and what to do about it."""
    print(_err("  ✗  The unit file was written, but systemd would not enable it."))
    if result.detail:
        print(_dim(f"     systemctl: {result.detail}"))
    print(_dim(f"     unit: {_SERVICE_FILE}"))
    print(_dim("     Over SSH this usually means there is no user session bus. Either run"))
    print(_dim(f"       loginctl enable-linger {os.environ.get('USER', '$USER')}"))
    print(_dim("     and retry, or skip the service and run: kubeintellect serve"))


def _uninstall_service() -> _ServiceInstall:
    """Remove the unit, reporting whether systemd actually stopped the service.

    The unit file goes either way — leaving it behind after a refused ``disable`` would make a
    later ``service install`` look like a no-op. But a refused ``disable`` means a server that
    is *still running*, which the caller must not report as removed.
    """
    disabled, detail = _run_quietly(["systemctl", "--user", "disable", "--now", _SERVICE_NAME])
    _SERVICE_FILE.unlink(missing_ok=True)
    reloaded, reload_detail = _run_quietly(["systemctl", "--user", "daemon-reload"])
    if disabled and reloaded:
        return _ServiceInstall(True, "")
    return _ServiceInstall(False, detail or reload_detail)


def cmd_service(args: argparse.Namespace) -> None:
    """Manage the kubeintellect background service."""
    action = args.action
    if action == "install":
        result = _install_service()
        if not result.ok:
            _print_service_failure(result)
            sys.exit(1)
        print(_ok("✓  Service installed — server will start automatically on login."))
    elif action == "uninstall":
        result = _uninstall_service()
        if not result.ok:
            print(_err("  ✗  The unit file was removed, but systemd would not disable the service."))
            if result.detail:
                print(_dim(f"     systemctl: {result.detail}"))
            print(_dim("     A server started by the old unit may still be running. Check with:"))
            print(_dim(f"       systemctl --user status {_SERVICE_NAME}"))
            sys.exit(1)
        print(_ok("✓  Service removed."))
    elif action == "start":
        proc = subprocess.run(["systemctl", "--user", "start", _SERVICE_NAME])
        if proc.returncode != 0:
            sys.exit(proc.returncode)
    elif action == "stop":
        proc = subprocess.run(["systemctl", "--user", "stop", _SERVICE_NAME])
        if proc.returncode != 0:
            sys.exit(proc.returncode)
    elif action == "status":
        subprocess.run(["systemctl", "--user", "status", _SERVICE_NAME])
    elif action == "logs":
        subprocess.run(["journalctl", "--user", "-u", _SERVICE_NAME, "-f", "--no-pager"])


# ── start server in background + hand off to kq ──────────────────────────────

def _open_kq() -> None:
    import socket
    import time
    for i in range(45):
        try:
            with socket.create_connection(("127.0.0.1", 8000), timeout=1):
                break
        except OSError:
            if i == 0:
                print("  Waiting for server", end="", flush=True)
            print(".", end="", flush=True)
            time.sleep(1)
    else:
        print(f"\n  {_warn('Server did not start in time.')}")
        print("  Check logs: kubeintellect service logs")
        return
    print(f"\n  {_ok('✓')}  Server is ready at http://localhost:8000\n")
    kq_bin = Path(sys.executable).parent / "kq"
    if kq_bin.exists():
        os.execv(str(kq_bin), [str(kq_bin)])
    else:
        print(f"  {_warn('kq not found.')} Run: pip install kube-q")


def _start_server_and_open_kq() -> None:
    _ensure_database()
    log_file = _CONFIG_DIR / "server.log"
    print(f"\n  Starting server in background (logs → {log_file}) ...")
    with log_file.open("a", encoding="utf-8") as lf:
        subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning"],
            stdout=lf, stderr=lf,
        )
    _open_kq()


# ── init — where to find each value ──────────────────────────────────────────

_HELP = {
    "OPENAI_API_KEY":               "platform.openai.com → API keys",
    "AZURE_OPENAI_API_KEY":         "Azure Portal → your OpenAI resource → Keys and Endpoint → KEY 1",
    "AZURE_OPENAI_ENDPOINT":        "Azure Portal → your OpenAI resource → Keys and Endpoint → Endpoint",
    "AZURE_COORDINATOR_DEPLOYMENT": "Azure AI Foundry → Deployments — your gpt-4o deployment name",
    "AZURE_SUBAGENT_DEPLOYMENT":    "Azure AI Foundry → Deployments — your gpt-4o-mini deployment name",
    "OPENAI_COORDINATOR_MODEL":     "platform.openai.com/docs/models (e.g. gpt-4o, gpt-4.1)",
    "OPENAI_SUBAGENT_MODEL":        "platform.openai.com/docs/models (e.g. gpt-4o-mini, gpt-4.1-mini)",
    "DATABASE_URL":                 "format: postgresql://user:password@host:5432/dbname",
    "POSTGRES_PASSWORD":            "any secure password — used only for the local postgres container",
    "PROMETHEUS_URL":               "e.g. http://kube-prometheus-stack-prometheus.monitoring:9090",
    "LOKI_URL":                     "e.g. http://loki.monitoring.svc.cluster.local:3100",
    "LANGFUSE_HOST":                "your Langfuse URL — langfuse.com or self-hosted instance",
    "KUBECONFIG_PATH":              "usually ~/.kube/config — check: kubectl config view --minify",
}


# Example text that earlier versions of `init` wrote as live values. A line holding exactly
# this was never the user's own setting.
_EXAMPLE_VALUES = {
    "OPENAI_API_KEY": "sk-proj-...",
    "AZURE_OPENAI_API_KEY": "your-key",
    "AZURE_OPENAI_ENDPOINT": "https://your-resource.openai.azure.com/",
    "DATABASE_URL": "postgresql://user:pass@localhost:5432/kubeintellect",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-...",
    "LANGFUSE_SECRET_KEY": "sk-lf-...",
}


def _env_setting(line: str) -> tuple[str, str] | None:
    """The (key, value) an env-file line sets, or None for a comment or a blank line."""
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, _, value = line.partition("=")
    key = key.strip().removeprefix("export ").strip()
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return (key, value) if key else None


def _env_settings(path: Path) -> dict[str, str]:
    return dict(filter(None, map(_env_setting, path.read_text(encoding="utf-8").splitlines())))


def _update_env_text(text: str, updates: dict[str, str], removed: set[str]) -> str:
    """Change only the named settings in an env file; every other line stays byte for byte.

    A line whose value already equals the update is kept as the user wrote it (quotes,
    `export`). A key in `removed` is commented out, unless `updates` gives it a new value.
    """
    out: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines(keepends=True):
        setting = _env_setting(line)
        if setting is not None:
            key, value = setting
            if key in updates:
                seen.add(key)
                if value != updates[key]:
                    line = f"{key}={updates[key]}\n"
            elif key in removed:
                line = f"# {key}=\n"
        out.append(line)
    missing = [f"{key}={value}\n" for key, value in updates.items() if key not in seen]
    if missing and out and not out[-1].endswith("\n"):
        out.append("\n")
    return "".join(out + missing)


def _database_is_chosen(settings: dict[str, str]) -> bool:
    """True when the config file already says which database to use."""
    return bool(
        settings.get("DATABASE_URL")
        or settings.get("POSTGRES_PASSWORD")
        or "USE_SQLITE" in settings
        or settings.get("POSTGRES_HOST", "localhost") not in ("", "localhost")
    )


def cmd_init(_args: argparse.Namespace) -> None:
    """Interactively create or update ~/.kubeintellect/.env."""
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    existing: dict[str, str] = {}

    # Load in priority order: env vars → local .env → existing config ──────────
    # Lower-priority sources fill in only what's not already set
    _WATCHED_KEYS = (
        "LLM_PROVIDER",
        "OPENAI_API_KEY", "OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL",
        "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT",
        "AZURE_COORDINATOR_DEPLOYMENT", "AZURE_SUBAGENT_DEPLOYMENT",
        "DATABASE_URL", "POSTGRES_HOST", "POSTGRES_PASSWORD",
        "KUBECONFIG_PATH",
        "PROMETHEUS_URL", "LOKI_URL", "LANGFUSE_HOST", "LANGFUSE_ENABLED",
        "KUBEINTELLECT_ADMIN_KEYS", "KUBEINTELLECT_OPERATOR_KEYS", "KUBEINTELLECT_READONLY_KEYS",
    )
    # 1. existing kubeintellect config (highest priority)
    had_config = _CONFIG_FILE.exists()
    if had_config:
        existing = {k: v for k, v in _env_settings(_CONFIG_FILE).items()
                    if _EXAMPLE_VALUES.get(k) != v}
    # 2. local .env in cwd
    _local_env = Path(".env")
    if _local_env.exists():
        _local: dict[str, str] = {}
        _load_dotenv_dict(_local_env, _local)
        for k in _WATCHED_KEYS:
            if k not in existing and _local.get(k):
                existing[k] = _local[k]
    # 3. shell environment variables
    for k in _WATCHED_KEYS:
        if k not in existing and os.environ.get(k):
            existing[k] = os.environ[k]

    if _CONFIG_FILE.exists():
        _print_config_summary(existing)
        issues = _validate_config(existing)
        if issues:
            print(_warn("  Existing configuration has issues — the wizard will help you fix them.\n"))
            _print_issues(issues)
        else:
            print(_ok("  ✓  Configuration looks healthy. Press Enter to keep current values.\n"))
    else:
        print(_bold("\n  KubeIntellect — first-time setup\n"))
        if any(existing.get(k) for k in ("OPENAI_API_KEY", "AZURE_OPENAI_API_KEY")):
            print(_dim("  Found API keys in your environment — press Enter to use them.\n"))
        else:
            print("  This wizard creates ~/.kubeintellect/.env with your settings.")
            print("  Press Ctrl+C at any time to cancel without saving.\n")

    def _ask(prompt: str, key: str, default: str = "", help_text: str = "") -> str:
        current = existing.get(key, default)
        display = f" [{_dim(_mask(key, current))}]" if current else ""
        hint = f"\n    {_dim('→  ' + help_text)}" if help_text else ""
        value = input(f"  {prompt}{display}{hint}\n  > ").strip()
        return value or current

    # A key copied from our docs, or the placeholder an earlier `init` wrote as a real value,
    # is public: never carry it over, and never let it decide the access level.
    from app.core.public_keys import is_public_api_key

    role_vars = ("KUBEINTELLECT_SUPERADMIN_KEYS", "KUBEINTELLECT_ADMIN_KEYS",
                 "KUBEINTELLECT_OPERATOR_KEYS", "KUBEINTELLECT_READONLY_KEYS",
                 "KUBEINTELLECT_DASHBOARD_KEYS")
    public_roles: set[str] = set()  # roles whose value held a published key
    for var in role_vars:
        parts = [k for k in (part.strip() for part in existing.get(var, "").split(",")) if k]
        own = [k for k in parts if not is_public_api_key(k)]
        if own != parts:
            public_roles.add(var)
            existing[var] = ",".join(own)
        if not own:
            existing.pop(var, None)

    for k, example in _EXAMPLE_VALUES.items():  # the same text from ./.env or the shell
        if existing.get(k) == example:
            del existing[k]

    # kubectl check — install automatically if missing ────────────────────────
    if subprocess.run(["which", "kubectl"], capture_output=True).returncode != 0:
        # Not required: kubectl is how the server talks to a cluster, and `init` only writes
        # configuration. `status` already reports a missing kubectl as a warning, so failing
        # to fetch it must not stop the wizard from saving the settings the user came to set.
        _ensure_tool("kubectl", _install_kubectl, required=False)

    # LLM provider ─────────────────────────────────────────────────────────────
    print(f"\n  {_bold('LLM Provider')}")
    print("    1  OpenAI        (api.openai.com)")
    print("    2  Azure OpenAI  (your own Azure deployment)")
    current_provider = existing.get("LLM_PROVIDER", "openai").strip().lower()
    local = current_provider == "local"  # configured by hand; offer to keep it
    if local:
        print("    3  Local         (keep your self-hosted endpoint)")
    current_choice = {"azure": "2", "local": "3"}.get(current_provider, "1")
    options = "1/2/3" if local else "1/2"
    choice = input(f"\n  Choose [{options}] [{current_choice}]: ").strip() or current_choice
    if local and choice == "3":
        provider = "local"
    else:
        provider = "openai" if choice != "2" else "azure"
    lines: list[str] = [f"LLM_PROVIDER={provider}\n"]

    if provider == "openai":
        print()
        api_key = _ask("OPENAI_API_KEY:", "OPENAI_API_KEY", help_text=_HELP["OPENAI_API_KEY"])
        lines += [
            f"OPENAI_API_KEY={api_key}\n",
            f"OPENAI_COORDINATOR_MODEL={existing.get('OPENAI_COORDINATOR_MODEL', 'gpt-4o')}\n",
            f"OPENAI_SUBAGENT_MODEL={existing.get('OPENAI_SUBAGENT_MODEL', 'gpt-4o-mini')}\n",
        ]
    elif provider == "azure":
        print()
        api_key = _ask("AZURE_OPENAI_API_KEY:", "AZURE_OPENAI_API_KEY",
                       help_text=_HELP["AZURE_OPENAI_API_KEY"])
        endpoint = _ask("AZURE_OPENAI_ENDPOINT (https://...):", "AZURE_OPENAI_ENDPOINT",
                        help_text=_HELP["AZURE_OPENAI_ENDPOINT"])
        lines += [
            f"AZURE_OPENAI_API_KEY={api_key}\n",
            f"AZURE_OPENAI_ENDPOINT={endpoint}\n",
            f"AZURE_COORDINATOR_DEPLOYMENT={existing.get('AZURE_COORDINATOR_DEPLOYMENT', 'gpt-4o')}\n",
            f"AZURE_SUBAGENT_DEPLOYMENT={existing.get('AZURE_SUBAGENT_DEPLOYMENT', 'gpt-4o-mini')}\n",
        ]

    # Kubernetes cluster — detect before deciding access level ───────────────
    kube_path = Path("~/.kube/config").expanduser()
    kind_created = False
    if not kube_path.exists():
        print(_warn("\n  No Kubernetes cluster found (~/.kube/config missing)."))
        ans = input("  Create a local Kind cluster with sample workloads? [Y/n]: ").strip().lower()
        if ans not in ("n", "no"):
            _setup_kind_with_samples()
            kind_created = True

            ans = input("  Install observability stack (Prometheus, Grafana, Loki)? [Y/n]: ").strip().lower()
            if ans not in ("n", "no"):
                _setup_observability()

            ans = input("  Create RCA demo scenarios (broken pods to practice root-cause analysis)? [Y/n]: ").strip().lower()
            if ans not in ("n", "no"):
                _setup_demo_rca()

    # Access level — a key you already hold keeps its role; else admin for Kind/test,
    # and ask for existing clusters ───────────────────────────────────────────
    if existing.get("KUBEINTELLECT_ADMIN_KEYS"):
        access_level = "admin"
    elif existing.get("KUBEINTELLECT_OPERATOR_KEYS"):
        access_level = "operator"
    elif existing.get("KUBEINTELLECT_READONLY_KEYS"):
        access_level = "readonly"
    elif kind_created or not kube_path.exists():
        # Local test cluster — full access is safe
        access_level = "admin"
    else:
        print(f"\n  {_bold('Access level for this cluster:')}")
        print("    1  admin     — full access, all operations (dev/test clusters)")
        print("    2  operator  — create, scale, apply; no deletes or drains")
        print("    3  readonly  — queries only, no changes  " + _dim("← recommended for production"))
        lvl = input("\n  Choose [1/2/3] [3]: ").strip() or "3"
        access_level = {"1": "admin", "2": "operator"}.get(lvl, "readonly")

    existing_key = (
        existing.get("KUBEINTELLECT_ADMIN_KEYS") or
        existing.get("KUBEINTELLECT_OPERATOR_KEYS") or
        existing.get("KUBEINTELLECT_READONLY_KEYS") or ""
    )
    prefix = {"admin": "ki-admin", "operator": "ki-op", "readonly": "ki-ro"}[access_level]
    user_key = existing_key or f"{prefix}-{secrets.token_hex(10)}"
    env_var  = {"admin": "KUBEINTELLECT_ADMIN_KEYS",
                "operator": "KUBEINTELLECT_OPERATOR_KEYS",
                "readonly": "KUBEINTELLECT_READONLY_KEYS"}[access_level]
    lines.append(f"{env_var}={user_key}\n")

    # Kubeconfig — use default silently, only keep existing override ───────────
    kube = existing.get("KUBECONFIG_PATH", "~/.kube/config")
    lines.append(f"KUBECONFIG_PATH={kube}\n")

    # `_setup_observability()` appends the DETECTED node IP to the config file, but it runs
    # *after* `existing` was loaded at the top of this function -- so without re-reading, that
    # append is discarded by the template write below and replaced with a hardcoded guess. The
    # guess is right often enough on a default `kind` bridge (172.18.0.2) that the bug hides.
    if _CONFIG_FILE.exists():
        _written = _env_settings(_CONFIG_FILE)
        for _k in ("PROMETHEUS_URL", "LOKI_URL", "GRAFANA_URL"):
            if _written.get(_k):
                existing[_k] = _written[_k]

    # Collect all values into a single dict, then write a fully-commented env file
    final: dict[str, str] = {}
    # Parse what the wizard built so far
    for raw in lines:
        raw = raw.strip()
        if raw and "=" in raw and not raw.startswith("#"):
            k, _, v = raw.partition("=")
            final[k.strip()] = v.strip()
    # Carry over database + observability from existing config
    for k in ("DATABASE_URL", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB",
               "POSTGRES_USER", "POSTGRES_PASSWORD", "USE_SQLITE",
               "PROMETHEUS_URL", "LOKI_URL", "GRAFANA_URL",
               "LANGFUSE_ENABLED", "LANGFUSE_HOST",
               "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        if existing.get(k) and k not in final:
            final[k] = existing[k]

    def _v(key: str, default: str = "") -> str:
        return final.get(key, default)

    def _line(key: str, default: str = "", comment: str = "", hint: str = "") -> str:
        """Return a KEY=value line (active) or # KEY=hint line (commented out).
        Comments go on a separate line above — never inline — so they are not
        parsed as part of the value.

        `default` is a real value and makes the line ACTIVE; `hint` is example text shown
        only on the commented-out line. Keep them apart: passing an example URL as `default`
        writes it as configuration, which is how every install ended up declaring a
        Prometheus at 172.18.0.2 it had never installed."""
        val = _v(key, default)
        c = f"# {comment}\n" if comment else ""
        if val:
            return f"{c}{key}={val}\n"
        return f"# {key}={hint or default or comment or ''}\n"

    env_content = f"""\
# KubeIntellect configuration
# ──────────────────────────────────────────────────────────────────────────────
# Docs & support:  https://kubeintellect.com
# GitHub:          https://github.com/mskazemi/kubeintellect
# Contact:         mohsen.seyedkazemi@gmail.com
# ──────────────────────────────────────────────────────────────────────────────
# Edit values directly or use:  kubeintellect set KEY=VALUE
# Re-run wizard:                kubeintellect init
# Check status:                 kubeintellect status

# ── LLM Provider ──────────────────────────────────────────────────────────────
# Choose your AI provider: openai or azure
{_line("LLM_PROVIDER", "openai")}
# OpenAI — get key at https://platform.openai.com/api-keys
{_line("OPENAI_API_KEY", hint="sk-proj-...")}
# Main reasoning model (e.g. gpt-4o, gpt-4.1)
{_line("OPENAI_COORDINATOR_MODEL", "gpt-4o")}
# Faster/cheaper model for subagents (e.g. gpt-4o-mini, gpt-4.1-mini)
{_line("OPENAI_SUBAGENT_MODEL", "gpt-4o-mini")}
# Azure OpenAI — get key at Azure Portal → your resource → Keys and Endpoint
{_line("AZURE_OPENAI_API_KEY", hint="your-key")}
{_line("AZURE_OPENAI_ENDPOINT", hint="https://your-resource.openai.azure.com/")}
# Deployment names from Azure AI Foundry
{_line("AZURE_COORDINATOR_DEPLOYMENT", "gpt-4o")}
{_line("AZURE_SUBAGENT_DEPLOYMENT", "gpt-4o-mini")}

# ── Database ──────────────────────────────────────────────────────────────────
# USE_SQLITE=true — default for local/testing, no extra setup needed
# Set to false (or remove) to use PostgreSQL instead
{_line("USE_SQLITE", "true")}
# PostgreSQL — only needed when USE_SQLITE is not set
{_line("DATABASE_URL", hint="postgresql://user:pass@localhost:5432/kubeintellect")}
{_line("POSTGRES_HOST", "localhost")}
{_line("POSTGRES_PORT", "5432")}
{_line("POSTGRES_DB", "kubeintellect")}
{_line("POSTGRES_USER", "kubeintellect")}
{_line("POSTGRES_PASSWORD", "")}

# ── Kubernetes ────────────────────────────────────────────────────────────────
# Path to your kubeconfig file (default: ~/.kube/config)
{_line("KUBECONFIG_PATH", "~/.kube/config")}

# ── Authentication ────────────────────────────────────────────────────────────
# Comma-separated API keys per role. Leave unset for open access (dev only).
# Generate a key:  openssl rand -hex 20
# Full access — create, delete, scale, drain
{_line("KUBEINTELLECT_ADMIN_KEYS", hint="ki-admin-...")}
# Write access — create, scale, apply; no deletes or drains
{_line("KUBEINTELLECT_OPERATOR_KEYS", hint="ki-op-...")}
# Read-only — queries and describe only, no changes
{_line("KUBEINTELLECT_READONLY_KEYS", hint="ki-ro-...")}
# For a dashboard — can only read findings, digest, status and its own role
{_line("KUBEINTELLECT_DASHBOARD_KEYS", hint="ki-dash-...")}

# ── Observability (optional) ──────────────────────────────────────────────────
# Set automatically by 'kubeintellect init' when observability stack is installed
{_line("PROMETHEUS_URL", hint="http://<kind-node-ip>:30090")}
{_line("LOKI_URL", hint="http://<kind-node-ip>:30100")}
{_line("GRAFANA_URL", hint="http://<kind-node-ip>:30080")}

# ── Langfuse LLM tracing (optional) ──────────────────────────────────────────
# Sign up at https://cloud.langfuse.com or self-host
{_line("LANGFUSE_ENABLED", "false")}
{_line("LANGFUSE_HOST", hint="https://cloud.langfuse.com")}
{_line("LANGFUSE_PUBLIC_KEY", hint="pk-lf-...")}
{_line("LANGFUSE_SECRET_KEY", hint="sk-lf-...")}
"""
    if had_config:
        # A re-run edits the user's file. Rewriting it from the template would drop every
        # setting, comment and role key the wizard does not know about.
        text = _CONFIG_FILE.read_text(encoding="utf-8")
        on_disk = _env_settings(_CONFIG_FILE)
        removed = {k for k, v in on_disk.items() if _EXAMPLE_VALUES.get(k) == v}
        updates = {k: v for k, v in final.items() if v}
        for var in public_roles & on_disk.keys():
            if existing.get(var):
                updates[var] = existing[var]
            else:
                removed.add(var)
        env_content = _update_env_text(text, updates, removed)
    _CONFIG_FILE.write_text(env_content, encoding="utf-8")

    # Configure kube-q with the user key + local URL ───────────────────────────
    _kube_q_dir = Path.home() / ".kube-q"
    _kube_q_env = _kube_q_dir / ".env"
    _kube_q_dir.mkdir(parents=True, exist_ok=True)
    _kube_q_existing = _kube_q_env.read_text(encoding="utf-8") if _kube_q_env.exists() else ""
    _kube_q_lines = list(_kube_q_existing.splitlines(keepends=True))
    _kube_q_lines = [l for l in _kube_q_lines if not l.startswith(("KUBE_Q_URL=", "KUBE_Q_API_KEY="))]
    if _kube_q_lines and not _kube_q_lines[-1].endswith("\n"):
        _kube_q_lines[-1] += "\n"
    client_key = user_key.split(",")[0].strip()  # a role may hold a list of keys
    _kube_q_lines += ["KUBE_Q_URL=http://localhost:8000\n", f"KUBE_Q_API_KEY={client_key}\n"]
    _kube_q_env.write_text("".join(_kube_q_lines), encoding="utf-8")

    _level_label = {"admin": _err("admin  (full access)"),
                    "operator": _warn("operator  (no deletes/drains)"),
                    "readonly": _ok("readonly  (queries only)")}[access_level]
    print(f"\n  {_ok('✓')}  kubeintellect  {_CONFIG_FILE}")
    print(f"  {_ok('✓')}  kube-q         {_kube_q_env}")
    print(f"  {_ok('✓')}  Access level:  {_level_label}")
    # The key itself is printed once, in the closing banner, and only when this run created it.
    key_is_new = not existing_key
    shown_key = (
        _bold(user_key) if key_is_new
        else f"{_mask(env_var, user_key)}  {_dim('(unchanged — kept from ' + str(_CONFIG_FILE) + ')')}"
    )
    print(f"  {_ok('✓')}  API key:       {'generated — shown once, below' if key_is_new else 'kept'}")

    # Post-write validation ────────────────────────────────────────────────────
    written = _env_settings(_CONFIG_FILE)
    issues = _validate_config(written)
    if issues:
        print(_warn("\n  Issues detected in the saved configuration:\n"))
        _print_issues(issues)
        print(_dim(f"  Edit {_CONFIG_FILE} or re-run 'kubeintellect init' to fix them.\n"))
    else:
        print(f"  {_ok('✓')}  All required settings are present.\n")

    # An `error` here means the file just written cannot run KubeIntellect: no LLM key,
    # an endpoint that is not a URL, a DSN that is not a DSN. Printing "Setup complete"
    # under that, and then offering to install a login service and open `kq`, is the
    # wizard contradicting itself two lines apart — and `init && serve` proceeds, because
    # the exit code said 0. `kubeintellect status` has classified the *same* issue list
    # as an exit-1 failure since 2026-08-24; this reads the same classifier and must not
    # disagree with it about the same file.
    blocking = [issue for issue in issues if issue.level == "error"]
    if blocking:
        print(f"""
  {_err('── Setup INCOMPLETE ─────────────────────────────────────────────────────')}
  {_bold(str(len(blocking)))} setting(s) must be fixed before KubeIntellect can run:
  {', '.join(_bold(issue.field) for issue in blocking)}

  Your API key and config file were still written, so nothing is lost:
  API key:     {shown_key}
  Config file: {_CONFIG_FILE}

  {_dim("Edit the file (or re-run 'kubeintellect init'), then check with:")}
  {_dim('  kubeintellect status')}
  {_err('─────────────────────────────────────────────────────────────────────────')}
""")
        # Deliberately not offering to start anything. A server with no usable LLM
        # provider answers no question it is asked; a login service that starts it
        # every morning makes that permanent.
        sys.exit(1)

    print(f"""
  {_bold('── Setup complete ───────────────────────────────────────────────────────')}
  API key:     {shown_key}
  Config file: {_CONFIG_FILE}
  {_bold('─────────────────────────────────────────────────────────────────────────')}
""")

    # Resolve database mode now so the systemd service starts without prompting ──
    # Not over a choice already in the file: this reads the environment only, and would
    # add USE_SQLITE=true to a file that points at PostgreSQL.
    if not (had_config and _database_is_chosen(written)):
        _ensure_database()

    # Offer systemd service so kq works on every new terminal automatically ────
    if _systemd_available():
        if _service_installed():
            print(f"  {_ok('✓')}  Background service already installed — server starts automatically on login.")
        else:
            ans = input("  Install as background service? (server starts automatically on login) [Y/n]: ").strip().lower()
            if ans not in ("n", "no"):
                result = _install_service()
                if result.ok:
                    print(f"  {_ok('✓')}  Service installed. After this, just open a terminal and run: kq\n")
                    _open_kq()
                    return
                # Falling through matters: the old code printed ✓ and opened kq against a
                # server that was never started, having skipped the fallback below.
                _print_service_failure(result)
                print(_dim("     Starting the server for this session instead.\n"))

    # Fallback: start server in background for this session only ───────────────
    ans = input("  Start server and open kq now? [Y/n]: ").strip().lower()
    if ans not in ("n", "no"):
        _start_server_and_open_kq()


def _print_compose_help() -> None:
    print(f"""
  {_bold('── Docker Compose quick start ───────────────────────────────────────────')}

  Core only (KubeIntellect + postgres):
    docker compose up -d

  With Prometheus + Grafana + Loki:
    docker compose --profile monitoring up -d
    # Then set in ~/.kubeintellect/.env:
    #   PROMETHEUS_URL=http://localhost:9090
    #   LOKI_URL=http://localhost:3100

  With Langfuse LLM tracing:
    docker compose --profile tracing up -d
    # Visit http://localhost:3001 → create account → copy API keys
    # Then set in ~/.kubeintellect/.env:
    #   LANGFUSE_ENABLED=true
    #   LANGFUSE_HOST=http://localhost:3001
    #   LANGFUSE_PUBLIC_KEY=pk-lf-...
    #   LANGFUSE_SECRET_KEY=sk-lf-...

  Everything:
    docker compose --profile monitoring --profile tracing up -d

  {_bold('─────────────────────────────────────────────────────────────────────────')}
""")


def _print_manual_help(admin_key: str) -> None:
    kubectl_ok = subprocess.run(["which", "kubectl"], capture_output=True).returncode == 0
    print(f"\n  {_bold('── Next steps ───────────────────────────────────────────────────────────')}\n")
    if not kubectl_ok:
        print("  0. Install kubectl:")
        print("       # Linux:")
        print('       curl -LO "https://dl.k8s.io/release/$(curl -sL https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"')
        print("       chmod +x kubectl && sudo mv kubectl /usr/local/bin/kubectl")
        print("       # macOS: brew install kubectl\n")
    print("  1. Initialize the database schema:")
    print("       kubeintellect db-init\n")
    print("  2. Start the server:")
    print("       kubeintellect serve\n")
    print("  3. Connect with kube-q:")
    print("       pipx install kube-q   # or: pip install kube-q")
    print(f"       KUBE_Q_API_KEY={admin_key} kq\n")
    print(f"  {_bold('─────────────────────────────────────────────────────────────────────────')}\n")


# ── database auto-detection ───────────────────────────────────────────────────

def _postgres_reachable() -> bool:
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = int(os.environ.get("POSTGRES_PORT", "5432"))
    try:
        import socket
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _docker_available() -> bool:
    # A predicate named "available" must not raise because the thing is
    # unavailable. On a machine with no Docker at all, `subprocess.run` raises
    # FileNotFoundError before it can report a return code, and that escaped
    # all the way out of `kubeintellect init` — after the wizard had already
    # printed "Setup complete". Measured on a clean Ubuntu 24.04 VM, 2026-08-29.
    # A hung daemon trips the timeout instead; both mean "no usable Docker".
    try:
        return subprocess.run(
            ["docker", "info"], capture_output=True, timeout=5
        ).returncode == 0
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False


def _start_postgres_container() -> None:
    pg_pass = os.environ.get("POSTGRES_PASSWORD", secrets.token_hex(16))
    os.environ["POSTGRES_PASSWORD"] = pg_pass
    subprocess.run([
        "docker", "run", "-d", "--name", "kubeintellect-postgres",
        "--restart", "unless-stopped",
        "-e", f"POSTGRES_USER={os.environ.get('POSTGRES_USER', 'kubeintellect')}",
        "-e", f"POSTGRES_PASSWORD={pg_pass}",
        "-e", f"POSTGRES_DB={os.environ.get('POSTGRES_DB', 'kubeintellect')}",
        "-p", f"127.0.0.1:{os.environ.get('POSTGRES_PORT', '5432')}:5432",
        "postgres:16",
    ], check=True)
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    if "POSTGRES_PASSWORD=" not in existing:
        with _CONFIG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"POSTGRES_PASSWORD={pg_pass}\n")
    print("  Waiting for postgres to be ready...")
    import time
    for _ in range(15):
        if _postgres_reachable():
            break
        time.sleep(1)


def _ensure_database() -> None:
    """Detect database mode and set USE_SQLITE env var if postgres is unavailable."""
    if os.environ.get("USE_SQLITE", "").lower() == "true":
        return

    if os.environ.get("DATABASE_URL"):
        return

    if _postgres_reachable():
        return

    interactive = sys.stdin.isatty()

    if _docker_available():
        result = subprocess.run(
            ["docker", "start", "kubeintellect-postgres"],
            capture_output=True,
        )
        if result.returncode == 0:
            print(_ok("  ✓  Started existing postgres container."))
            return

        if interactive:
            print(_warn("\n  Postgres is not running."))
            print("  Options:")
            print("    1  Use SQLite  (default — no setup needed, good for testing)")
            print("    2  Start a postgres container via Docker")
            choice = input("  Choose [1/2] (default: 1): ").strip() or "1"
            if choice == "2":
                print("  Starting postgres container...")
                try:
                    _start_postgres_container()
                    print(_ok("  ✓  Postgres started."))
                    print(_dim("  Run 'kubeintellect db-init' if this is a fresh install.\n"))
                    return
                except Exception as exc:
                    print(_err(f"  Could not start postgres container: {exc}"), file=sys.stderr)
                    print(_dim("  Falling back to SQLite.\n"))
    else:
        if interactive:
            print(_warn("  Postgres not reachable and Docker not available — using SQLite."))

    os.environ["USE_SQLITE"] = "true"
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    if "USE_SQLITE=" not in existing:
        with _CONFIG_FILE.open("a", encoding="utf-8") as f:
            f.write(("\n" if existing and not existing.endswith("\n") else "") + "USE_SQLITE=true\n")
    if interactive:
        print(_ok("  ✓  SQLite mode enabled.") + " Data stored at ~/.kubeintellect/kubeintellect.db\n")


# ── serve ─────────────────────────────────────────────────────────────────────

def cmd_serve(args: argparse.Namespace) -> None:
    """Start the FastAPI server via uvicorn."""
    _load_effective_config()
    if not _CONFIG_FILE.exists():
        print(_warn(f"\n  No config file found at {_CONFIG_FILE}"))
        print(f"  Run {_bold('kubeintellect init')} to create one.")
        print(_dim("  Continuing with environment variables and defaults...\n"))
    if _CONFIG_FILE.exists() or Path(".env").exists():
        # Validate what the server will actually run on — the same effective config `status`
        # reports, so a green board and a clean start mean the same thing.
        issues = _validate_config(dict(os.environ))
        if issues:
            errors = [i for i in issues if i.level == "error"]
            print(f"\n  {_bold('Configuration issues')} (server will still attempt to start):\n")
            _print_issues(issues)
            if errors:
                print(_warn("  The server may not function correctly until these are resolved."))
                print(_dim(f"  Edit {_CONFIG_FILE} or run: kubeintellect init\n"))

    _ensure_database()

    try:
        import uvicorn  # type: ignore[import-untyped]
    except ImportError:
        print(_err("  uvicorn not found") + " — install with: pip install kubeintellect", file=sys.stderr)
        sys.exit(1)

    print(f"\n  Starting KubeIntellect on http://{args.host}:{args.port}")
    print(_dim("  Press Ctrl+C to stop.\n"))
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


# ── db-init ───────────────────────────────────────────────────────────────────

def _db_error_hint(exc: Exception) -> str:
    """Return an actionable fix hint for a common database error."""
    msg = str(exc).lower()
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = os.environ.get("POSTGRES_PORT", "5432")
    user = os.environ.get("POSTGRES_USER", "kubeintellect")
    db   = os.environ.get("POSTGRES_DB", "kubeintellect")

    if "password authentication failed" in msg:
        return (
            f"The password in your config does not match the postgres user '{user}'.\n"
            f"  Check POSTGRES_PASSWORD in {_CONFIG_FILE}\n"
            "  Then re-run: kubeintellect db-init"
        )
    if "connection refused" in msg or "connection failed" in msg or "nodename nor servname" in msg:
        return (
            f"Cannot connect to postgres at {host}:{port} — is it running?\n"
            "  Start with Docker:\n"
            f"    docker run -d --name ki-pg \\\n"
            f"      -e POSTGRES_USER={user} \\\n"
            f"      -e POSTGRES_PASSWORD=<your-password> \\\n"
            f"      -e POSTGRES_DB={db} \\\n"
            f"      -p 127.0.0.1:{port}:5432 postgres:16\n"
            "  Or let the server auto-detect: kubeintellect serve"
        )
    if "does not exist" in msg and "database" in msg:
        return (
            f"Database '{db}' does not exist.\n"
            "  Create it first:\n"
            f"    createdb -h {host} -U {user} {db}\n"
            "  Then re-run: kubeintellect db-init"
        )
    if "role" in msg and "does not exist" in msg:
        return (
            f"Postgres user/role '{user}' does not exist.\n"
            f"  Check POSTGRES_USER in {_CONFIG_FILE} or create the role:\n"
            f"    createuser -h {host} -s {user}"
        )
    if "ssl" in msg:
        return (
            "SSL/TLS connection error.\n"
            "  If your postgres requires SSL, add ?sslmode=require to DATABASE_URL.\n"
            f"  Example: DATABASE_URL=postgresql://{user}:password@{host}:{port}/{db}?sslmode=require"
        )
    return (
        f"Check your database configuration in {_CONFIG_FILE}\n"
        "  Run 'kubeintellect status' to verify connectivity."
    )


def cmd_db_init(_args: argparse.Namespace) -> None:
    """Run the database schema against the configured PostgreSQL instance."""
    _load_effective_config()
    if not _CONFIG_FILE.exists():
        print(_warn(f"\n  No config file at {_CONFIG_FILE} — using environment variables.\n"))

    if os.environ.get("USE_SQLITE", "").lower() == "true":
        print("  SQLite mode — schema is created automatically on first start.")
        print("  Nothing to do. Run: kubeintellect serve")
        return

    try:
        import importlib.resources as pkg_resources
        sql_text = pkg_resources.files("app.db").joinpath("schema.sql").read_text(encoding="utf-8")
    except Exception:
        schema_path = Path(__file__).parent / "db" / "schema.sql"
        if not schema_path.exists():
            print(_err("  schema.sql not found."), file=sys.stderr)
            print("  Reinstall KubeIntellect: pip install --upgrade kubeintellect", file=sys.stderr)
            sys.exit(1)
        sql_text = schema_path.read_text(encoding="utf-8")

    dsn = _build_dsn()
    print(f"  Connecting to: {_redact_dsn(dsn)}")

    try:
        import psycopg  # type: ignore[import-untyped]
    except ImportError:
        print(_err("  psycopg not found") + " — install with: pip install 'kubeintellect'", file=sys.stderr)
        sys.exit(1)

    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql_text)
            # Record WHAT was applied. Without this the server cannot tell an up-to-date
            # database from one that never had this command run against it (enterprise A11).
            from app.db.schema_version import RECORD_SQL, SCHEMA_VERSION, record_args
            conn.execute(RECORD_SQL, record_args("db-init"))
        print(_ok(f"  ✓  Database schema initialized successfully (v{SCHEMA_VERSION})."))
        print(_dim("  Next: kubeintellect serve"))
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        print(f"  {_bold('How to fix:')}\n  {_db_error_hint(exc)}\n", file=sys.stderr)
        sys.exit(1)



# ── backup manifest / verify-restore (enterprise A12) ─────────────────────────

def _backup_query(dsn: str):
    """A sync ``query(sql, params=()) -> rows`` over psycopg, for `app.db.backup` and `chain_export`.

    `autocommit` is load-bearing, not a default. `backup.verify` is built to report **every**
    problem rather than the first — it catches per-check exceptions and carries on — and that
    design is defeated by the driver underneath it: in a transaction, one failing statement
    poisons the connection, so every later query dies with "current transaction is aborted".
    Measured 2026-08-28 against a real restore missing one table: one true finding, **eight
    false ones**, six of which said `the restore did not create it` about tables that were
    present and correct. Mid-incident that is worse than useless. These are read-only counts;
    each one has to stand on its own.
    """
    import psycopg  # type: ignore[import-untyped]
    conn = psycopg.connect(dsn)
    conn.autocommit = True

    def query(sql: str, params: tuple[Any, ...] = ()):
        with conn.cursor() as cur:
            cur.execute(sql, params or None)
            return cur.fetchall()
    return conn, query


def cmd_backup_manifest(args: argparse.Namespace) -> None:
    """Measure the live database and write the manifest that proves a restore was complete."""
    import datetime as _dt
    import json as _json

    from app.db.backup import build_manifest

    _load_effective_config()
    if os.environ.get("USE_SQLITE", "").lower() == "true":
        print(_warn("  SQLite mode — the whole database is one file; copy it while stopped."))
        print("  See docs/operations.md § Backup & restore.")
        # The advisory above is correct — none of COUNTED_TABLES exists on the SQLite path (that
        # file holds the LangGraph checkpointer; the recorder, audit and memory writers all
        # report state "sqlite" and write nothing), so there is genuinely no manifest to build.
        # Reporting that as SUCCESS was the defect. `--out` is a request for a file, and
        #     kubeintellect backup-manifest --out m.json && cp kubeintellect.db backups/
        # printed advice, wrote nothing, exited 0 — so the `&&` fired and the backup was
        # recorded as having proof beside it. The missing manifest then surfaces at restore
        # time, which is exactly when it can no longer be taken.
        if args.out:
            print(_err(f"\n  Nothing was written to {args.out} — there is no manifest to take "
                       f"in SQLite mode.\n"), file=sys.stderr)
            print(f"  {_bold('How to fix:')}\n"
                  "  Drop --out and copy the SQLite file itself while the server is stopped,\n"
                  "  or run this against the PostgreSQL deployment whose tables a manifest "
                  "measures.\n", file=sys.stderr)
            sys.exit(1)
        return
    dsn = _build_dsn()
    print(f"  Reading: {_redact_dsn(dsn)}")
    try:
        conn, query = _backup_query(dsn)
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        print(f"  {_bold('How to fix:')}\n  {_db_error_hint(exc)}\n", file=sys.stderr)
        sys.exit(1)
    try:
        manifest = build_manifest(
            query, taken_at=_dt.datetime.now(_dt.UTC).isoformat(), note=args.note or "")
    finally:
        conn.close()

    body = _json.dumps(manifest, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(body + "\n", encoding="utf-8")
        print(_ok(f"  ✓  Manifest written to {args.out}"))
    else:
        print(body)
    print(_dim("  Take the dump NOW, beside this manifest — see docs/operations.md."))


def cmd_chain_export(args: argparse.Namespace) -> None:
    """Write a self-verifying archive of one hash chain. Read-only; deletes nothing."""
    import datetime as _dt
    import json as _json

    from app.db.chain_export import CHAINS, build_export

    _load_effective_config()
    if args.chain not in CHAINS:
        print(_err(f"\n  Unknown chain {args.chain!r} — known: {', '.join(sorted(CHAINS))}\n"),
              file=sys.stderr)
        sys.exit(2)
    dsn = _build_dsn()
    print(f"  Reading: {_redact_dsn(dsn)}")
    try:
        conn, query = _backup_query(dsn)
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        print(f"  {_bold('How to fix:')}\n  {_db_error_hint(exc)}\n", file=sys.stderr)
        sys.exit(1)
    try:
        doc = build_export(
            query, chain=args.chain, scope_id=args.scope,
            taken_at=_dt.datetime.now(_dt.UTC).isoformat(),
            through_seq=args.through_seq, note=args.note or "",
        )
    finally:
        conn.close()

    body = _json.dumps(doc, indent=2, sort_keys=True, default=str)
    if args.out:
        Path(args.out).write_text(body + "\n", encoding="utf-8")
        print(_ok(f"  ✓  {doc['row_count']} row(s) archived to {args.out}"))
    else:
        print(body)
    if doc["row_count"] == 0:
        print(_warn("  No rows matched — an empty archive is not an empty chain until you have "
                    "checked the scope id."))
    elif not doc["links_verified_at_export"]:
        # Exporting a broken chain is deliberately allowed: the archive is how you keep the
        # evidence OF the break. Saying nothing about it would be the defect.
        print(_err("  ⚠️  The archived rows do NOT chain — this archive preserves a chain that "
                   "was already broken when it was read."))
    print(_dim("  Store it where this database's operators cannot silently replace it."))


def cmd_chain_verify_export(args: argparse.Namespace) -> None:
    """Check an archive file. Needs no database — that is the point of the archive."""
    import json as _json

    from app.db.chain_export import verify_export

    try:
        doc = _json.loads(Path(args.archive).read_text(encoding="utf-8"))
    except Exception as exc:
        print(_err(f"\n  Cannot read {args.archive}: {exc}\n"), file=sys.stderr)
        sys.exit(1)
    result = verify_export(doc)
    if result["ok"]:
        print(_ok(f"  ✓  Archive verifies — {len(doc.get('rows') or [])} row(s), "
                  f"{result['checked']} check(s), no problems."))
        return
    print(_err(f"\n  ✗  {len(result['problems'])} problem(s):\n"), file=sys.stderr)
    for problem in result["problems"]:
        print(f"    • {problem}", file=sys.stderr)
    print("", file=sys.stderr)
    sys.exit(1)


def cmd_chain_truncate(args: argparse.Namespace) -> None:
    """Delete the rows an archive holds, after declaring the gap. The only destructive one."""
    import json as _json

    from app.db.chain_export import TruncationRefused, truncate_chain, verify_export

    _load_effective_config()
    try:
        doc = _json.loads(Path(args.archive).read_text(encoding="utf-8"))
    except Exception as exc:
        print(_err(f"\n  Cannot read {args.archive}: {exc}\n"), file=sys.stderr)
        sys.exit(1)
    result = verify_export(doc)
    if not result["ok"]:
        print(_err(f"\n  ✗  Refusing — the archive does not verify "
                   f"({len(result['problems'])} problem(s)):\n"), file=sys.stderr)
        for problem in result["problems"]:
            print(f"    • {problem}", file=sys.stderr)
        print("", file=sys.stderr)
        sys.exit(1)

    rows = doc.get("rows") or []
    print(f"  Archive:  {args.archive} ({len(rows)} row(s), verifies)")
    print(f"  Chain:    {doc.get('chain')} / {doc.get('scope_id')}")
    print(f"  Removing: seq {doc.get('from_seq')}…{doc.get('through_seq')} inclusive")
    if not args.yes:
        print(_warn("\n  Nothing was deleted. This removes rows permanently; re-run with "
                    "--yes once the archive is stored somewhere this database's operators "
                    "cannot replace it (see the archive's own `limit` field)."))
        return

    dsn = _build_dsn()
    print(f"  Database: {_redact_dsn(dsn)}")
    try:
        import psycopg  # type: ignore[import-untyped]
        conn = psycopg.connect(dsn)
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        print(f"  {_bold('How to fix:')}\n  {_db_error_hint(exc)}\n", file=sys.stderr)
        sys.exit(1)
    try:
        # One transaction: the truncation record and the DELETE land together or not at all.
        with conn.transaction():
            with conn.cursor() as cur:
                def query(sql: str, params: tuple[Any, ...] = ()):
                    cur.execute(sql, params or None)
                    return cur.fetchall()

                def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
                    cur.execute(sql, params or None)

                outcome = truncate_chain(query, execute, doc=doc, note=args.note or "")
    except TruncationRefused as exc:
        print(_err(f"\n  ✗  Refusing: {exc}\n"), file=sys.stderr)
        print(_dim("  Nothing was deleted.\n"), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        print(_dim("  The transaction rolled back; nothing was deleted.\n"), file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()

    print(_ok(f"\n  ✓  {outcome['rows_removed']} row(s) removed; the chain now resumes at "
              f"seq={outcome['resume_seq']}."))
    print(_dim("  The gap is recorded in chain_truncation, so verification reports this chain "
               "as intact. Keep the archive: it is the only copy of what was removed."))


def cmd_verify_restore(args: argparse.Namespace) -> None:
    """Re-measure a restored database against a manifest. Exit 1 if anything is missing."""
    import json as _json

    from app.db.backup import verify

    _load_effective_config()
    try:
        manifest = _json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    except Exception as exc:
        print(_err(f"  Cannot read manifest {args.manifest}: {exc}"), file=sys.stderr)
        sys.exit(1)
    dsn = _build_dsn()
    print(f"  Verifying: {_redact_dsn(dsn)}")
    print(_dim(f"  Against:   {args.manifest} (taken {manifest.get('taken_at', '?')})"))
    try:
        conn, query = _backup_query(dsn)
    except Exception as exc:
        print(_err(f"\n  Database error: {exc}\n"), file=sys.stderr)
        sys.exit(1)
    try:
        result = verify(query, manifest)
    finally:
        conn.close()

    if result["ok"]:
        print(_ok(f"  ✓  Restore verified — {result['checked']} check(s), no discrepancies."))
        return
    print(_err(f"\n  ✗  {len(result['problems'])} discrepancy(ies) after {result['checked']} "
               f"check(s):\n"), file=sys.stderr)
    for problem in result["problems"]:
        print(f"    • {problem}", file=sys.stderr)
    print(file=sys.stderr)
    sys.exit(1)


def cmd_provenance(args: argparse.Namespace) -> None:
    """Print how to verify that a released artifact came from this project's build.

    Whether this release *is* signed is read from `supply_chain.FIRST_ATTESTED_TAG` rather than
    asserted here. Said flatly, the opening line claimed a signature for `--tag`'s default — this
    build's own version — while no release had ever been attested, and then printed four commands
    that could only fail. A user who cannot tell "never signed" from "signature missing" has been
    handed the alarming reading of the two.
    """
    from app.core import supply_chain as _sc
    from app.core.supply_chain import NOT_ATTESTED, OIDC_ISSUER, verify_commands

    tag = args.tag if args.tag.startswith("v") else f"v{args.tag}"
    print(f"\n  {_bold('Verifying a KubeIntellect release')} — {tag}\n")
    if _sc.attestation_expected(tag):
        print(_dim("  Each artifact carries a keyless sigstore attestation minted by the workflow"))
        print(_dim(f"  that built it, under {OIDC_ISSUER}."))
    else:
        print(_err(f"  {tag} is not signed — it carries no attestation of any kind."))
        if _sc.FIRST_ATTESTED_TAG is None:
            print(_warn("  No release has been signed yet: the attest steps were added to the"))
            print(_warn("  publishing workflows after the most recent tag was cut, so they have"))
            print(_warn("  never run. The workflows themselves are correct and tested."))
        else:
            print(_warn(f"  Signing began at {_sc.FIRST_ATTESTED_TAG}; this tag predates it."))
        print(_warn("  The commands below will therefore fail to find an attestation for this"))
        print(_warn("  tag. That failure is expected here and is NOT evidence of tampering,"))
        print(_warn("  which is the one reading of a failed verification that should alarm you."))
        print(_dim(f"\n  The identities they pin are under {OIDC_ISSUER}."))
    print(_dim("  Nothing below runs here: these are the commands YOU run, on the machine that"))
    print(_dim("  pulled the artifact. `gh attestation verify` needs gh >= 2.49.\n"))

    for entry in verify_commands(tag):
        print(f"  {_bold(entry['what'])}")
        for line in entry["command"].splitlines():
            print(f"    {line}")
        print(_dim(f"    → proves: {entry['proves']}"))
        print(_dim(f"    → signer: {entry['identity']}"))
        print()

    print(f"  {_bold('Not attested, and why:')}")
    for channel, why in NOT_ATTESTED.items():
        print(f"    • {channel}: {_dim(why)}")
    print()
    print(_warn("  A signed provenance says which run built this, from which commit. It does"))
    print(_warn("  NOT say the same source rebuilds bit-for-bit — these are not reproducible"))
    print(_warn("  builds. See docs/security.md § 8.\n"))


# ── status ────────────────────────────────────────────────────────────────────

def cmd_status(_args: argparse.Namespace) -> None:
    """Show current configuration and connectivity status."""
    _load_effective_config()

    ok_   = _ok("✓")
    fail_ = _err("✗")
    warn_ = _warn("-")

    # Every ✗ is remembered so the *exit code* can say what the board says. `status` is
    # documented as a "health dashboard" and is the obvious thing to put in a Makefile, a
    # container healthcheck or `kubeintellect status && kubeintellect serve` — and until
    # 2026-08-24 it exited 0 with an unreachable database, a dead API server and a missing LLM
    # key on screen, so none of those uses could ever fail. A `-` row is not counted: it means
    # "not configured", which is a choice, not a fault.
    failures: list[str] = []

    def _mark(healthy: bool, component: str) -> str:
        if healthy:
            return ok_
        failures.append(component)
        return fail_

    print(f"\n  {_bold('KubeIntellect status')}\n")

    # Config file(s)
    #
    # BOTH files are read — `_load_effective_config` loads ~/.kubeintellect/.env and then a
    # ./.env from the working directory — and until 2026-08-28 this row named only the home
    # one. Run `status` from a directory that happens to hold a .env and every row below
    # described a configuration assembled partly from a file this line never mentioned.
    #
    # Naming both is the minimum honest report, because the two loaders do not agree on which
    # of them wins. Measured, same two files, one key: `kubeintellect serve` resolves the HOME
    # value (its loader exports the home file into the environment first, and a real
    # environment variable outranks any .env), while a directly-launched server — uvicorn,
    # the container image, the Helm chart — resolves the WORKING-DIRECTORY value, because
    # Settings lists ./.env last and pydantic-settings gives the last file priority. Until
    # that is settled, a caller who has both files is entitled to be told so.
    local_env = Path(".env")
    local_used = local_env.is_file() and local_env.resolve() != _CONFIG_FILE.resolve()
    cfg_status = _mark(_CONFIG_FILE.exists() or local_used, "config file")
    if _CONFIG_FILE.exists():
        print(f"  Config:    {cfg_status}  {_CONFIG_FILE}")
        if local_used:
            print(f"             {ok_}  {local_env.resolve()}  {_dim('(working directory)')}")
    elif local_used:
        # A container, a Compose stack and a checkout following `cp .env.example .env` all have
        # configuration and no user file. Reporting ✗ there called a configured install broken.
        print(f"  Config:    {cfg_status}  {local_env.resolve()}  {_dim('(working directory)')}")
        print(f"             {_dim(f'no user config at {_CONFIG_FILE} — run: kubeintellect init')}")
    else:
        print(f"  Config:    {cfg_status}  {_CONFIG_FILE}  {_dim('→ run: kubeintellect init')}")
    if local_used and _CONFIG_FILE.exists():
        home_keys: dict[str, str] = {}
        local_keys: dict[str, str] = {}
        _load_dotenv_dict(_CONFIG_FILE, home_keys)
        _load_dotenv_dict(local_env, local_keys)
        clash = sorted(k for k in local_keys if k in home_keys and home_keys[k] != local_keys[k])
        if clash:
            print(_warn(
                f"             both files set {', '.join(clash)} to different values — "
                "`serve` takes the home value, a directly-launched server takes this one"
            ))

    # LLM
    #
    # This row checks that the settings are *present*, and says so. It deliberately makes no
    # request: the cheapest useful probe is still a network round trip to a paid endpoint, and
    # `status` is run casually and often. What it must not do is what it did until 2026-08-24 —
    # print a bare ✓ that an operator reads as "the model is usable" when a revoked key, a
    # typo'd endpoint or a deployment name that does not exist all look identical from here.
    # Those surface on the first incident, which is the worst possible moment to learn them.
    _UNVERIFIED = "configured — not verified, no request is made"
    provider = os.environ.get("LLM_PROVIDER", "azure")
    if provider == "openai":
        model = os.environ.get("OPENAI_COORDINATOR_MODEL", "gpt-4o")
        has_key = bool(os.environ.get("OPENAI_API_KEY", "").strip())
        llm_status = _mark(has_key, "LLM")
        note = (
            f"  {_dim(_UNVERIFIED)}" if has_key
            else f"  {_dim('OPENAI_API_KEY missing — platform.openai.com/api-keys')}"
        )
        print(f"  LLM:       {llm_status}  openai / {model}{note}")
    elif provider == "local":
        model = os.environ.get("OPENAI_COORDINATOR_MODEL", "gpt-4o")
        base = os.environ.get("OPENAI_BASE_URL", "").strip() or "http://localhost:11434/v1"
        note = f"  {_dim('self-hosted at ' + base + ' — checked when the server starts')}"
        print(f"  LLM:       {_mark(True, 'LLM')}  local / {model}{note}")
    else:
        model = os.environ.get("AZURE_COORDINATOR_DEPLOYMENT", "gpt-4o")
        has_key = bool(os.environ.get("AZURE_OPENAI_API_KEY", "").strip())
        has_ep  = bool(os.environ.get("AZURE_OPENAI_ENDPOINT",  "").strip())
        llm_status = _mark(has_key and has_ep, "LLM")
        missing = []
        if not has_key:
            missing.append("AZURE_OPENAI_API_KEY")
        if not has_ep:
            missing.append("AZURE_OPENAI_ENDPOINT")
        note = (
            f"  {_dim('missing: ' + ', '.join(missing))}" if missing
            else f"  {_dim(_UNVERIFIED)}"
        )
        print(f"  LLM:       {llm_status}  azure / {model}{note}")

    # Database
    use_sqlite = os.environ.get("USE_SQLITE", "").lower() == "true"
    if use_sqlite:
        sqlite_path = os.path.expanduser(os.environ.get("SQLITE_PATH", "~/.kubeintellect/kubeintellect.db"))
        sqlite_exists = Path(sqlite_path).exists()
        db_status = ok_ if sqlite_exists else warn_
        db_note = "" if sqlite_exists else f"  {_dim('(will be created on first start)')}"
        print(f"  DB:        {db_status}  sqlite  {sqlite_path}{db_note}")
    else:
        dsn = _build_dsn()
        db_reachable = _check_db(dsn)
        db_host = os.environ.get("POSTGRES_HOST", "localhost")
        db_name = os.environ.get("POSTGRES_DB",   "kubeintellect")
        db_status = _mark(db_reachable, "DB")
        db_note = (
            "" if db_reachable
            else f"  {_dim('unreachable — add USE_SQLITE=true to ' + str(_CONFIG_FILE) + ' for SQLite')}"
        )
        print(f"  DB:        {db_status}  postgres  {db_host}/{db_name}{db_note}")

    # kubectl
    kubectl_found = subprocess.run(["which", "kubectl"], capture_output=True).returncode == 0
    kubectl_status = _mark(kubectl_found, "kubectl")
    kubectl_note = "" if kubectl_found else f"  {_dim('→ run: kubeintellect kind-setup')}"
    print(f"  kubectl:   {kubectl_status}  {'found' if kubectl_found else 'not found'}{kubectl_note}")

    # Kubeconfig
    kube_path = os.path.expanduser(os.environ.get("KUBECONFIG_PATH", "~/.kube/config"))
    kube_exists = Path(kube_path).exists()
    kube_context = _get_kube_context(kube_path) if kube_exists else ""
    cluster_up = _cluster_reachable(kube_path) if kube_exists else None
    ctx_note = f"  {_dim('context: ' + kube_context)}" if kube_context else ""
    if not kube_exists:
        kube_status = _mark(False, "kubeconfig")
        kube_note = f"  {_dim('file not found — set KUBECONFIG_PATH in ' + str(_CONFIG_FILE))}"
    elif cluster_up is True:
        kube_status = ok_
        kube_note = f"{ctx_note}  {_dim('API server reachable')}"
    elif cluster_up is False:
        # A kubeconfig on disk is not a cluster. Saying so is the whole point of this row.
        kube_status = _mark(False, "cluster")
        kube_note = f"{ctx_note}  {_warn('API server did not answer')}"
    else:
        kube_status = warn_
        kube_note = f"{ctx_note}  {_dim('not verified — kubectl not found')}"
    print(f"  Kube:      {kube_status}  {kube_path}{kube_note}")

    # Auth — masked: `status` goes into Makefiles, healthchecks and bug reports, so it must not
    # carry a credential. `init` shows a new key once; after that it lives in the config file.
    admin_keys = os.environ.get("KUBEINTELLECT_ADMIN_KEYS", "").strip()
    op_keys    = os.environ.get("KUBEINTELLECT_OPERATOR_KEYS", "").strip()
    ro_keys    = os.environ.get("KUBEINTELLECT_READONLY_KEYS", "").strip()
    dash_keys  = os.environ.get("KUBEINTELLECT_DASHBOARD_KEYS", "").strip()
    if any([admin_keys, op_keys, ro_keys, dash_keys]):
        print(f"  Auth:      {ok_}  enabled")
        for label, env_var, keys_str in (
            ("admin   ", "KUBEINTELLECT_ADMIN_KEYS", admin_keys),
            ("operator", "KUBEINTELLECT_OPERATOR_KEYS", op_keys),
            ("readonly", "KUBEINTELLECT_READONLY_KEYS", ro_keys),
            ("dashboard", "KUBEINTELLECT_DASHBOARD_KEYS", dash_keys),
        ):
            for key in keys_str.split(","):
                if key.strip():
                    print(f"    {_dim(label)}  {_mask(env_var, key.strip())}")
        print(f"  {_dim('  → keys are in ' + str(_CONFIG_FILE) + '; kq reads its own from ~/.kube-q/.env')}")
    else:
        print(f"  Auth:      {warn_}  {_warn('open access')} {_dim('(no API keys set)')}")

    # Prometheus
    prom_url = os.environ.get("PROMETHEUS_URL", "").strip()
    if prom_url:
        prom_up = _http_ok(prom_url + "/-/healthy")
        print(f"  Prometheus:{_mark(prom_up, 'Prometheus')}  {prom_url}  "
              f"{_dim('reachable') if prom_up else _warn('unreachable')}")
    else:
        print(f"  Prometheus:{warn_}  {_dim('not configured')}")

    # Loki
    loki_url = os.environ.get("LOKI_URL", "").strip()
    if loki_url:
        loki_up = _http_ok(loki_url + "/ready")
        print(f"  Loki:      {_mark(loki_up, 'Loki')}  {loki_url}  "
              f"{_dim('reachable') if loki_up else _warn('unreachable')}")
    else:
        print(f"  Loki:      {warn_}  {_dim('not configured')}")

    # Tempo (optional: the trace tool is offered only when TEMPO_URL is set)
    tempo_url = os.environ.get("TEMPO_URL", "").strip()
    if tempo_url:
        if not tempo_url.startswith(("http://", "https://")):
            tempo_url = f"http://{tempo_url}"
        tempo_up = _http_ok(tempo_url.rstrip("/") + "/ready")
        parts = urlsplit(tempo_url)
        shown = urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))
        print(f"  Tempo:     {_mark(tempo_up, 'Tempo')}  {shown}  "
              f"{_dim('reachable') if tempo_up else _warn('unreachable')}")
    else:
        print(f"  Tempo:     {warn_}  {_dim('not configured')}")

    # Grafana
    grafana_url = os.environ.get("GRAFANA_URL", "").strip()
    if grafana_url:
        grafana_up = _http_ok(grafana_url + "/api/health")
        print(f"  Grafana:   {_mark(grafana_up, 'Grafana')}  {grafana_url}  "
              f"{_dim('reachable') if grafana_up else _warn('unreachable')}")
    else:
        print(f"  Grafana:   {warn_}  {_dim('not configured')}")

    # Langfuse
    langfuse_enabled = os.environ.get("LANGFUSE_ENABLED", "false").lower() == "true"
    if langfuse_enabled:
        lf_host = _langfuse_url()
        lf_up = _http_ok(lf_host + "/api/public/health") if lf_host else False
        print(f"  Langfuse:  {_mark(lf_up, 'Langfuse')}  {lf_host}  "
              f"{_dim('reachable') if lf_up else _warn('unreachable')}")
    else:
        print(f"  Langfuse:  {warn_}  {_dim('disabled')}")

    # kube-q CLI — check venv-local bin first, then system PATH
    _kq_bin = Path(sys.executable).parent / "kq"
    kq_found = _kq_bin.exists() or subprocess.run(["which", "kq"], capture_output=True).returncode == 0
    if kq_found:
        print(f"  kube-q:    {ok_}  found")
    else:
        print(f"  kube-q:    {warn_}  {_dim('not installed → pipx install kube-q')}")

    # Config issue summary
    #
    # Validate the *effective* configuration — the merge of the shell environment,
    # ~/.kubeintellect/.env and ./.env, in that precedence, which is what every row above reads
    # and what the server will see. `os.environ` already holds exactly that merge: this function
    # loaded both files into it at the top, and `_load_dotenv` never overwrites a variable that
    # is already set.
    #
    # Until 2026-08-24 this validated ~/.kubeintellect/.env *alone*, so the summary contradicted
    # the rows printed three lines above it, in both directions: "[error] AZURE_OPENAI_API_KEY is
    # not set" underneath an "LLM: ✓ configured" row when the key lived in ./.env, and — the
    # dangerous one — "✓ No configuration issues found." underneath an "LLM: ✗ OPENAI_API_KEY
    # missing" row when the shell overrode LLM_PROVIDER. This line is the one that answers
    # "is anything wrong with my setup?", so it has to read what the program reads.
    _local_env = Path(".env")
    if _CONFIG_FILE.exists() or _local_env.exists():
        cfg: dict[str, str] = dict(os.environ)
        issues = _validate_config(cfg)
        if issues:
            print(f"\n  {_warn('Configuration issues:')}\n")
            _print_issues(issues)
            if any(issue.level == "error" for issue in issues):
                failures.append("config")
        else:
            print(f"\n  {_ok('✓')}  No configuration issues found.")
            print(f"  {_dim('checked the effective config: the environment, ' + str(_CONFIG_FILE) + ' and ./.env')}")

    if failures:
        print(f"\n  {_err('✗')}  Not working: {', '.join(dict.fromkeys(failures))}")
        print(f"  {_dim('status exits 1 when any row is ✗, so it can gate a script or a healthcheck.')}")
        print()
        sys.exit(1)
    print()


# ── set ───────────────────────────────────────────────────────────────────────

def cmd_set(args: argparse.Namespace) -> None:
    """Set one or more config values in ~/.kubeintellect/.env."""
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    lines = list(existing.splitlines(keepends=True))

    changed: list[str] = []
    for pair in args.assignments:
        if "=" not in pair:
            print(_err(f"  Invalid argument {pair!r} — expected KEY=VALUE"), file=sys.stderr)
            sys.exit(1)
        key, _, value = pair.partition("=")
        key = key.strip()
        if not key:
            print(_err(f"  Empty key in {pair!r}"), file=sys.stderr)
            sys.exit(1)
        # Replace existing line or append
        new_line = f"{key}={value}\n"
        replaced = False
        for i, line in enumerate(lines):
            if line.startswith((f"{key}=", f"{key} =")):
                lines[i] = new_line
                replaced = True
                break
        if not replaced:
            lines.append(new_line)
        changed.append(f"  {_ok('✓')}  {key} = {_mask(key, value)}")

    _CONFIG_FILE.write_text("".join(lines), encoding="utf-8")
    for msg in changed:
        print(msg)

    # Reload the service if it is running, so the values above take effect immediately. `set` is
    # the only way most users change configuration, so this line is their only signal that the
    # running server picked it up — it must not appear when the restart did not happen.
    svc_active, _ = _run_quietly(["systemctl", "--user", "is-active", _SERVICE_NAME], timeout=30)
    if svc_active:
        restarted, detail = _run_quietly(["systemctl", "--user", "restart", _SERVICE_NAME], timeout=60)
        if restarted:
            print(_dim("  → service restarted to apply changes"))
        else:
            print(_warn("  ⚠  The service is running but would not restart — it is still using"
                        " the previous configuration."))
            if detail:
                print(_dim(f"     systemctl: {detail}"))
            print(_dim(f"     Retry with: systemctl --user restart {_SERVICE_NAME}"))


# ── tool installers ───────────────────────────────────────────────────────────

def _consent_to_install(name: str) -> bool:
    """Ask before downloading a binary into a system path -- the install may run `sudo`.

    Enter means yes, like every other [Y/n] in the wizard. A closed stdin means no: a container
    build or CI job that pipes nothing in has not agreed to a privileged write, and used to get
    one silently.
    """
    try:
        answer = input(
            f"  Install '{name}' now? It is downloaded and moved into /usr/local/bin, "
            "which may ask for your sudo password. [Y/n]: "
        )
    except EOFError:
        return False
    return answer.strip().lower() in ("", "y", "yes")


def _ensure_tool(name: str, installer: Callable[[], None], *, required: bool = True) -> None:
    """Install *name* if it is missing.

    `required=False` warns and returns instead of exiting. A convenience install is not
    allowed to end the caller: `kubeintellect init` auto-installs kubectl, and on a machine
    with no `sudo` the exec raised `FileNotFoundError` before anything could report a return
    code, so `_ensure_tool` exited 1 and the wizard died before its first question. Measured
    on a clean `python:3.12-slim` container, 2026-08-29, against the published 2.4.1 — the
    same shape as `_docker_available()` raising because Docker was absent.
    """
    if subprocess.run(["which", name], capture_output=True).returncode == 0:
        return
    print(f"  '{name}' not found.")
    if not _consent_to_install(name):
        if not required:
            print(_warn(f"  Not installing '{name}'."))
            print(_dim(f"     Continuing without it — install '{name}' yourself to use "
                       "cluster features."))
            return
        print(_err(f"  '{name}' is required and was not installed — install it yourself "
                   "and re-run."), file=sys.stderr)
        sys.exit(1)
    try:
        installer()
        print(f"  {_ok('✓')}  '{name}' installed.")
    except Exception as exc:
        if not required:
            print(_warn(f"  Could not install '{name}': {exc}"))
            print(_dim(f"     Continuing without it — install '{name}' yourself to use "
                       "cluster features."))
            return
        print(_err(f"  Failed to install '{name}': {exc}"), file=sys.stderr)
        sys.exit(1)


def _privileged_mv(src: str, dst: str) -> None:
    """Move *src* to *dst*, elevating only when we are not already root.

    Unconditional `sudo` raises `FileNotFoundError` wherever it is not installed — which is
    every slim container image, and the reason `kubeintellect init` could not finish on one.
    Root does not need it; a non-root machine without it gets a sentence naming the manual
    command rather than a traceback.
    """
    if os.geteuid() == 0:
        subprocess.run(["mv", src, dst], check=True)
        return
    if shutil.which("sudo") is None:
        raise RuntimeError(
            f"need root to write {dst} and 'sudo' is not installed — "
            f"move it yourself with: mv {src} {dst}"
        )
    subprocess.run(["sudo", "mv", src, dst], check=True)


def _install_kind() -> None:
    import platform
    import urllib.request
    arch = "amd64" if platform.machine() in ("x86_64", "AMD64") else "arm64"
    system = platform.system().lower()
    url = f"https://kind.sigs.k8s.io/dl/v0.23.0/kind-{system}-{arch}"
    urllib.request.urlretrieve(url, "/tmp/kind")
    subprocess.run(["chmod", "+x", "/tmp/kind"], check=True)
    _privileged_mv("/tmp/kind", "/usr/local/bin/kind")


def _install_kubectl() -> None:
    import platform
    import urllib.request
    arch = "amd64" if platform.machine() in ("x86_64", "AMD64") else "arm64"
    system = platform.system().lower()
    stable = urllib.request.urlopen("https://dl.k8s.io/release/stable.txt").read().decode().strip()
    url = f"https://dl.k8s.io/release/{stable}/bin/{system}/{arch}/kubectl"
    urllib.request.urlretrieve(url, "/tmp/kubectl")
    subprocess.run(["chmod", "+x", "/tmp/kubectl"], check=True)
    _privileged_mv("/tmp/kubectl", "/usr/local/bin/kubectl")


def _install_helm() -> None:
    import urllib.request
    script_url = "https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3"
    urllib.request.urlretrieve(script_url, "/tmp/get-helm.sh")
    subprocess.run(["chmod", "+x", "/tmp/get-helm.sh"], check=True)
    subprocess.run(["/tmp/get-helm.sh"], check=True)


# ── kind-setup ────────────────────────────────────────────────────────────────

def _configure_cluster_dns() -> None:
    dns_ip = _get_kube_dns_ip()
    if not dns_ip:
        print(_warn("  Warning: could not detect kube-dns IP — skipping cluster DNS setup."))
        return

    conf_dir  = Path("/etc/systemd/resolved.conf.d")
    conf_file = conf_dir / "kind-dns.conf"

    if conf_file.exists() and dns_ip in conf_file.read_text(encoding="utf-8"):
        print(f"  {_ok('✓')}  Cluster DNS already configured ({dns_ip}).")
        return

    conf_content = f"[Resolve]\nDNS={dns_ip}\nDomains=~cluster.local ~svc.cluster.local\n"
    print(f"  Configuring cluster DNS ({dns_ip}) so svc.cluster.local resolves from this host...")
    try:
        subprocess.run(["sudo", "mkdir", "-p", str(conf_dir)], check=True)
        tmp = Path("/tmp/kind-dns.conf")
        tmp.write_text(conf_content, encoding="utf-8")
        subprocess.run(["sudo", "cp", str(tmp), str(conf_file)], check=True)
        subprocess.run(["sudo", "systemctl", "restart", "systemd-resolved"], check=True)
        print(f"  {_ok('✓')}  Cluster DNS configured — svc.cluster.local now resolves from this host.")
    except Exception as exc:
        print(_warn(f"  Warning: could not configure cluster DNS: {exc}"), file=sys.stderr)
        print(f"  To do it manually: sudo tee {conf_file} <<EOF\n{conf_content}EOF")
        print("  sudo systemctl restart systemd-resolved")


def _get_kube_dns_ip() -> str:
    try:
        result = subprocess.run(
            ["kubectl", "get", "svc", "kube-dns", "-n", "kube-system",
             "-o", "jsonpath={.spec.clusterIP}"],
            capture_output=True, text=True, encoding="utf-8", timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def cmd_kind_setup(args: argparse.Namespace) -> None:
    """Create a local Kind cluster for testing KubeIntellect without a real cluster."""
    cluster_name = args.cluster_name

    _ensure_tool("kind",    _install_kind)
    _ensure_tool("kubectl", _install_kubectl)
    _ensure_tool("helm",    _install_helm)

    result = subprocess.run(["kind", "get", "clusters"], capture_output=True, text=True, encoding="utf-8",)
    existing = result.stdout.strip().splitlines()
    if cluster_name in existing:
        print(f"  {_ok('✓')}  Kind cluster '{cluster_name}' already exists — skipping creation.")
    else:
        print(f"  Creating Kind cluster '{cluster_name}'...")
        result = subprocess.run(
            ["kind", "create", "cluster", "--name", cluster_name],
            check=False, text=True, encoding="utf-8",
        )
        if result.returncode != 0:
            print(_err("  Error: failed to create Kind cluster."), file=sys.stderr)
            sys.exit(1)
        print(f"  {_ok('✓')}  Cluster '{cluster_name}' created.")

    if not args.skip_ingress:
        print("\n  Installing nginx ingress controller...")
        ingress_url = (
            "https://raw.githubusercontent.com/kubernetes/ingress-nginx"
            "/main/deploy/static/provider/kind/deploy.yaml"
        )
        result = subprocess.run(["kubectl", "apply", "-f", ingress_url], check=False, text=True, encoding="utf-8",)
        if result.returncode != 0:
            print(_warn("  Warning: nginx ingress install failed — install it manually later."), file=sys.stderr)
        else:
            print(f"  {_ok('✓')}  nginx ingress installed.")

    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing_config = _CONFIG_FILE.read_text(encoding="utf-8") if _CONFIG_FILE.exists() else ""
    kube_path = str(Path.home() / ".kube" / "config")
    if "KUBECONFIG_PATH=" not in existing_config:
        with _CONFIG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"KUBECONFIG_PATH={kube_path}\n")
        print(f"  {_ok('✓')}  Updated {_CONFIG_FILE}: KUBECONFIG_PATH={kube_path}")

    _configure_cluster_dns()

    print(f"""
  {_bold('── Kind cluster ready ───────────────────────────────────────────────────')}
  Cluster:    {cluster_name}
  Kubeconfig: {kube_path}

  Next:
    kubeintellect status   # verify everything is ready
    kubeintellect serve    # start the API server
  {_bold('─────────────────────────────────────────────────────────────────────────')}
""")


# ── helpers ───────────────────────────────────────────────────────────────────

def _http_ok(url: str, timeout: float = 3.0) -> bool:
    """Return True if url returns a 2xx or 3xx response within timeout."""
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status < 400
    except Exception:
        return False


def _load_dotenv_dict(path: Path, target: dict) -> None:
    """Load .env into a dict (does not touch os.environ)."""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key   = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            target[key] = value


def _langfuse_url() -> str:
    """The server traces go to, resolved the way the Langfuse SDK resolves it."""
    return os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST", "")


def _load_effective_config() -> None:
    """Load the configuration every command runs on — one path, so they cannot disagree.

    Precedence, highest first: variables already exported in the environment, then
    ``~/.kubeintellect/.env``, then a directory-local ``./.env``. `_load_dotenv` never
    overwrites a variable that is already set, so loading in that order *is* that precedence,
    and it is the same order `cmd_init` uses to pre-fill the wizard.

    Until 2026-08-24 only `status` read `./.env`; `serve` and `db-init` read the user file
    alone. `docs/index.md` tells readers to `cp .env.example .env`, so the split was routine:
    `status` printed "LLM ✓ configured", "Auth ✓ enabled" and "No configuration issues found"
    while the server started in the same directory with no key and **open access** — a green
    board over an unauthenticated server. A shared loader is the fix for the class, not a third
    copy of the same four lines.

    Nothing that works today changes value: real environment variables still win, which is what
    Helm, Compose `env_file` and systemd inject. Only a variable that was unset everywhere else
    can now be filled from `./.env`.
    """
    if _CONFIG_FILE.exists():
        _load_dotenv(_CONFIG_FILE)
    _local_env = Path(".env")
    if _local_env.exists():
        _load_dotenv(_local_env)


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader — sets env vars that are not already set."""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key   = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _build_dsn() -> str:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url:
        return db_url
    host     = os.environ.get("POSTGRES_HOST",     "localhost")
    port     = os.environ.get("POSTGRES_PORT",     "5432")
    db       = os.environ.get("POSTGRES_DB",       "kubeintellectdb")
    user     = os.environ.get("POSTGRES_USER",     "kubeuser")
    password = os.environ.get("POSTGRES_PASSWORD", "")
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


def _redact_dsn(dsn: str) -> str:
    import re
    return re.sub(r"(://[^:]+:)[^@]+(@)", r"\1***\2", dsn)


def _check_db(dsn: str) -> bool:
    try:
        import psycopg  # type: ignore[import-untyped]
        with psycopg.connect(dsn, connect_timeout=3, autocommit=True):
            return True
    except Exception:
        return False


def _cluster_reachable(kube_path: str) -> bool | None:
    """Does the API server named by *kube_path* actually answer? ``None`` when we cannot tell.

    `status` probes the database with a real connection and every observability datasource over
    HTTP — but the cluster, the one thing this product exists to operate, was reported green on
    ``Path.exists()`` alone plus a context name read out of that same local file. An expired
    credential, a stopped kind cluster, a VPN that is down: all printed ✓ next to `Kube:`.

    The hard ``subprocess`` timeout is the real bound, not ``--request-timeout``: that flag
    governs the API request, not the connection attempts in front of it, and a black-holed
    endpoint will sit there long past it.
    """
    try:
        result = subprocess.run(
            ["kubectl", "--kubeconfig", kube_path, "version", "-o", "json", "--request-timeout=3s"],
            capture_output=True, text=True, encoding="utf-8", timeout=8,
        )
    except FileNotFoundError:
        return None                      # no kubectl — the file check is all we can honestly report
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _get_kube_context(kube_path: str) -> str:
    try:
        result = subprocess.run(
            ["kubectl", "--kubeconfig", kube_path, "config", "current-context"],
            capture_output=True, text=True, encoding="utf-8", timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


# ── entry point ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int | None:
    """Return an exit status, or None for the ordinary success path.

    The console-script wrapper generated for `kubeintellect` calls
    ``sys.exit(main())``, so a returned int becomes the process status;
    ``sys.exit(None)`` is 0. `init` uses this to report a cancelled or
    non-interactive wizard without raising through `input()`.
    """
    parser = argparse.ArgumentParser(
        prog="kubeintellect",
        description="KubeIntellect — AI-powered Kubernetes management platform",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
examples:
  kubeintellect init                             # first-time setup wizard
  kubeintellect serve                            # start server on :8000
  kubeintellect serve --port 9000                # custom port
  kubeintellect status                           # check all connectivity
  kubeintellect set OPENAI_API_KEY=sk-proj-...  # update a single config value
  kubeintellect set USE_SQLITE=true              # switch to SQLite database
  kubeintellect service install                  # install as background service
  kubeintellect service logs                     # tail live service logs
  kubeintellect kind-setup                       # create a local test cluster

config file:  ~/.kubeintellect/.env
  All options are written with comments when you run 'kubeintellect init'.
  Edit the file directly or use 'kubeintellect set KEY=VALUE'.

  Key options:
    LLM_PROVIDER                openai, azure or local (self-hosted, e.g. Ollama)
    OPENAI_API_KEY              OpenAI API key
    AZURE_OPENAI_API_KEY        Azure OpenAI API key
    AZURE_OPENAI_ENDPOINT       Azure endpoint URL
    USE_SQLITE                  true = SQLite (default), unset = PostgreSQL
    KUBEINTELLECT_ADMIN_KEYS    comma-separated admin API keys
    PROMETHEUS_URL              Prometheus endpoint for metrics queries
    LOKI_URL                    Loki endpoint for log queries

docs:         https://kubeintellect.com
github:       https://github.com/mskazemi/kubeintellect
support:      mohsen.seyedkazemi@gmail.com
""",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"kubeintellect {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    sub.add_parser(
        "init",
        help="Interactive setup wizard (writes ~/.kubeintellect/.env)",
        description=(
            "Create or update ~/.kubeintellect/.env interactively.\n"
            "Detects any existing configuration and offers to reuse each value.\n"
            "Validates the result and prints actionable hints for any issues found."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # serve
    serve_p = sub.add_parser(
        "serve",
        help="Start the API server",
        description=(
            "Start the KubeIntellect FastAPI server via uvicorn.\n"
            "Loads ~/.kubeintellect/.env, validates config, then starts.\n"
            "Misconfigurations are shown as warnings — the server still starts."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  kubeintellect serve\n"
            "  kubeintellect serve --port 9000\n"
            "  kubeintellect serve --host 127.0.0.1 --port 8080 --reload\n"
        ),
    )
    serve_p.add_argument("--host",   default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    serve_p.add_argument("--port",   type=int, default=8000, help="Bind port (default: 8000)")
    serve_p.add_argument("--reload", action="store_true", help="Enable auto-reload (dev only)")

    # db-init
    sub.add_parser(
        "db-init",
        help="Initialize the database schema",
        description=(
            "Apply the KubeIntellect schema to your PostgreSQL database.\n"
            "Uses DATABASE_URL (if set) or POSTGRES_* vars from ~/.kubeintellect/.env.\n"
            "In SQLite mode (USE_SQLITE=true) the schema is created automatically on first start."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # backup-manifest
    bm_p = sub.add_parser(
        "backup-manifest",
        help="Record what the database holds, so a restore can be verified",
        description=(
            "Measure the live database and emit a JSON manifest: schema version and fingerprint,\n"
            "exact row counts, and how far each hash chain got. Take it beside your pg_dump.\n"
            "A restore that silently drops the newest rows of decision_log or memory_audit breaks\n"
            "no hash link, so the shortened record still verifies — only this comparison sees it."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    bm_p.add_argument("--out", help="Write the manifest here instead of stdout")
    bm_p.add_argument("--note", default="", help="Free text recorded in the manifest")

    # chain-export
    ce_p = sub.add_parser(
        "chain-export",
        help="Archive one hash chain into a self-verifying file",
        description=(
            "Read one hash-chained ledger (decision_log or memory_audit) for one scope and write\n"
            "a JSON archive that carries the rows verbatim, the anchor as it stood, the link\n"
            "verdict, and a SHA-256 over all of it. `chain-verify-export` checks such a file with\n"
            "NO database present. Read-only: this command deletes nothing, and retention still\n"
            "refuses to prune either ledger — see docs/operations.md."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ce_p.add_argument("chain", choices=["decision_log", "memory_audit"],
                      help="Which ledger to archive")
    ce_p.add_argument("scope", help="episode_id (decision_log) or cluster_id (memory_audit)")
    ce_p.add_argument("--through-seq", type=int, default=None,
                      help="Archive only up to this seq, inclusive (default: the whole chain)")
    ce_p.add_argument("--out", help="Write the archive here instead of stdout")
    ce_p.add_argument("--note", default="", help="Free text recorded in the archive")

    # chain-verify-export
    cv_p = sub.add_parser(
        "chain-verify-export",
        help="Check a chain archive — no database needed",
        description=(
            "Recompute the archive's content hash and re-chain its rows from the prev_hash it\n"
            "recorded. Reports EVERY problem, not the first. Exits 1 if anything is wrong."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    cv_p.add_argument("archive", help="Path to the archive JSON")

    ct_p = sub.add_parser(
        "chain-truncate",
        help="remove archived rows from a hash chain, declaring the gap (destructive)")
    ct_p.add_argument("archive", help="an archive written by `chain-export`")
    ct_p.add_argument("--yes", action="store_true",
                      help="actually delete; without it this is a dry run")
    ct_p.add_argument("--note", default="", help="why these rows were removed")

    # verify-restore
    vr_p = sub.add_parser(
        "verify-restore",
        help="Check a restored database against a backup manifest",
        description=(
            "Re-measure this database against a manifest taken at backup time and report EVERY\n"
            "discrepancy. Exits 1 if anything is missing — safe to run in a restore rehearsal."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    vr_p.add_argument("manifest", help="Path to the manifest JSON")

    # provenance
    pv_p = sub.add_parser(
        "provenance",
        help="Show how to verify a released artifact came from this project's build",
        description=(
            "Print the exact commands that check the signed build attestation on the image,\n"
            "the PyPI wheels, the Helm chart and the kq binaries — and the signer identity each\n"
            "one must pin to. Omitting that identity makes the check accept an attestation from\n"
            "ANY workflow in the repository, so the commands are generated, not remembered."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pv_p.add_argument(
        "--tag", default=f"v{__version__}",
        help="Release tag to verify (default: this build's own version)")

    # status
    sub.add_parser(
        "status",
        help="Show configuration and connectivity status",
        description=(
            "Check all components: LLM provider, database, kubectl, kubeconfig, auth,\n"
            "and observability tools. Prints ✓/✗/- per component with fix hints."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # set
    set_p = sub.add_parser(
        "set",
        help="Set config values in ~/.kubeintellect/.env",
        description="Set one or more configuration values without running the full wizard.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  kubeintellect set AZURE_OPENAI_API_KEY=sk-...\n"
            "  kubeintellect set AZURE_OPENAI_ENDPOINT=https://my.openai.azure.com/\n"
            "  kubeintellect set USE_SQLITE=true\n"
            "  kubeintellect set PROMETHEUS_URL=http://localhost:9090\n"
        ),
    )
    set_p.add_argument(
        "assignments",
        nargs="+",
        metavar="KEY=VALUE",
        help="One or more KEY=VALUE pairs to write to the config file",
    )

    # service
    service_p = sub.add_parser(
        "service",
        help="Manage the background kubeintellect server service",
        description=(
            "Install, remove, or control the systemd user service that runs\n"
            "kubeintellect serve automatically on login.\n"
            "Requires systemd (Linux only)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  kubeintellect service install    # enable and start the service\n"
            "  kubeintellect service status     # show current service state\n"
            "  kubeintellect service logs       # tail live service logs\n"
            "  kubeintellect service stop       # stop without uninstalling\n"
            "  kubeintellect service uninstall  # remove the service entirely\n"
        ),
    )
    service_p.add_argument(
        "action",
        choices=["install", "uninstall", "start", "stop", "status", "logs"],
        help="Action to perform on the service",
    )

    # kind-setup
    kind_p = sub.add_parser(
        "kind-setup",
        help="Create a local Kind cluster for testing",
        description=(
            "Create a Kind cluster with nginx ingress and cluster DNS configured.\n"
            "Installs kind, kubectl, and helm automatically if not found.\n"
            "Ideal for local development without a real Kubernetes cluster."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    kind_p.add_argument(
        "--cluster-name", default="kubeintellect",
        help="Kind cluster name (default: kubeintellect)",
    )
    kind_p.add_argument(
        "--skip-ingress", action="store_true",
        help="Skip nginx ingress controller installation",
    )

    args = parser.parse_args(argv)

    if args.command == "init":
        # The wizard's own banner promises "Press Ctrl+C at any time to cancel
        # without saving", and nothing kept that promise: KeyboardInterrupt and
        # EOFError both escaped as a raw traceback out of `input()`. EOF is the
        # common one — piping, CI, or `< /dev/null` hits it on the first
        # question, and a stack trace reads as a crashed installer.
        try:
            cmd_init(args)
        except KeyboardInterrupt:
            print("\n\n  Cancelled — nothing was saved.\n")
            return 130
        except EOFError:
            print(
                "\n\n  `kubeintellect init` is an interactive wizard and stdin "
                "reached end-of-file.\n"
                "  Run it in a terminal, or write ~/.kubeintellect/.env "
                "yourself.\n"
            )
            return 1
    elif args.command == "serve":
        cmd_serve(args)
    elif args.command == "db-init":
        cmd_db_init(args)
    elif args.command == "backup-manifest":
        cmd_backup_manifest(args)
    elif args.command == "chain-export":
        cmd_chain_export(args)
    elif args.command == "chain-verify-export":
        cmd_chain_verify_export(args)
    elif args.command == "chain-truncate":
        cmd_chain_truncate(args)
    elif args.command == "verify-restore":
        cmd_verify_restore(args)
    elif args.command == "provenance":
        cmd_provenance(args)
    elif args.command == "status":
        cmd_status(args)
    elif args.command == "kind-setup":
        cmd_kind_setup(args)
    elif args.command == "set":
        cmd_set(args)
    elif args.command == "service":
        cmd_service(args)

    # Every branch above either succeeded or raised; only `init` reports a
    # status of its own.
    return None


if __name__ == "__main__":
    sys.exit(main())
