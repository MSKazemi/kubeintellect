---
description: >-
  The KubeIntellect container image — what it contains, how to build and push it,
  and how to configure it for Docker Compose vs Kubernetes.
---

# Container Image

## What the image is

The KubeIntellect image is a **stateless, config-free artifact**. Build it once, push it to a registry, and run it anywhere — the same image works in Docker Compose (local) and Kubernetes (Helm) by changing only the environment variables you inject into it.

**What is inside:**

| Included | Why |
|---|---|
| `packages/kubeintellect-server/app/` — Python application | The server itself |
| Python virtualenv | All dependencies, pre-installed and bytecode-compiled |
| `kubectl` binary | Pinned version, SHA256-verified at build time |
| `ca-certificates` | TLS verification for Azure OpenAI, LangSmith, Langfuse |

**What is NOT inside:**

| Excluded | Why |
|---|---|
| Docs, markdown, plans | Not needed at runtime |
| `.env` / secrets | Never bake credentials into an image |
| Helm charts, compose files, scripts | Deploy tooling belongs outside the image |
| Tests, build tools, `uv` | Build-stage only — stripped in the final image |

> The build names its runtime extras one by one (`--extra tracing --extra metrics`) rather than
> passing `--all-extras`. `kube-q` declares its test and lint toolchain as a PEP 621 **extra**
> called `dev`, and an extra is not a dependency-group — so `--all-extras` re-added exactly what
> `--no-dev` excludes, and every image published up to and including `2.2.0` carries `pytest`,
> `mypy` and `ruff` inside the runtime venv. Naming the extras removes 127 MB.

---

## Build

```bash
docker build -t kubeintellect:latest .
```

For CI/CD — pass image metadata so the OCI labels are meaningful:

```bash
docker build \
  --build-arg VERSION=$(git describe --tags --always) \
  --build-arg GIT_SHA=$(git rev-parse HEAD) \
  -t kubeintellect:latest .
```

Override the `kubectl` version (default: `v1.32.4`):

```bash
docker build --build-arg KUBECTL_VERSION=v1.33.0 -t kubeintellect:latest .
```

> Check the current stable version at: <https://dl.k8s.io/release/stable.txt>

The image also carries Helm 4 for the read-only `run_helm` tool. To change the version, pass `HELM_VERSION`
together with the `HELM_SHA256` of its `linux-amd64` archive; the build fails if they do not match.

---

## Push to a registry

```bash
# Tag for your registry
docker tag kubeintellect:latest ghcr.io/mskazemi/kubeintellect:latest

# Push
docker push ghcr.io/mskazemi/kubeintellect:latest
```

Once pushed, both `docker-compose.yaml` and the Helm chart reference this image by tag — no rebuild needed per environment.

---

## How configuration reaches the container

The image reads all settings from environment variables. It has no built-in defaults for secrets or service addresses — those must be supplied at runtime.

```
┌───────────────────────────┐     ┌───────────────────────────┐
│    Docker Compose         │     │    Kubernetes (Helm)      │
│                           │     │                           │
│  .env file                │     │  ConfigMap (non-secret)   │
│  ┌──────────────────────┐ │     │  ┌──────────────────────┐ │
│  │ LLM_PROVIDER=azure   │ │     │  │ LLM_PROVIDER=azure   │ │
│  │ PROMETHEUS_URL=...   │ │─────│  │ PROMETHEUS_URL=...   │ │
│  │ POSTGRES_PASSWORD=.. │ │     │  └──────────────────────┘ │
│  └──────────────────────┘ │     │                           │
│                           │     │  Secret (sensitive)       │
│  env: block               │     │  ┌──────────────────────┐ │
│  ┌──────────────────────┐ │     │  │ AZURE_OPENAI_API_KEY │ │
│  │ POSTGRES_HOST=       │ │     │  │ POSTGRES_PASSWORD=.. │ │
│  │   postgres           │ │     │  └──────────────────────┘ │
│  └──────────────────────┘ │     │                           │
└───────────────────────────┘     └───────────────────────────┘
              │                                 │
              └─────────────┬───────────────────┘
                            ▼
              ┌─────────────────────────┐
              │   kubeintellect:latest  │
              │  (same image, always)   │
              └─────────────────────────┘
```

---

## Kubernetes access

This is the most important configuration difference between the two deployment modes.

### Docker Compose — kubeconfig file

The container reads a kubeconfig file that is mounted from the host:

```yaml
# docker-compose.yaml
services:
  kubeintellect:
    volumes:
      - ${KUBECONFIG:-~/.kube/config}:/home/app/.kube/config:ro
```

The app user's home directory is `/home/app`. When `KUBECONFIG_PATH` is not set, the app defaults to `~/.kube/config` which resolves to `/home/app/.kube/config` — exactly where the volume is mounted.

To use a different kubeconfig:
```bash
KUBECONFIG=/path/to/other/config docker compose up -d
```

### Kubernetes (Helm) — ServiceAccount token

No kubeconfig file is needed. The Helm chart:

1. Creates a `ServiceAccount` (`kubeintellect-sa`) bound to RBAC roles you configure
2. Sets `KUBECONFIG_PATH: ""` in the ConfigMap

When `KUBECONFIG_PATH` is empty, `kubectl` skips kubeconfig file loading and uses the pod's mounted ServiceAccount token at `/var/run/secrets/kubernetes.io/serviceaccount/token` automatically.

RBAC scope is controlled in `values.yaml`:

```yaml
rbac:
  clusterAdmin: false         # full cluster admin — use only in dev
  createNamespaced: true      # read within specific namespaces
  createClusterReadOnly: true # read-only across all namespaces
  createClusterOps: false     # write ops (delete/patch/scale) — enable per env, always HITL-gated
  allowExec: false            # pods/exec — off by default to protect secrets
```

On a managed cluster that authenticates outbound calls (Prometheus, Loki, an LLM provider) via a
cloud-native workload identity rather than a static key, annotate the ServiceAccount instead of
injecting credentials as secrets — e.g. IRSA on EKS:

```bash
helm install kubeintellect ./deploy/helm/kubeintellect \
  --set secrets.adminApiKeys="ki-admin-$(openssl rand -hex 12)" \
  --set serviceAccount.annotations."eks\.amazonaws\.com/role-arn"=arn:aws:iam::<account>:role/<role>
```

`serviceAccount.annotations` is empty by default and has no effect unless set.

> **Community-verified on EKS ([#239](https://github.com/MSKazemi/kubeintellect/issues/239)).**
> On EKS `1.34.11`, with the annotation above applied, the pod carried no static AWS keys and no
> kubeconfig, and with EC2 instance metadata blocked the AWS SDK still authenticated through
> `AssumeRoleWithWebIdentity` and resolved the expected role — so the credential really is coming
> from the projected ServiceAccount token and not from a fallback.
>
> Two things that verification makes clear. The runtime image ships **no AWS SDK** — `boto3` is
> not a dependency — so reproducing the check means bringing one into the pod yourself. And
> KubeIntellect's own server code calls no AWS API today: Bedrock is reached as an
> OpenAI-compatible endpoint with a bearer key ([aws.md](aws.md#amazon-bedrock)), not through IAM.
> This annotation is therefore the supported way to give the pod an AWS identity for anything
> *you* add that needs one — a sidecar, or an IAM-fronted Prometheus or Loki — and the mechanism
> is confirmed working ahead of anything in the app depending on it.

---

## Observability (optional)

Leave any of these empty — the app works without them. `kubectl`-based queries are always available regardless.

### Prometheus

Enables PromQL metric queries through the agent.

| Mode | Value |
|---|---|
| Docker Compose | `PROMETHEUS_URL=http://localhost:9090` |
| Kubernetes | `config.prometheusUrl: http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090` |

### Loki

Enables LogQL log queries through the agent.

| Mode | Value |
|---|---|
| Docker Compose | `LOKI_URL=http://localhost:3100` |
| Kubernetes | `config.lokiUrl: http://loki.monitoring.svc.cluster.local:3100` |

### Langfuse (LLM tracing)

Sends every LLM call to Langfuse so you can inspect prompts, token counts, and latency.

| Variable | docker-compose | Kubernetes |
|---|---|---|
| `LANGFUSE_ENABLED` | `LANGFUSE_ENABLED=true` in `.env` | `config.langfuseEnabled: true` |
| `LANGFUSE_HOST` | `LANGFUSE_HOST=http://localhost:3001` | `config.langfuseHost: http://langfuse-web.monitoring.svc.cluster.local:3000` |
| `LANGFUSE_PUBLIC_KEY` | In `.env` | In Helm `secrets.langfusePublicKey` |
| `LANGFUSE_SECRET_KEY` | In `.env` | In Helm `secrets.langfuseSecretKey` |

---

## All environment variables at a glance

These are the variables the container reads. For full details on each, see the [Configuration Reference](../configuration.md).

=== "Kubernetes access"

    | Variable | Default | Notes |
    |---|---|---|
    | `KUBECONFIG_PATH` | `~/.kube/config` | Empty string = in-cluster ServiceAccount (Helm) |
    | `KUBECTL_TIMEOUT_SECONDS` | `30` | Read operations |
    | `KUBECTL_DESTRUCTIVE_TIMEOUT_SECONDS` | `300` | Write operations |
    | `KUBECTL_BLOCKED_NAMESPACES` | `kubeintellect,monitoring,kube-system,...` | Agent can never touch these |
    | `KUBECTL_BLOCKED_RESOURCES` | `secret,secrets,serviceaccount,...` | Agent can never access these |

=== "LLM provider"

    | Variable | Default | Notes |
    |---|---|---|
    | `LLM_PROVIDER` | `openai` | `openai`, `azure`, `qwen`, `anthropic` (needs `CORTEX_V4_ENABLED=true`) or `local` |
    | `OPENAI_BASE_URL` | — | OpenAI-compatible endpoint. **Required for `local`** (in a pod, the model server's Service URL — `localhost` is the pod itself) |
    | `LOCAL_LLM_PROBE_TIMEOUT_SECONDS` | `180` | `local` only: per-model startup tool-call probe timeout. The Helm chart sizes a `startupProbe` from it |
    | `AZURE_OPENAI_API_KEY` | — | Required for `azure` |
    | `AZURE_OPENAI_ENDPOINT` | — | Required for `azure` |
    | `AZURE_OPENAI_API_VERSION` | `2024-02-01` | |
    | `AZURE_COORDINATOR_DEPLOYMENT` | `gpt-4o` | |
    | `AZURE_SUBAGENT_DEPLOYMENT` | `gpt-4o-mini` | |
    | `OPENAI_API_KEY` | — | Required for `openai` |
    | `OPENAI_COORDINATOR_MODEL` | `gpt-6-luna` | |
    | `OPENAI_SUBAGENT_MODEL` | `gpt-6-luna` | |

=== "Database"

    | Variable | Default | Notes |
    |---|---|---|
    | `DATABASE_URL` | — | Full DSN — overrides all `POSTGRES_*` vars |
    | `POSTGRES_HOST` | `localhost` | `postgres` in docker-compose |
    | `POSTGRES_PORT` | `5432` | |
    | `POSTGRES_DB` | `kubeintellect` | |
    | `POSTGRES_USER` | `kubeintellect` | |
    | `POSTGRES_PASSWORD` | — | **Required — no default in production** |

=== "Observability"

    | Variable | Default | Notes |
    |---|---|---|
    | `PROMETHEUS_URL` | `""` | Leave empty to disable |
    | `LOKI_URL` | `""` | Leave empty to disable |
    | `PROMQL_DETECTION_ENABLED` | `false` | Evaluate playbook `promql:` detectors. Needs `PROMETHEUS_URL` (the chart refuses to render without it) |
    | `PROMQL_DETECTION_INTERVAL_SECONDS` | `30` | Floored at 5 by the server |
    | `LANGFUSE_ENABLED` | `false` | |
    | `LANGFUSE_HOST` | `""` | |
    | `LANGFUSE_PUBLIC_KEY` | — | |
    | `LANGFUSE_SECRET_KEY` | — | |

=== "Auth & App"

    | Variable | Default | Notes |
    |---|---|---|
    | `KUBEINTELLECT_ADMIN_KEYS` | `""` | Comma-separated bearer tokens |
    | `KUBEINTELLECT_OPERATOR_KEYS` | `""` | Medium-risk ops only |
    | `KUBEINTELLECT_READONLY_KEYS` | `""` | Read-only |
    | `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
    | `LOG_FORMAT` | `text` | `text` or `json` |
    | `ALLOWED_ORIGINS` | `http://localhost:3080` | CORS — comma-separated |
    | `SELF_GOVERN_ENABLED` | `false` | Exactly-once irreversible calls + grounding check (ADR-007/008/009). Needs the Postgres flight recorder with schema v3 (`kubeintellect db-init`) |
    | `POSTMORTEM_MIN_GROUNDING` | `0.9` | Share of supported claims below which the LLM postmortem narrative is withheld (0.0–1.0) |

    In the Helm chart these are `config.llmProvider`, `secrets.openaiBaseUrl`, `config.localLlmProbeTimeoutSeconds`, `config.promqlDetectionEnabled`, `config.promqlDetectionIntervalSeconds`, `config.selfGovernEnabled` and `config.postmortemMinGrounding`; all default to the server defaults above.

---

## Security properties of the image

- Runs as non-root user `app` (UID/GID 1001) — enforced at the OS level
- `PYTHONDONTWRITEBYTECODE=1` — no `.pyc` writes at runtime
- No shell, no package manager, no build tools in the final image
- `curl` is never in the runtime image — kubectl is fetched in a separate build stage and copied as a binary only
- All TLS certificates updated from Debian's `ca-certificates` package at build time
