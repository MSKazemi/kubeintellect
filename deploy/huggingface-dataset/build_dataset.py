"""Build and validate the KubeIntellect synthetic-incidents dataset.

Every record is SYNTHETIC: produced by this script from hand-written templates, never captured
from a cluster and never produced by a model. The output is deterministic -- the same SEED
gives byte-identical files -- so the dataset can be rebuilt and diffed.

    python build_dataset.py            # writes data/incidents.jsonl
    python build_dataset.py --check    # rebuilds in memory, fails if the file differs or any
                                       # record violates the schema / safety rules
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

GENERATOR_VERSION = "1.0.0"
SEED = 20261029
VARIANTS_PER_FAULT = 3
OUT = Path(__file__).parent / "data" / "incidents.jsonl"

NAMESPACES = ["shop", "payments", "web", "data", "ml-serving"]
WORKLOADS = ["checkout", "catalog", "gateway", "ledger", "search", "recs", "auth", "mailer"]


def _oomkilled(rng: random.Random, ns: str, wl: str) -> dict:
    limit = rng.choice([128, 256, 512])
    peak = int(limit * rng.uniform(0.96, 1.0))
    restarts = rng.randrange(4, 40)
    pod = f"{wl}-{rng.randrange(16**8):08x}-x{rng.randrange(1000):03d}"
    return {
        "question": f"Why does {wl} in {ns} keep restarting?",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get pods -n {ns} -l app={wl}",
             "output": f"NAME  READY  STATUS  RESTARTS  AGE\n{pod}  0/1  CrashLoopBackOff  {restarts}  2h"},
            {"tool": "kubectl", "query": f"kubectl describe pod {pod} -n {ns}",
             "output": f"Last State: Terminated\n  Reason: OOMKilled\n  Exit Code: 137\nLimits:\n  memory: {limit}Mi"},
            {"tool": "promql",
             "query": f'max(container_memory_working_set_bytes{{namespace="{ns}",pod="{pod}"}}) / 1048576',
             "output": f"{peak}"},
        ],
        "root_cause": f"Container exceeded its {limit}Mi memory limit (working set peaked at {peak}Mi) and was OOMKilled.",
        "fix": {"action": "raise memory limit", "command": f"kubectl set resources deployment/{wl} -n {ns} --limits=memory={limit * 2}Mi"},
    }


def _crashloop_config(rng: random.Random, ns: str, wl: str) -> dict:
    key = rng.choice(["DATABASE_URL", "REDIS_HOST", "PAYMENT_API_KEY", "KAFKA_BROKERS"])
    pod = f"{wl}-{rng.randrange(16**8):08x}-y{rng.randrange(1000):03d}"
    return {
        "question": f"{wl} in {ns} is in CrashLoopBackOff, what is wrong?",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get pods -n {ns} -l app={wl}",
             "output": f"NAME  READY  STATUS  RESTARTS  AGE\n{pod}  0/1  CrashLoopBackOff  {rng.randrange(5, 30)}  45m"},
            {"tool": "kubectl", "query": f"kubectl logs {pod} -n {ns} --previous",
             "output": f"FATAL: required environment variable {key} is not set\nexit status 1"},
            {"tool": "kubectl", "query": f"kubectl get deployment {wl} -n {ns} -o jsonpath='{{.spec.template.spec.containers[0].env[*].name}}'",
             "output": "LOG_LEVEL PORT"},
        ],
        "root_cause": f"The container exits at startup because {key} is missing from its environment.",
        "fix": {"action": "add the missing variable", "command": f"kubectl set env deployment/{wl} -n {ns} {key}=<value-from-your-secret-store>"},
    }


def _imagepull(rng: random.Random, ns: str, wl: str) -> dict:
    tag = f"v{rng.randrange(1, 4)}.{rng.randrange(0, 20)}.{rng.randrange(0, 9)}"
    pod = f"{wl}-{rng.randrange(16**8):08x}-z{rng.randrange(1000):03d}"
    return {
        "question": f"Pods for {wl} in {ns} never start.",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get pods -n {ns} -l app={wl}",
             "output": f"NAME  READY  STATUS  RESTARTS  AGE\n{pod}  0/1  ImagePullBackOff  0  12m"},
            {"tool": "kubectl", "query": f"kubectl get events -n {ns} --field-selector involvedObject.name={pod}",
             "output": f'Warning  Failed  kubelet  Failed to pull image "registry.example.test/{wl}:{tag}": not found'},
        ],
        "root_cause": f"Image tag {tag} does not exist in registry.example.test/{wl}; the kubelet cannot pull it.",
        "fix": {"action": "roll back to a tag that exists", "command": f"kubectl rollout undo deployment/{wl} -n {ns}"},
    }


def _stuck_rollout(rng: random.Random, ns: str, wl: str) -> dict:
    path = rng.choice(["/healthz", "/ready", "/status"])
    bad = rng.choice(["/health", "/readyz", "/ping"])
    new, old = rng.randrange(1, 3), rng.randrange(2, 5)
    return {
        "question": f"The rollout of {wl} in {ns} is stuck.",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl rollout status deployment/{wl} -n {ns} --timeout=10s",
             "output": f"Waiting for deployment \"{wl}\" rollout to finish: {new} out of {new + old} new replicas have been updated..."},
            {"tool": "kubectl", "query": f"kubectl describe pod -n {ns} -l app={wl}",
             "output": f"Readiness probe failed: HTTP probe failed with statuscode: 404\n  Readiness: http-get http://:8080{bad}"},
            {"tool": "logql", "query": f'{{namespace="{ns}",app="{wl}"}} |= "GET {bad}"',
             "output": f'404 GET {bad} (the app serves {path})'},
        ],
        "root_cause": f"The new revision's readiness probe targets {bad}, but the app serves {path}; new pods never become Ready so the rollout cannot progress.",
        "fix": {"action": "roll back the bad revision", "command": f"kubectl rollout undo deployment/{wl} -n {ns}"},
    }


def _pending_cpu(rng: random.Random, ns: str, wl: str) -> dict:
    req = rng.choice([2, 4, 8])
    nodes = rng.randrange(3, 7)
    pod = f"{wl}-{rng.randrange(16**8):08x}-p{rng.randrange(1000):03d}"
    return {
        "question": f"Why is {wl} pending in {ns}?",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get pod {pod} -n {ns}",
             "output": f"NAME  READY  STATUS  RESTARTS  AGE\n{pod}  0/1  Pending  0  20m"},
            {"tool": "kubectl", "query": f"kubectl describe pod {pod} -n {ns}",
             "output": f"Warning  FailedScheduling  0/{nodes} nodes are available: {nodes} Insufficient cpu.\nRequests:\n  cpu: {req}"},
        ],
        "root_cause": f"The pod requests {req} CPU and none of the {nodes} nodes has that much unallocated; the scheduler cannot place it.",
        "fix": {"action": "lower the CPU request", "command": f"kubectl set resources deployment/{wl} -n {ns} --requests=cpu={max(req // 4, 1) * 500}m"},
    }


def _pvc_unbound(rng: random.Random, ns: str, wl: str) -> dict:
    sc = rng.choice(["fast-ssd", "gold", "ceph-block"])
    size = rng.choice([10, 50, 100])
    pod = f"{wl}-{rng.randrange(16**8):08x}-v{rng.randrange(1000):03d}"
    return {
        "question": f"{wl} in {ns} is stuck in Pending with a volume problem.",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get pvc -n {ns}",
             "output": f"NAME  STATUS  STORAGECLASS  CAPACITY\n{wl}-data  Pending  {sc}  {size}Gi"},
            {"tool": "kubectl", "query": "kubectl get storageclass",
             "output": "NAME  PROVISIONER\nstandard (default)  rancher.io/local-path"},
            {"tool": "kubectl", "query": f"kubectl describe pvc {wl}-data -n {ns}",
             "output": f'Warning  ProvisioningFailed  storageclass.storage.k8s.io "{sc}" not found'},
        ],
        "root_cause": f"PVC {wl}-data names StorageClass {sc!r}, which does not exist in the cluster, so the volume never binds.",
        "fix": {"action": "recreate the PVC with an existing StorageClass", "command": f"kubectl delete pvc {wl}-data -n {ns}"},
        "_pod": pod,
    }


def _node_notready(rng: random.Random, ns: str, wl: str) -> dict:
    node = f"worker-{rng.randrange(1, 9)}"
    cond = rng.choice(["MemoryPressure", "DiskPressure", "PIDPressure"])
    pods = rng.randrange(8, 30)
    return {
        "question": f"Workloads on {node} are failing, is the node healthy?",
        "evidence": [
            {"tool": "kubectl", "query": "kubectl get nodes",
             "output": f"NAME  STATUS  ROLES  AGE\n{node}  NotReady  <none>  41d"},
            {"tool": "kubectl", "query": f"kubectl describe node {node}",
             "output": f"Conditions:\n  {cond}  True  KubeletHasInsufficient{cond[:-8]}\n  Ready  False  KubeletNotReady"},
            {"tool": "kubectl", "query": f"kubectl get pods -A --field-selector spec.nodeName={node} --no-headers",
             "output": f"{pods} pods"},
        ],
        "root_cause": f"Node {node} reports {cond}=True and Ready=False; its {pods} pods are affected and will be evicted.",
        "fix": {"action": "cordon the node to stop new placements", "command": f"kubectl cordon {node}"},
    }


def _no_endpoints(rng: random.Random, ns: str, wl: str) -> dict:
    sel, lab = rng.choice([("app=web", "app=webapp"), ("tier=api", "tier=backend"), ("name=svc", "name=service")])
    return {
        "question": f"Requests to service {wl} in {ns} fail with connection refused.",
        "evidence": [
            {"tool": "kubectl", "query": f"kubectl get endpoints {wl} -n {ns}",
             "output": f"NAME  ENDPOINTS\n{wl}  <none>"},
            {"tool": "kubectl", "query": f"kubectl get svc {wl} -n {ns} -o jsonpath='{{.spec.selector}}'",
             "output": sel},
            {"tool": "kubectl", "query": f"kubectl get pods -n {ns} --show-labels",
             "output": f"NAME  READY  STATUS  LABELS\n{wl}-0  1/1  Running  {lab}"},
        ],
        "root_cause": f"Service selector {sel} matches no pod; the running pod is labelled {lab}, so the Service has no endpoints.",
        "fix": {"action": "correct the Service selector", "command": f"kubectl patch svc {wl} -n {ns} -p '{{\"spec\":{{\"selector\":{{\"{lab.split('=')[0]}\":\"{lab.split('=')[1]}\"}}}}}}'"},
    }


FAULTS = {
    "oomkilled": _oomkilled,
    "crashloop_missing_env": _crashloop_config,
    "imagepull_backoff": _imagepull,
    "stuck_rollout_bad_probe": _stuck_rollout,
    "pending_insufficient_cpu": _pending_cpu,
    "pvc_storageclass_missing": _pvc_unbound,
    "node_notready": _node_notready,
    "service_no_endpoints": _no_endpoints,
}


def build() -> list[dict]:
    records = []
    for fault, make in FAULTS.items():
        for i in range(VARIANTS_PER_FAULT):
            rng = random.Random(f"{SEED}:{fault}:{i}")
            ns, wl = rng.choice(NAMESPACES), rng.choice(WORKLOADS)
            body = make(rng, ns, wl)
            body.pop("_pod", None)
            fix = body.pop("fix")
            records.append({
                "id": f"ki-syn-{fault}-{i}",
                "fault_class": fault,
                "synthetic": True,
                "generator_version": GENERATOR_VERSION,
                "namespace": ns,
                "workload": wl,
                **body,
                "proposed_fix": {**fix, "mutating": True, "requires_approval": True},
            })
    return records


def render(records: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in records)


REQUIRED = {"id", "fault_class", "synthetic", "generator_version", "namespace", "workload",
            "question", "evidence", "root_cause", "proposed_fix"}
TOOLS = {"kubectl", "promql", "logql"}


def validate(records: list[dict]) -> list[str]:
    """Return every rule violation; an empty list means the dataset is sound."""
    problems = []
    ids = [r.get("id") for r in records]
    if len(ids) != len(set(ids)):
        problems.append("duplicate ids")
    if len({r.get("fault_class") for r in records}) < 6:
        problems.append("fewer than 6 distinct fault classes (epic #275 asks for 6+)")
    for r in records:
        rid = r.get("id", "?")
        if missing := REQUIRED - r.keys():
            problems.append(f"{rid}: missing {sorted(missing)}")
            continue
        if r["synthetic"] is not True:
            problems.append(f"{rid}: synthetic must be true")
        if not r["evidence"]:
            problems.append(f"{rid}: no evidence")
        for ev in r["evidence"]:
            if ev.get("tool") not in TOOLS:
                problems.append(f"{rid}: unknown tool {ev.get('tool')!r}")
            if ev.get("tool") == "kubectl" and not ev["query"].startswith("kubectl get ") \
                    and not ev["query"].startswith(("kubectl describe ", "kubectl logs ", "kubectl rollout status ")):
                problems.append(f"{rid}: evidence query is not a read-only kubectl verb: {ev['query']!r}")
        fix = r["proposed_fix"]
        if fix.get("mutating") is not True or fix.get("requires_approval") is not True:
            problems.append(f"{rid}: every proposed fix must be mutating=true and requires_approval=true")
        if not fix.get("command", "").startswith("kubectl "):
            problems.append(f"{rid}: fix command must be a kubectl command")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="verify, do not write")
    args = ap.parse_args(argv)
    records = build()
    problems = validate(records)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    text = render(records)
    if args.check:
        if not OUT.exists():
            print(f"{OUT} does not exist; run without --check", file=sys.stderr)
            return 1
        if OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT} differs from a fresh build; rebuild it", file=sys.stderr)
            return 1
        print(f"ok: {len(records)} records, {len({r['fault_class'] for r in records})} fault classes")
        return 0
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {len(records)} records to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
