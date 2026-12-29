---
description: >-
  Complete reference for all KubeIntellect environment variables — LLM provider, authentication, database, kubectl settings, and observability.
---

# Configuration Reference

All KubeIntellect settings are environment variables. They can be set in:

- Shell environment — **highest priority**, overrides every file
- `~/.kubeintellect/.env` — written by `kubeintellect init`; used for pip installs
- `.env` in the project directory — used for dev overrides
- Helm `values.yaml` (in-cluster deploy) — maps to a Kubernetes Secret and ConfigMap, which
  reach the process as shell environment variables and therefore win

`init`, `status`, `serve` and `db-init` resolve configuration through the same loader, so those
four agree with each other.

!!! warning "The two `.env` files, and which one wins, depends on how the server was started"

    Measured 2026-08-28 with one key set differently in both files:

    | how the server starts | which file wins |
    |---|---|
    | `kubeintellect serve` | `~/.kubeintellect/.env` — the CLI exports it into the environment first, and a real environment variable outranks every file |
    | `uvicorn`, the container image, the Helm chart | **`./.env` in the working directory** — `Settings` lists it last, and the last file has priority |

    So a project `.env` **can** override values from `~/.kubeintellect/.env`, including
    `KUBEINTELLECT_ADMIN_KEYS`, for a server that was not started through the CLI. An earlier
    version of this page said the opposite; it described the `kubeintellect serve` path only.

    Two practical consequences until the precedence is unified:

    - keep credentials in **one** of the two files, not both;
    - `kubeintellect status` now names every `.env` it read and says so when both set the same
      key to different values.

This reference covers the application's per-version `v4/.env` settings. A separate
repo-**root** `.env` holds shared infrastructure config used by the root Makefile
(e.g. `langfuse-install`); `make langfuse-provision` fans the `LANGFUSE_*` keys
from there into `v4/.env`.

**Quickest way to change a value:**

```bash
kubeintellect set KEY=VALUE          # updates ~/.kubeintellect/.env; restarts service if active
kubeintellect set A=1 B=2 C=3        # multiple values at once
```

---

## pip install — complete `.env` template {#pip-install-template}

Skip the interactive wizard and configure manually. Copy the block below, save it to
`~/.kubeintellect/.env`, fill in the values marked `← change this`, and run
`kubeintellect serve`.

```bash
# ~/.kubeintellect/.env
# KubeIntellect local configuration
# Update a value at any time: kubeintellect set KEY=VALUE


# ═══════════════════════════════════════════════════════
# REQUIRED — fill in exactly one LLM provider
# ═══════════════════════════════════════════════════════

LLM_PROVIDER=openai                     # openai | azure | qwen | anthropic | local

# ── Option A: OpenAI ─────────────────────────────────────────────────────────
OPENAI_API_KEY=sk-...                   # ← your key (platform.openai.com/api-keys)
OPENAI_COORDINATOR_MODEL=gpt-6-luna
OPENAI_SUBAGENT_MODEL=gpt-6-luna

# ── Option B: Azure OpenAI ───────────────────────────────────────────────────
# Comment out the OpenAI lines above and uncomment these:
#
# LLM_PROVIDER=azure
# AZURE_OPENAI_API_KEY=                 # ← your key
# AZURE_OPENAI_ENDPOINT=https://YOUR-RESOURCE.openai.azure.com/  # ← your endpoint
# AZURE_COORDINATOR_DEPLOYMENT=gpt-4o
# AZURE_SUBAGENT_DEPLOYMENT=gpt-4o-mini
# AZURE_OPENAI_API_VERSION=2024-10-01-preview

# ── Option C: Alibaba Qwen Cloud / DashScope (OpenAI-compatible) ──────────────
# 'qwen' is a first-class provider: it auto-targets the DashScope endpoint and
# qwen-max / qwen-plus, so this is all you need.
# LLM_PROVIDER=qwen
# DASHSCOPE_API_KEY=sk-...              # your DashScope key (QWEN_API_KEY / OPENAI_API_KEY also accepted)
# Optional overrides (defaults shown):
# OPENAI_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1   # CN: dashscope.aliyuncs.com
# OPENAI_COORDINATOR_MODEL=qwen-max     # synthesis / large tier
# OPENAI_SUBAGENT_MODEL=qwen-plus       # parallel RCA subagents / small tier

# ── Option D: Anthropic / Claude (Cortex graph only) ─────────────────────────
# Requires CORTEX_V4_ENABLED=true — the server refuses to start without it.
# LLM_PROVIDER=anthropic
# CORTEX_V4_ENABLED=true
# ANTHROPIC_API_KEY=sk-ant-...
# ANTHROPIC_LARGE_MODEL=claude-sonnet-4-6
# ANTHROPIC_SMALL_MODEL=claude-haiku-4-5-20251001

# ── Option E: Local / self-hosted (Ollama, vLLM, LM Studio, llama.cpp) ───────
# No API key needed. The server checks the endpoint and tool calling before it
# starts. Full guide: docs/local-llm.md
# LLM_PROVIDER=local
# OPENAI_BASE_URL=http://localhost:11434/v1   # default for `local` (Ollama)
# OPENAI_COORDINATOR_MODEL=qwen2.5:14b        # must be served by your endpoint
# OPENAI_SUBAGENT_MODEL=qwen2.5:14b


# ═══════════════════════════════════════════════════════
# AUTHENTICATION  (optional — recommended for any non-localhost use)
# ═══════════════════════════════════════════════════════
#
# Leave all three empty for open-access mode (safe on localhost only).
# Generate a key:  openssl rand -hex 20
# kube-q uses:     KUBE_Q_API_KEY=<key>  in  ~/.kube-q/.env

# all ops + infra-ns writes (HITL still applies)
KUBEINTELLECT_SUPERADMIN_KEYS=
# e.g. ki-admin-a1b2c3d4e5
KUBEINTELLECT_ADMIN_KEYS=
KUBEINTELLECT_OPERATOR_KEYS=
KUBEINTELLECT_READONLY_KEYS=

# Optional — HMAC-signed demo keys. Set both to enable.
# AUTH_BACKEND=hmac
# DEMO_KEY_HMAC_SECRET=                 # openssl rand -hex 32


# ═══════════════════════════════════════════════════════
# KUBERNETES
# ═══════════════════════════════════════════════════════

KUBECONFIG_PATH=~/.kube/config          # change if your kubeconfig is elsewhere


# ═══════════════════════════════════════════════════════
# DATABASE  (no change needed for local use)
# ═══════════════════════════════════════════════════════
#
# SQLite is used automatically — no setup needed.
# To switch to PostgreSQL, uncomment and fill in:
# DATABASE_URL=postgresql://user:password@host:5432/kubeintellect


# ═══════════════════════════════════════════════════════
# OBSERVABILITY  (optional)
# ═══════════════════════════════════════════════════════

# e.g. http://prometheus.company.com
PROMETHEUS_URL=
# e.g. http://loki.company.com
LOKI_URL=
# e.g. http://tempo.company.com:3200 (unset = no trace tool)
TEMPO_URL=


# ═══════════════════════════════════════════════════════
# APP SETTINGS  (defaults are fine)
# ═══════════════════════════════════════════════════════

LOG_LEVEL=INFO
LOG_FORMAT=text
```

---

## LLM provider

| Variable | Default | Values | Description |
|---|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` \| `azure` \| `qwen` \| `anthropic` \| `local` | Which LLM backend to use. `qwen` is OpenAI-compatible via Alibaba DashScope (set `OPENAI_BASE_URL`); `local` is a self-hosted OpenAI-compatible server such as Ollama — see [Local / self-hosted LLM](local-llm.md); `anthropic` is served only by the V4 cortex graph — see the table below. |

Which providers each graph supports:

| Provider | ReAct graph (default) | Cortex graph (`CORTEX_V4_ENABLED=true`) |
|---|---|---|
| `openai` | ✅ | ✅ |
| `azure` | ✅ | ✅ |
| `qwen` | ✅ | ✅ |
| `anthropic` | ❌ **refused at startup** | ✅ (needs the `anthropic` extra; the container image has it) |
| `local` | ✅ | ✅ |

`LLM_PROVIDER=anthropic` with `CORTEX_V4_ENABLED=false` is a startup error, not a
fallback. The default ReAct graph ("the V2 graph" in the startup message) has no
Anthropic backend, and the server will not substitute
another vendor: it logs `LLM_PROVIDER=anthropic requires CORTEX_V4_ENABLED=true …` and
exits with status 1 before the port opens. Before
[#192](https://github.com/MSKazemi/kubeintellect/issues/192) this combination silently
sent every prompt, cluster data included, to OpenAI using `OPENAI_API_KEY`. Fix it by
setting `CORTEX_V4_ENABLED=true`, or by setting `LLM_PROVIDER` to the provider you
actually want.

**OpenAI:**

| Variable | Default | Description |
|---|---|---|
| `OPENAI_API_KEY` | — | Your OpenAI API key |
| `OPENAI_COORDINATOR_MODEL` | `gpt-6-luna` | Model for the coordinator agent |
| `OPENAI_SUBAGENT_MODEL` | `gpt-6-luna` | Model for domain subagents |

!!! warning "`gpt-4o` and `gpt-4o-mini` shut down on 2027-01-14"
    OpenAI [retires them](https://developers.openai.com/api/docs/deprecations) and names
    `gpt-6-luna` as the replacement, which is now the default. A configuration that already
    names a model keeps it: `kubeintellect init` and the Helm chart wrote the old names out, so
    change them by hand. The server warns at startup while a retiring model is configured.

The server sends `gpt-6-luna` and `gpt-6-sol` over Chat Completions with
`reasoning_effort="none"`. GPT-6.1 Terra and GPT-6.2 Sol use the Responses API for tool
calls and omit `temperature`, so detector authoring is not pinned to temperature 0 on those two.
These options are checked against the request the client builds, **not against the live
service**. No GPT-6 model has been evaluated for diagnostic quality. GPT-6 Astra and the other
GPT-6.1 and 6.2 models are not supported yet.

**Local / self-hosted** (`LLM_PROVIDER=local`) — uses the OpenAI variables above against your
own server. Guide: [Local / self-hosted LLM](local-llm.md).

| Variable | Default | Description |
|---|---|---|
| `OPENAI_BASE_URL` | `http://localhost:11434/v1` with `local` (empty → `api.openai.com` otherwise) | Your server's OpenAI-compatible URL. With `local` it is never empty, so requests cannot fall back to OpenAI. |
| `LOCAL_LLM_PROBE_TIMEOUT_SECONDS` | `180` | How long the startup check waits for each model's tool-calling probe; the first request loads the model. |

With `local`, `OPENAI_API_KEY` is optional (set it only if your server checks a key) and
`OPENAI_COORDINATOR_MODEL` / `OPENAI_SUBAGENT_MODEL` must name models your server serves.
Before opening its port, the server checks that the endpoint is reachable, that both models
are served, and that each one makes a tool call; if any check fails it exits with status 1
and says what to change. A model that cannot call tools is refused, because the agents read
the cluster only through tool calls.

**Azure OpenAI:**

| Variable | Default | Description |
|---|---|---|
| `AZURE_OPENAI_API_KEY` | — | Azure OpenAI API key |
| `AZURE_OPENAI_ENDPOINT` | — | Resource endpoint — must include protocol: `https://....openai.azure.com/` |
| `AZURE_OPENAI_API_VERSION` | `2024-10-01-preview` | API version. The default enables automatic prefix caching, which materially reduces cost on long coordinator prompts. |
| `AZURE_COORDINATOR_DEPLOYMENT` | `gpt-4o` | Deployment name for coordinator |
| `AZURE_SUBAGENT_DEPLOYMENT` | `gpt-4o-mini` | Deployment name for subagents |

---

## Database

KubeIntellect supports PostgreSQL (production) and SQLite (local/no-Docker).

`kubeintellect serve` auto-detects which to use — manual configuration is only needed to override the defaults.

### PostgreSQL

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | — | Full DSN — overrides all `POSTGRES_*` vars |
| `POSTGRES_HOST` | `localhost` | DB host (`postgres` when using docker-compose) |
| `POSTGRES_PORT` | `5432` | DB port |
| `POSTGRES_DB` | `kubeintellect` | Database name |
| `POSTGRES_USER` | `kubeintellect` | DB user |
| `POSTGRES_PASSWORD` | `password` | **Change this** |
| `POSTGRES_POOL_MIN_CONN` | `1` | Connection pool minimum |
| `POSTGRES_POOL_MAX_CONN` | `10` | Connection pool maximum |

### SQLite (local fallback)

| Variable | Default | Description |
|---|---|---|
| `USE_SQLITE` | `false` | Force SQLite mode (auto-set by `kubeintellect serve` if no postgres) |
| `SQLITE_PATH` | `~/.kubeintellect/kubeintellect.db` | Path to SQLite database file |

SQLite is included in `pip install kubeintellect` — no extra needed. State persists to disk across restarts.
Not used in Helm deployments (`DATABASE_URL` is always set there).

---

## Kubernetes access

KubeIntellect uses `kubectl` to interact with your cluster. `kubectl` must be installed and on PATH.

| Variable | Default | Description |
|---|---|---|
| `KUBECONFIG_PATH` | `~/.kube/config` | Path to kubeconfig file |
| `CLUSTER_ID` | *(derived)* | Explicit cluster identity — see below |
| `KUBECTL_TIMEOUT_SECONDS` | `30` | Timeout for read operations |
| `KUBECTL_DESTRUCTIVE_TIMEOUT_SECONDS` | `300` | Timeout for write operations |
| `KUBECTL_BLOCKED_NAMESPACES` | see below | Namespaces the agent will never touch |
| `KUBECTL_BLOCKED_RESOURCES` | `secret,secrets,...` | Resource types always blocked |
| `KUBECTL_ALLOWED_CONTEXTS` | *(empty)* | Other clusters a command may select with `--context=<name>` — see [multi-cluster](#multi-cluster) |
| `KUBECTL_CONTEXTS_KUBECONFIG` | *(empty = `KUBECONFIG_PATH`)* | The kubeconfig holding those contexts |

> **A namespace entry that cannot match protects nothing, and used to do so in silence.**
> Case is folded — `Kube-System` and `kube-system` are the same entry — because Kubernetes
> namespace names are always lowercase, so folding can only add protection. What folding cannot
> repair is reported: a glob (`kube-*`, which `AUTONOMY_A3_ALLOWLIST` supports and this setting
> does **not**), a slash, or anything else that is not an RFC 1123 label is logged at startup as
> `guard_config_unenforceable` and listed under `unenforceable_guard_config` in
> [`GET /v1/v5/status`](api-reference.md#get-v1v5status) and `kq v5-status`. The server still
> starts — a typo must not take the agent offline, only become impossible to miss.
>
> The same reporting covers `AUTONOMY_NAMESPACE_LEVELS`, where a dropped entry fails **open**
> (the namespace keeps the permissive default the override existed to tighten), and
> `AUTONOMY_A3_ALLOWLIST`, where a dropped entry fails closed.
>
> **`ALLOWED_ORIGINS` is covered too, and it is the one that fails in both directions.**
> Whitespace is now stripped, so the natural `http://a.example, http://b.example` works — until
> 2026-08-24 the second entry kept its leading space, `CORSMiddleware` compares origins as exact
> strings, and that origin was silently not allowed. What stripping cannot repair is reported: a
> trailing slash and a missing scheme can never match a browser `Origin` header, and **`*` is
> reported as a security problem, not a typo**. KubeIntellect sets `allow_credentials=True`, so
> with `*` the server echoes the *calling* origin back and marks it credentialed — the browser
> rule that refuses credentials against a wildcard is never reached. `*` here means any site a
> logged-in operator visits may call this API with their session. List the origins you mean.
>
> **`AUTONOMY_NAMESPACE_LEVELS` does not take globs, and its neighbour does.** The lookup is an
> exact match on the lowercased namespace name, so `prod-*=A0` is stored, matched by nothing, and
> leaves every `prod-` namespace on the permissive default — while `AUTONOMY_A3_ALLOWLIST` in the
> next row *does* honour `prod-*`, which is exactly what makes the mistake easy to make. Write one
> entry per namespace: `prod-web=A0,prod-api=A0`. Until 2026-08-20 that entry was reported as
> fine; it is now reported like any other unenforceable guard setting, with a message that says
> where globs do work.

> **Resource entries are matched by spelling, and only the spellings that can be derived.**
> Case is folded (`ConfigMap` = `configmap`) and singular/plural are treated as one resource
> (`configmap` also blocks `configmaps`, `ingress` also blocks `ingresses`) — measured
> 2026-08-20, neither held: `KUBECTL_BLOCKED_RESOURCES="ConfigMap"`, the spelling Kubernetes
> itself uses for `kind:`, blocked **nothing**. What is *not* derived is kubectl's **short
> names**: they come from API discovery and cannot be computed from a string, so blocking
> `configmaps` does **not** block `kubectl get cm`. List the short name explicitly if you want
> it covered. An entry that is not a resource type kubectl would accept at all (a glob, a
> slash) is reported like any other unenforceable guard setting.

> Both variables **replace** their list rather than extending it — adding one entry drops the
> rest. For namespaces that is intentional (letting the agent investigate `monitoring` is a
> legitimate choice), so repeat every entry you still want blocked. For resources, the four
> credential types `secret`, `secrets`, `serviceaccount`, `serviceaccounts` are re-added
> unconditionally and **cannot be configured away**.

**Laptop/pip mode**: uses your local `~/.kube/config` — no in-cluster setup needed.
**In-cluster (Helm) mode**: uses the mounted ServiceAccount — `KUBECONFIG_PATH` is ignored.

### Cluster identity {#cluster-identity}

Memory, learned failure patterns, episodes and findings are all scoped by a cluster id, so a fix
learned on a Kind dev cluster is not offered for the same symptom on production EKS. The id is
derived automatically, in this order:

1. `CLUSTER_ID`, if you set it — always wins.
2. The current kubeconfig context name, plus a short hash of the API-server URL.
3. A hash of the API-server URL alone.
4. The `kube-system` namespace UID, the conventional cluster identifier.
5. Otherwise the literal `unknown`.

**Set `CLUSTER_ID` whenever more than one cluster writes to the same database.** Steps 2 and 3
read a kubeconfig *file*, which an in-cluster deployment does not have — it authenticates with the
pod's ServiceAccount — and step 4 needs cluster-scoped read on namespaces, which the chart's
default namespaced Role (`rbac.clusterAdmin: false`) does not grant. In that configuration
identity falls through to `unknown`, and `unknown` is **not** an inert placeholder: recall matches
`cluster_id IN (<current>, 'unknown')`, so every cluster sharing the database reads every other
cluster's `unknown` rows. One cluster per database is unaffected; two are not.

With Helm, set it once in your values:

```yaml
config:
  clusterId: prod-eks-eu-west-1
```

The server logs a warning naming both the fallback and its consequence when identity cannot be
resolved. `kubectl logs deploy/kubeintellect | grep cluster_id` shows it.

Default blocked namespaces (safety fence):
```
kubeintellect, monitoring, kube-system, kube-public, kube-node-lease, ingress-nginx, cert-manager
```

### Multi-cluster {#multi-cluster}

**Default: one cluster.** A command cannot name another — `--context`, `--kubeconfig`, `--server` and the other
connection flags are refused, because which cluster KubeIntellect reaches is the deployment's decision, not the query's.

To let it reach other clusters, list them. Each name must be a context of `KUBECTL_CONTEXTS_KUBECONFIG` (empty = the
server's own `KUBECONFIG_PATH`):

```bash
KUBECTL_ALLOWED_CONTEXTS=prod-eu,staging
KUBECTL_CONTEXTS_KUBECONFIG=/etc/kubeintellect/clusters/config
```

With Helm, put that kubeconfig in a Secret (key `config`) and name it; the chart mounts it read-only and the home
cluster keeps the pod's own ServiceAccount:

```bash
kubectl -n kubeintellect create secret generic ki-clusters --from-file=config=./clusters.kubeconfig
helm upgrade … --set 'multiCluster.allowedContexts={prod-eu,staging}' --set multiCluster.kubeconfigSecret=ki-clusters
```

What a listed cluster allows:

- a command may carry **one** `--context=<listed name>` (exact, case-sensitive) and no other connection or identity
  flag; anything else is `[Protected]`. The answer starts with `[cluster: <name>]`;
- kubectl runs with a kubeconfig holding only that context (a read-only copy in a private directory, checked before
  each reuse), so the rollback capture, the dry-run preflight and the schema check read the same cluster;
- **a write on another cluster always asks**, even with auto-approve, and the prompt names the cluster;
- an autonomous investigation stays on the home cluster it was opened for;
- a `readonly` key reads another cluster as the read-only identity minted there (`kubeintellect-readonly` must exist
  on that cluster — install the chart's RBAC there — or the read fails closed);
- everything recorded for the call names its cluster: the exactly-once ledger (`SELF_GOVERN_ENABLED`), the rollback
  point (`context` field), the approval request (`cluster`); a fix on another cluster is not verified or learned by
  reflexion, whose memory is the home cluster's; and `kubectl config` is never run against another cluster;
- the cluster is never switched by editing a kubeconfig: `kubectl config use-context` (one shared file, every
  session) and `config set-credentials` (it could add a cluster nobody listed) stay refused.

The credentials of a listed context are whatever its kubeconfig entry holds; give each the least privilege it needs,
as for the home cluster.

---

## Authentication (RBAC)

Auth is optional. If no keys are set in any of the five lists *and* no
`DEMO_KEY_HMAC_SECRET` is configured, all requests are accepted (open access).

| Variable | Default | Description |
|---|---|---|
| `KUBEINTELLECT_SUPERADMIN_KEYS` | `""` | Comma-separated bearer tokens — admin capabilities + writes to infrastructure namespaces (still HITL-gated) |
| `KUBEINTELLECT_ADMIN_KEYS` | `""` | High + medium risk ops, always HITL-gated; infra-namespace writes blocked |
| `KUBEINTELLECT_OPERATOR_KEYS` | `""` | Medium-risk ops only (`patch`, `apply`, `scale`, `exec`, `create`, `run`); high-risk verbs (`delete`, `drain`, `replace`, `taint`) blocked |
| `KUBEINTELLECT_READONLY_KEYS` | `""` | Read-only; all writes rejected before reaching the agent |
| `KUBEINTELLECT_DASHBOARD_KEYS` | `""` | For a dashboard to hold: `GET` on `/v1/findings`, `/v1/digest`, `/v1/v5/status` and `/v1/auth/whoami` only. Everything else is `403`, including chat. A key listed here keeps this limit even if it is also listed under a role |

Generate a key: `openssl rand -hex 20`

Clients set the key via `Authorization: Bearer <key>` header, or `KUBE_Q_API_KEY` env var in kube-q.

### HMAC-signed demo keys (`AUTH_BACKEND=hmac`)

For public demo / browser-terminal deployments where you want anonymous
read-only access without restarting the server to add new keys, set
`AUTH_BACKEND=hmac` and `DEMO_KEY_HMAC_SECRET=<random>`. Keys of the form
`ki-ro-<base64url(email:exp_unix)>.<hmac_sha256_hex[:32]>` are then validated by
signature + expiry — no list lookup. Static `*_KEYS` continue to work; HMAC is
only consulted for tokens that look like `ki-ro-*`.

| Variable | Default | Description |
|---|---|---|
| `AUTH_BACKEND` | `static` | `static` (only the lists above) or `hmac` (also accept signed demo keys) |
| `DEMO_KEY_HMAC_SECRET` | — | Secret used to sign and verify demo keys. Generate with `openssl rand -hex 32`. Rotate to invalidate all outstanding demo keys instantly. |
| `DEMO_KEY_DEFAULT_TTL_HOURS` | `168` | Lifetime of a minted demo key (7 days) when the mint request does not specify one. |
| `DEMO_KEY_MAX_TTL_HOURS` | `720` | Upper bound (30 days) on the lifetime a demo key may be minted with. |

---

## kube-q CLI (set on the client machine)

| Variable | Default | Description |
|---|---|---|
| `KUBE_Q_URL` | `http://localhost:8000` | Backend URL: a KubeIntellect server you run. `kubeintellect init` writes it for you. |
| `KUBE_Q_API_KEY` | — | Bearer token (must match one of the `*_KEYS` above) |

For a local server, point `kq` at `http://localhost:8000`:

```bash
mkdir -p ~/.kube-q
echo "KUBE_Q_URL=http://localhost:8000" >> ~/.kube-q/.env
echo "KUBE_Q_API_KEY=ki-admin-xxx"     >> ~/.kube-q/.env
```

---

## Observability (optional)

| Variable | Default | Description |
|---|---|---|
| `PROMETHEUS_URL` | `""` | Prometheus endpoint; enables PromQL queries |
| `LOKI_URL` | `""` | Loki endpoint; enables LogQL queries |
| `TEMPO_URL` | `""` | Grafana Tempo query endpoint; adds the read-only [`query_tempo`](#traces-grafana-tempo) tool. Unset = the tool does not exist. |
| `GRAFANA_URL` | `""` | Grafana endpoint. Used only by the CLI to print dashboard links in `kubeintellect status` — the server never queries Grafana, so it is not a server setting. |

`kubeintellect init` sets these automatically when you choose to install the observability stack (NodePort URLs on a Kind cluster). For in-cluster deployments `PROMETHEUS_URL`/`LOKI_URL` are set via Helm `values.yaml`.

### Traces (Grafana Tempo)

Set `TEMPO_URL` (Helm: `config.tempoUrl`) to Tempo's query API, usually port 3200, and restart.
The agent then has `query_tempo`, which can search with
[TraceQL](https://grafana.com/docs/tempo/latest/traceql/) and read one trace by id. It sends
only `GET` requests, to `/api/search` and `/api/v2/traces/<id>`, so it needs a Tempo version
that serves the v2 trace endpoint.

- A Tempo that is unconfigured, unreachable or answering with something else is reported as an
  error, never as "no traces".
- `KUBECTL_BLOCKED_NAMESPACES` applies: a query naming a blocked namespace is refused, and spans
  whose `k8s.namespace.name` (or `namespace`) attribute is blocked are dropped. Spans carrying
  neither attribute are shown, so set `k8s.namespace.name` in your instrumentation or collector.
- Credential-shaped values in span names, attributes, events and error messages are redacted.
  This is pattern matching and cannot catch every secret (a bare literal in a SQL statement,
  for example).
- No authentication or tenant header is configurable. Basic auth can be given in the URL; a
  multi-tenant Tempo that requires `X-Scope-OrgID` needs a proxy that adds it.

If empty, kubectl-based queries still work — only metrics and log queries are unavailable.

---

## LLM tracing with Langfuse (optional)

| Variable | Default | Description |
|---|---|---|
| `LANGFUSE_ENABLED` | `false` | Enable Langfuse tracing (set to `true` by `make langfuse-provision`) |
| `LANGFUSE_PUBLIC_KEY` | — | Langfuse project public key — auto-filled by `make langfuse-provision` |
| `LANGFUSE_SECRET_KEY` | — | Langfuse project secret key — auto-filled by `make langfuse-provision` |
| `LANGFUSE_HOST` | — | Langfuse server URL. docker-compose: `http://localhost:3001`; in-cluster (Helm): `http://langfuse-web.monitoring.svc.cluster.local:3000`. The server also hands it to the SDK as `LANGFUSE_BASE_URL`; if you set `LANGFUSE_BASE_URL` yourself in the server's environment, yours wins. |
| `KI_VERSION` | `v4` | Per-version trace tag. Stamps every Langfuse trace with `version:<KI_VERSION>`; env-overridable. All KubeIntellect versions share one Langfuse project, so this tag is what lets cost/tokens be filtered per version. |
| `KI_BUILD_VERSION` | — | **Set by the container image, not by you.** The image installs dependencies but not the workspace packages, so `importlib.metadata` has no version to read and `/healthz` would report `0+unknown`. The Dockerfile exports the same value that stamps the OCI `org.opencontainers.image.version` label, and `/healthz` falls back to it. Ignored wherever the package is properly installed — an installed version always wins. |

Provision the keys instead of copying them by hand. From the repo root (or
`cd v4 && make langfuse-provision`):

```bash
make langfuse-provision
```

This auto-fills `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` into the app's
`v4/.env`, and also writes `LANGFUSE_ENABLED=true`, `LANGFUSE_HOST`, and the
headless-init seed vars (`LANGFUSE_INIT_ORG_ID`, `LANGFUSE_INIT_PROJECT_ID`,
`LANGFUSE_INIT_USER_EMAIL` / `LANGFUSE_INIT_USER_NAME` /
`LANGFUSE_INIT_USER_PASSWORD`) so a fresh Langfuse auto-creates the project on
first start. For Langfuse Cloud you can still paste your own keys.

All KubeIntellect versions share one Langfuse project; traces are distinguished
by the `version:vN` tag set from `KI_VERSION`.

Install the tracing extra:
```bash
pip install 'kubeintellect[tracing]'
```

---

## App settings

| Variable | Default | Description |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `LOG_FORMAT` | `text` | `text` or `json` |
| `DEBUG` | `false` | Enable FastAPI debug mode |
| `ALLOWED_ORIGINS` | `http://localhost:3080` | CORS allowed origins (comma-separated; whitespace is stripped). **Do not use `*`** — CORS runs with credentials enabled, so a wildcard lets any site call this API with an operator's session. Unmatchable and wildcard entries are reported under `unenforceable_guard_config`. |

---

## Agent behavior flags

Five additive behaviors shape how the KubeIntellect coordinator
investigates. Each is feature-flagged so you can disable without redeploying.

| Variable | Default | Values | Description |
|---|---|---|---|
| `KUBECTL_ERROR_HINTS_ENABLED` | `true` | `true` \| `false` | Append a one-line diagnostic hint to non-zero kubectl errors (e.g. NotFound → "verify namespace and name"). Original error preserved verbatim. |
| `MANIFEST_LINT_ENABLED` | `true` | `true` \| `false` | Before `apply`/`create`/`replace` with a stdin manifest, check every field's type and name against the cluster's own OpenAPI v3 schema and refuse the manifest with the wrong field named (e.g. `containers[0].command[2] is a mapping … quote the whole value`). Fails open: no schema for the kind, or the schema endpoint unreachable, means no check — never a false "valid". |
| `PREFLIGHT_DIFF_ENABLED` | `true` | `true` \| `false` | Before an **unattended** (auto-approved) `patch` (server dry run: `(no change)`) or `apply`/`replace` with a stdin manifest (`kubectl diff`): no difference → refused as a no-op; an API-server rejection → refused with the field path (server-side dry run). Fails open on anything else (e.g. no `diff` binary on the host). Chat sessions are not dry-run. |
| `SNAPSHOT_SUFFICIENCY_MODE` | `lenient` | `off` \| `lenient` \| `strict` | Bias the coordinator toward answering list-shaped questions from the pre-fetched snapshot when the cluster is healthy. `off` disables the bias entirely. `strict` = aggressive bias (opt-in). Always falls back to fresh data for logs, metrics, history, named resources, post-mutation, or freshness keywords. |
| `SNAPSHOT_FRESHNESS_SECONDS` | `30` | integer | Snapshot age beyond which the coordinator must re-fetch regardless of mode. |
| `INVESTIGATION_PLAN_ENABLED` | `true` | `true` \| `false` | Coordinator emits an `INVESTIGATION_PLAN:` block for queries needing 3+ tool calls; surfaced via SSE `PlanEvent`. |
| `PLAYBOOKS_ENABLED` | `true` | `true` \| `false` | When a snapshot matches a known failure pattern (CrashLoopBackOff, OOMKilled, ImagePullBackOff, …), inject the matching playbook(s) from `app/agent/playbooks/*.yaml` into the coordinator's system prompt. |

### Agent loop budgets

Two runaway backstops on the agent's own loops. They are a **safety** control, not a
performance knob: an agent that fails to terminate keeps *acting*, and the coordinator is the
loop that holds the write-capable toolset.

LangGraph 1.x defaults `recursion_limit` to **10007** (~3,300 ReAct steps), which is not a
bound in any practical sense. KubeIntellect sets both limits explicitly instead. The defaults
are deliberately generous — set well above any observed real usage — so they only ever fire on
a genuine runaway.

**Exhausting either budget halts and escalates to you, with everything found so far.** It never
truncates silently and never fails the request with a bare error.

| Variable | Default | Values | Description |
|---|---|---|---|
| `AGENT_GRAPH_RECURSION_LIMIT` | `120` | integer > 0 | Whole-turn budget for the outer graph. A turn costs 3 steps plus 2 per coordinator↔investigation cycle, so `120` allows ~58 cycles. Exhaustion returns the partial turn plus an explanation. |
| `AGENT_COORDINATOR_RECURSION_LIMIT` | `150` | integer > 0 | Tool-call budget for the coordinator's inner ReAct loop. Each step costs 2 recursion units (model call + tool call); measured 2026-11-14, `150` allowed **74** tool calls in one coordinator turn. Exhaustion ends the turn with an explanation marked as an escalation, which an autonomous investigation records as `watchtower_escalated`, not done. |

The read-only RCA subagents carry their own fixed limit of `50` (~16 tool calls), set in
`app/agent/nodes/subagent.py`.

At the default limits LangGraph does not raise `GraphRecursionError` when the coordinator's loop runs out: its
`remaining_steps` check ends the loop with the plain message *"Sorry, need more steps to process this request."*
Both endings now produce the same escalation (measured 2026-11-14: before this, an unattended session that resent
one rejected command 73 times ended with that message and was recorded as done).

Lower either value to see the escalation path in a test environment. Raise
`AGENT_COORDINATOR_RECURSION_LIMIT` if you have investigations that legitimately need more
than ~50 tool calls — but prefer narrowing the question first, since a loop that long usually
means the agent is retrying a failing tool.

> **v5 experimental flags.** The additive, default-off v5 slices are gated by ~60
> `KI_V5_*` / `CORTEX_V5_ENABLED` variables, documented separately in
> [v5-experimental-flags.md](v5-experimental-flags.md). With all of them unset the
> server is byte-identical to V4.

---

## Reflexion flags {#reflexion-flags}

Controls the self-improvement subsystem that records outcomes and promotes
recurring, verified fix patterns into the prompt. Full design rationale in
[Reflexion Subsystem](reflexion.md).

| Variable | Default | Description |
|---|---|---|
| `REFLEXION_ENABLED` | `true` | Master switch — disables all reflexion writes and reads |
| `REFLEXION_MIN_CONFIDENCE` | `0.7` | Threshold below which outcomes are not loaded into prompts |
| `REFLEXION_VERIFY_RESOLUTION` | `true` | After a mutation, re-snapshot the cluster to verify the fix actually resolved the issue (R4). Adds ~150ms per mutation turn |
| `REFLEXION_REDACT_SECRETS` | `true` | Strip credentials/tokens/internal hostnames from stored manifests before write (R8) |
| `REFLEXION_PATTERN_COOLDOWN_HOURS` | `1` | Minimum gap between `occurrence_count` increments for the same `(pattern, cluster)` (R6) — prevents test-rig bursts from poisoning patterns |
| `REFLEXION_PATTERN_DECAY_DAYS` | `30` | Read-side filter — patterns with `last_seen_at` older than this are not injected |

**Retention.** Run `make db-purge` (or schedule it as a CronJob) to invoke the
SQL function `reflexion_purge(retain_outcomes_days, retain_patterns_days)`.
Defaults: 90 days for `rca_outcomes`, 30 days for unverified `failure_patterns`.
Verified patterns (`confidence >= 0.9`) are never purged by retention — only
by demotion.

---

## V4 {#v4}

Settings for the V4 surface: the flight recorder, the sensorium (always-on
detectors), the memory hierarchy, the V4 reasoning graph, watchtower autonomy,
and the Anthropic model provider.

### Flight recorder, sensorium, memory, cortex

| Variable | Default | Description |
|---|---|---|
| `FLIGHT_RECORDER_ENABLED` | `true` | Append-only, hash-chained decision log of every non-token event, keyed by episode (= session). A recorder outage degrades auditability, never availability. Requires PostgreSQL. |
| `SENSORIUM_ENABLED` | `true` | Always-on `kubectl --watch` perception feeding the detector engine (known-failure detection with zero LLM tokens). Degrades gracefully when kubectl/RBAC is unavailable. |
| `SENSORIUM_WATCH_NAMESPACES` | *empty (all)* | Namespaces the pod and event watch streams cover, comma-separated. Empty means `-A`. Nodes have no namespace and are always watched. **This is the one lever that scales perception on a large cluster, and it works by watching less** — `get pods -A --watch` relists the entire cluster on every reconnect (ADR-020). ⚠️ Scoping is a deliberate blind spot: `kq findings` and the morning digest report the scope as a perception gap, because an empty findings list from a scoped sensorium is not a statement about the cluster. |
| `SENSORIUM_QUEUE_MAXSIZE` | `10000` | Bounded buffer between the watch streams and the detector engine. Past this depth the **oldest** observation is dropped and a shed counter increments, so an overloaded sensorium reports lossy detection instead of growing until the container is OOMKilled. A warning is logged once at 80% of this depth — while nothing has been shed yet and there is still time to act. |
| `MEMORY_OBS_QUEUE_MAXSIZE` | `10000` | The **second** bounded buffer on the same observation stream. The sensorium sink calls both `engine.process()` and `enqueue_observation()`; the latter feeds this queue, drained onto the knowledge graph. Drops here are counted and reported as `observations_dropped` on `/healthz`. ⚠️ Raise it **together with** `SENSORIUM_QUEUE_MAXSIZE` — widening only one leaves the narrower queue dropping at its old depth, and the shed counter you were watching goes quiet while observations keep being lost. |
| `MEMORY_HIERARCHY_ENABLED` | `true` | Episodic (L1) + temporal knowledge-graph (L2) memory with a consolidation worker. PostgreSQL-native. |
| `MEMORY_HYBRID_RETRIEVAL` | `false` | **Memory V5 (experimental, ADR-014).** Episode recall fuses the `pg_trgm` channel with a full-text `ts_rank` channel via Reciprocal Rank Fusion. Additive; falls back to the trigram baseline on any error. Index-accelerated by `idx_episodes_fts` (functional GIN, no table rewrite). |
| `MEMORY_BITEMPORAL_ENABLED` | `false` | **Memory V5 (experimental, ADR-013).** Adds a transaction-time axis to the temporal KG (`ingested_at`/`retracted_at`): event-time `valid_from`, point-in-time `as_of()` queries, retract-not-delete supersede, and an ingest-lag freshness signal. PostgreSQL 16-compatible (plain columns + indexes). |
| `MEMORY_KG_PPR` | `false` | **Memory V5 (experimental, ADR-014).** Multi-hop blast-radius: pulls a bounded ≤3-hop subgraph around seed entities via a recursive CTE, then ranks related entities with in-process Personalized PageRank (dependency-free). Off ⇒ `ppr_blast_radius()` returns empty. |
| `MEMORY_WRITE_RECONCILE` | `false` | **Memory V5 (experimental, ADR-015).** Mem0-style write reconciliation for the extracted-fact path: ADD/UPDATE/RETRACT/NOOP against existing memory behind a salience gate (dedup + supersede). RETRACT sets `retracted_at` (never hard-deletes); defaults to ADD when confidence is low. Off ⇒ plain `open_edge`. |
| `MEMORY_PROMOTION` | `false` | **Memory V5 (experimental, ADR-016).** The learning loop: the consolidation worker promotes verified, recurring episodes into `semantic_rules` (IF→THEN); rules that recur enough go `active` (prompt-injected) and are eligible to seed a detector *candidate* (human-review-gated). Off ⇒ no promotion. |
| `MEMORY_IMPORTANCE` | `false` | **Memory V5 (experimental, ADR-017).** Importance/surprise-weighted retention: each episode write is scored for `importance` (incident severity) and `surprise` (KG-novelty proxy) on new `episodes.importance`/`surprise` columns; recall ranks **recency × importance × relevance** (importance affects *ranking only*, never retention/audit), and a surprise gate drops redundant *low-value* auto-writes (unverified + report-only near-duplicates). The novelty score needs the `pg_trgm` extension; where it cannot be computed the episode stores `surprise = NULL` (**not** `1.0`, which would claim the episode is maximally novel) and the gate does not fire — a failed score never blocks a write. Off ⇒ flat relevance+recency recall, all writes kept. |
| `MEMORY_PROSPECTIVE` | `false` | **Memory V5 (experimental, ADR-017).** First-class prospective memory: after an autonomous fix the watchtower records a "re-check condition C at/after T" (did the fix hold?) in a new `prospective_memory` table; the consolidation scheduler claims due re-checks (atomic `FOR UPDATE SKIP LOCKED`), fires each through the autonomy ladder (A0 namespaces never fire), and records the outcome. Firing performs a read-only re-read of the namespace and grades it `resolved` / `still_broken`; if the read itself fails the outcome is `unverified` and the row returns to `pending` rather than closing. Off ⇒ no re-checks. |
| `MEMORY_SECURITY_HARDENING` | `false` | **Memory V5 (experimental, ADR-018).** Security-hardened write path against **MINJA query-only memory injection**: user-derived writes pass a write-admission guard of diverse, non-LLM validators — provenance/`trust` scoring, a persistent-instruction injection-signature check, a per-requester rate limiter, and a contradiction check vs high-confidence sensor facts; poisoned/low-trust writes are quarantined, and a `[0,1]` `trust` is stamped on each episode. Sensor-derived writes skip the guard; the guard fails *open*. Right-to-be-forgotten (`forget_subject`) is always available; RLS tenancy is scaffolded in `schema.sql` (enable with the `SET LOCAL ki.cluster_id` discipline). Off ⇒ all writes admitted. |
| `MEMORY_WRITE_RATE_PER_MIN` | `30` | Max user-derived memory writes per requester per minute when `MEMORY_SECURITY_HARDENING` is on. |
| `MEMORY_TRUST_FLOOR` | `0.35` | User-derived writes whose provenance trust is below this are quarantined (not persisted as trusted memory). |
| `MEMORY_CHAIN_VERIFY_INTERVAL_S` | `900` | Seconds between re-verifications of the memory audit hash chain when `MEMORY_SECURITY_HARDENING` is on. The verdict is recorded and reported under `memory.chain` on `GET /healthz` (`state`: `off` / `never-checked` / `unverified` / `intact` / `TAMPERED`); only `TAMPERED` makes `memory.healthy` false. `0` keeps the startup verification and drops the schedule; a negative value disables both. Verifying reads every audit row for the cluster, so this is deliberately not done on the health-probe path. |
| `MEMORY_SUMMARY_TREE` | `false` | **Memory V5 (experimental, spec R7).** RAPTOR/GraphRAG-style theme summaries: the consolidation worker builds one deterministic summary per `(cluster, playbook\|namespace)` signature into `memory_summaries`, so theme-level questions are answered without scanning every episode. Regeneration is tied to **KG change-rate** (rebuilt only when new episodes arrived or the cluster's KG edge count moved), never a fixed clock. Off ⇒ no summary tree. |
| `MEMORY_SUMMARY_MIN_CLUSTER` | `3` | Minimum episodes in a theme before it gets a summary (when `MEMORY_SUMMARY_TREE` is on). |
| `MEMORY_RETENTION_DAYS` | `0` | **Data retention / lifecycle.** Age out the telemetry and completed-work tables (`request_log`, `session_notes`, `fleet_signals`, terminal `prospective_memory` rows, `promotion_outcomes`) so a long-lived install stays bounded. `0` = keep everything, the default — a data-deleting default would silently discard history on upgrade. Bounded: at most 5 000 rows per table per consolidation pass. **The hash-chained ledgers `decision_log` and `memory_audit` (and their head anchors) are never pruned by this setting** — deleting their newest rows breaks no hash link, so it is invisible to chain verification while contradicting the head anchor; truncating an audit ledger needs a signed export, not a clock. `episodes` are excluded too (that is what the agent recalls; deliberate deletion goes through RTBF), and so is the ADR-008 `effect_log` (pruning it would let an irreversible call or a used approval run again). `promotion_outcomes` has a hard floor at the ADR-102 90-day window, so a shorter setting cannot delete the samples the A3 statistical brake demotes on. |
| `WEB_CONSOLE_ENABLED` | `false` | Serve the read-only [web console](web-console.md) under `/ui/`. Off: nothing is mounted. On: the pages are served without a key and without rate limiting; the data behind them still needs one. |
| `RATE_LIMIT_ENABLED` | `true` | **API rate limiting.** Per-caller token bucket on every route, keyed by a SHA-256 of the bearer token (the key itself is never stored or logged); the caller's **address** is used whenever a request carries no bearer token — a property of the request, not of the auth configuration. On by default — a limiter that ships off is not a limiter. |
| `RATE_LIMIT_PER_MIN` | `120` | Sustained requests per minute per caller. Far above any interactive `kq` use; lower it for a shared or public deployment. |
| `RATE_LIMIT_BURST` | `30` | Bucket capacity — how much idle allowance a caller may accrue and spend at once. |
| `RATE_LIMIT_DASHBOARD_PER_MIN` | `600` | Sustained requests per minute for a [dashboard key](security.md#dashboard-keys). Everyone viewing a dashboard shares its key, and one load is one request per panel. |
| `RATE_LIMIT_DASHBOARD_BURST` | `120` | Bucket capacity for a dashboard key. |
| `RATE_LIMIT_MAX_TRACKED` | `10000` | Cap on tracked callers. The limiter runs before route authentication, so arbitrary bearer tokens can create buckets; least-recently-seen is evicted. |
| `RATE_LIMIT_TRUSTED_PROXY_HOPS` | `0` | How many proxies sit in front of the server. `0` ignores `X-Forwarded-For` entirely. **Set this to `1` if you run the bundled Ingress and any caller reaches you without a bearer token** — see the note below. |

> ⚠️ **An address-keyed caller behind a proxy needs `RATE_LIMIT_TRUSTED_PROXY_HOPS`.** A request
> with no bearer token is keyed by address, and behind an Ingress every such request arrives from
> the ingress pod — so with the default `0`, all anonymous callers share **one** bucket and any
> one of them can answer 429 to the rest (measured 2026-08-28 against the bundled chart, which
> ships an Ingress at `/`). Setting it to the number of trusted hops reads the client address that
> many entries from the **right** of `X-Forwarded-For`, the end proxies append to. It defaults to
> `0` because the header is written by the client: honouring it unconditionally would let one
> caller mint a fresh bucket per request and fill the bucket table doing it. A header with fewer
> entries than the declared depth is ignored rather than half-believed. Callers that present a
> bearer token are unaffected — they are keyed by token identity either way.
>
> ```bash
> helm upgrade ... --set-string config.extraEnv.RATE_LIMIT_TRUSTED_PROXY_HOPS=1
> ```

> **Two limits of the built-in limiter, stated rather than tuned away.** The counters are **per replica**: N replicas behind one Service admit up to N × `RATE_LIMIT_PER_MIN` per caller, so this is a fair-use bound, not a fleet-wide quota (that needs shared state). And it is fair use, **not DDoS defence** — volumetric abuse belongs at the ingress, which can drop traffic before it reaches Python. `/healthz`, `/readyz`, `/v1/healthz`, `/v1/readyz` and `/metrics` are never limited: a 429 to the kubelet's probe would restart the pod under exactly the load the limiter exists to survive, and a throttled scrape target silently becomes an unmonitored one.
| `PREFERENCE_MEMORY_ENABLED` | `true` | Learned operator-preference layer: explicit (`kq preference set`, confidence 1.0) + behaviour-**inferred** preferences (e.g. `default_namespace` from RCA history), injected into the prompt. `/v1/preferences` API. Fail-open. |
| `PREFERENCE_DECAY_DAYS` | `60` | Inferred preferences not re-seen within this window decay and are purged by the consolidation worker (`preference_purge()`). |
| `PREFERENCE_MIN_CONFIDENCE` | `0.3` | Inferred preferences below this confidence are not injected. |
| `PREFERENCE_INFER_MIN_OCCURRENCE` | `3` | How many times a behaviour must recur before it's inferred as a preference. |
| `CORTEX_V4_ENABLED` | `false` | Enables the Cortex reasoning graph (triage → gather loop → synthesize → remember; with `SELF_GOVERN_ENABLED`, synthesize → ground_check → remember). When `false`, the default ReAct graph (the V2 graph in code and logs) is used. |
| `CORTEX_MAX_GATHER_ROUNDS` | `8` | Bound on gather-loop LLM↔tool iterations per turn. |
| `KI_POST_CHANGE_SETTLE_SECONDS` | `30` | After an approved change the Cortex graph waits this long, reads the pods of the changed namespaces again and gives them to the model writing the answer. `0` turns the wait off. |

### Predictive detection (ADR-010)

| Variable | Default | Description |
|---|---|---|
| `PREDICTIVE_DETECTION_ENABLED` | `false` | Anticipatory detection: trend predicates project a range-PromQL metric toward its threshold (least-squares slope, zero tokens) and fire a `predicted` finding *before* the failure manifests. Predicted findings are capped at autonomy `A1` (never auto-fix). Shadow detectors (NL-authored candidates) are projected in the same sweep, but their predictions go to the shadow buffer only and never reach the watchtower; with this flag off, neither active nor shadow trend predicates are evaluated, and `GET /v1/detectors/{name}/shadow-findings` says so (`watching: false`). Fail-open — but **not silently**: if Prometheus cannot be queried, `GET /v1/findings` reports `predictive: blind` with the reason and `kq findings` withholds its all-clear line. |
| `PREDICTIVE_TREND_INTERVAL_SECONDS` | `60` | How often the trend-projection loop runs (range queries are expensive — separate from the 1s reactive tick). |

### PromQL detection (#20)

| Variable | Default | Description |
|---|---|---|
| `PROMQL_DETECTION_ENABLED` | `false` | Evaluate the instant `promql:` queries in `detect:` blocks (playbooks and stored detectors, active and shadow). Every series in a query's result vector is a match for the object its labels name, debounced and deduplicated like a watch predicate; zero tokens. Needs `PROMETHEUS_URL`. Off by default because the shipped playbooks carry queries that never ran before, so enabling it changes what fires. Fail-loud: a query that cannot run fires nothing, clears nothing, and `GET /v1/findings` reports `promql: blind` with the reason. While off, the NL-authoring gate refuses any `promql` entry with this reason. See [Agent Behaviors](agent-behaviors.md). |
| `PROMQL_DETECTION_INTERVAL_SECONDS` | `30` | How often every PromQL query is run (floored at 5s). A `debounce_seconds` is effectively rounded up to this interval. |

### Incident postmortems (ADR-011)

| Variable | Default | Description |
|---|---|---|
| `POSTMORTEM_ENABLED` | `true` | Read-only grounded postmortem view over the flight recorder (`GET /v1/episodes/{id}/postmortem`, `kq postmortem`). The deterministic seq-cited timeline is always available. |
| `POSTMORTEM_LLM_NARRATIVE` | `false` | Add an LLM narrative (the only token-spending part) constrained to the recorded events; falls back to the deterministic timeline on any failure. Every narrative passes the claim-level grounding gate below. |
| `POSTMORTEM_MIN_GROUNDING` | `0.9` | Minimum share of narrative claims (0.0–1.0) that must be supported by the recorded events. Each sentence of the narrative is checked deterministically (no second LLM call); unsupported claims are always removed, and below this floor the whole narrative is withheld and the deterministic postmortem is returned with the reason in `narrative_withheld`. The measured rate is reported per postmortem as `grounding_rate`, `claims_total`, `claims_ungrounded`. |

**Narrative grounding gate.** A claim is *unsupported* — and never shown — when it cites a
`[#seq]` that is not in the timeline; when a resource name, backticked span, number or clock
time in it does not appear in the evidence the model was given (the deterministic postmortem
itself); when it asserts a cause (*because*, *caused*, *led to*, *root cause*, …) that the
recorded conclusion or the events it cites do not carry; or when it has nothing checkable at
all (no citation and no named anchor). A field campaign measured the ungated narrative at a
grounding rate of 0.70 and 0.61, which is why the default floor is 0.9.

### Natural-language detector authoring (ADR-012)

| Variable | Default | Description |
|---|---|---|
| `NL_DETECTOR_AUTHORING_ENABLED` | `false` | Compile a plain-English failure into a detect block and stage it as a **shadow** detector (observes only, never reaches the watchtower) until a human promotes it. `POST /v1/detectors`, `kq detector`. Compiles at temperature 0 regardless of `LLM_TEMPERATURE`, stores the compilation, and reuses it for identical prose; a compiled detector that cannot fire is refused (`422`) — see [API reference](api-reference.md#authoring-outcomes). |
| `DB_DETECTOR_REFRESH_SECONDS` | `120` | How often the engine reloads promoted (active) + shadow detectors from the database so promotions take effect without a restart. A refresh whose query fails keeps the detectors already loaded rather than reloading an empty set. |

### Watchtower & autonomy ladder

| Variable | Default | Description |
|---|---|---|
| `WATCHTOWER_ENABLED` | `true` | Autonomous follow-up on detector findings, bounded by the autonomy ladder below. |
| `WATCHTOWER_ROLE` | `operator` | Role the watchtower acts with (same role model as [API keys](#authentication-rbac)): exactly `superadmin`, `admin`, `operator` or `readonly`. The server refuses to start on any other value. |
| `AUTONOMY_LEVEL` | `A1` | Default autonomy level: `A0` observe, `A1` investigate + report, `A2` propose, `A3` auto-fix (allowlist only). |
| `AUTONOMY_NAMESPACE_LEVELS` | `""` | Per-namespace overrides, e.g. `prod=A0,dev=A2`. **Exact match, no globs** — unlike the row below; an unmatchable entry is reported, not silently ignored. Protected namespaces are always pinned to `A0` for autonomous action. |
| `SELF_GOVERN_ENABLED` | `false` | Self-governance master switch (ADR-007/008/009). On: **(1) exactly-once irreversible calls** (ADR-008) — every `kubectl` call in the IRREVERSIBLE rollback class is checked against the `effect_log` ledger before it runs: an equivalent retry in the same turn returns the recorded result instead of executing, a retry that drifted onto a different target is blocked until a human approves an explicit fork, and approvals become **single-use tokens** consumed server-side. Needs the flight recorder on Postgres (`db-init` for the `effect_log` table); without it every irreversible call falls back to a fresh human approval, even on auto-approve. See [security](security.md#exactly-once-irreversible-calls-and-single-use-approvals-adr-008). **(2) grounding check** (ADR-009, Cortex graph only) — a `ground_check` node between `synthesize` and `remember` labels each claim of the answer `supported` / `partial` / `none` against the evidence already gathered (one cheap-tier call; skipped when the answer makes no actionable claim). Unsupported claims are hedged and withdrawn, and demote the turn to advisory (A1); partly supported claims cap it at propose (A2). An A3 fix runs only after a diagnosis in which every claim is supported. A checker error never raises autonomy. See [Autonomy](autonomy.md#grounded-auto-fix-adr-009). Off: behaviour, graph and watchtower are exactly as before. |
| `AUTO_APPROVE_ENABLED` | `false` | **Demonstration and evaluation mode.** Off: no request flag (`kq --auto-approve`), no "approve all" message and no watchtower turn skips the approval gate, and A3 behaves like A2 (proposes the fix). On: auto-approve works as before; an autonomous investigation's bypass still applies only inside its own namespace. The evaluation harness needs it on. |
| `AUTO_APPROVE_MAX_WRITES` | `10` | At most this many writes (accepted or rejected) per auto-approved session run without a human; each further write goes to the approval prompt, so an unattended session stops there. An identical write that already failed permanently in the session is refused regardless. See [security](security.md#unattended-session-bounds). |
| `AUTOFIX_VERIFY_TIMEOUT_SECONDS` | `120` | After an autonomous fix turn, how long the watchtower polls the finding's own workload (pinned by uid before the turn) for `fixed` / `not_fixed` / `unknown`. `not_fixed` covers still unhealthy, deleted, or replaced by a same-named object. `0` = do not verify (outcome `unknown`, never reported as fixed). |
| `AUTOFIX_BREAKER_SECONDS` | `86400` | After an autonomous investigation ends `not_fixed`, `stuck` or `budget_exhausted`, its (namespace, playbook) is demoted from A3 to A2 for this long (a restart also resets it). `0` = no breaker. |
| `SESSION_IDENTITY_ENABLED` | `false` (chart: `true`) | A namespace-bound investigation runs kubectl as a short-lived token for `SESSION_IDENTITY_SERVICE_ACCOUNT` in its namespace, bound there to `SESSION_IDENTITY_CLUSTER_ROLE`, so RBAC holds the namespace and Secret bounds. Fails closed: no identity, no kubectl. The ClusterRole must exist (Helm `sessionIdentity.enabled`). See [security](security.md#session-identity). |
| `SESSION_IDENTITY_SERVICE_ACCOUNT` | `kubeintellect-session` | The per-namespace ServiceAccount a bound investigation acts as. |
| `SESSION_IDENTITY_CLUSTER_ROLE` | `kubeintellect-session` | The ClusterRole it is bound to, by a RoleBinding in that namespace. |
| `SESSION_IDENTITY_PROVISION` | `true` | Create the ServiceAccount + RoleBinding in a namespace on its first investigation. `false`: they must already exist (the server then needs only `serviceaccounts/token` on that name). |
| `SESSION_IDENTITY_TOKEN_SECONDS` | `900` | TokenRequest lifetime, 600–86400 (the API server's minimum is 600); re-minted when under 120 s remain. Also used for the read-only identity. |
| `READONLY_IDENTITY_ENABLED` | `false` (chart: `true`) | The `readonly` role runs kubectl and helm as `READONLY_IDENTITY_SERVICE_ACCOUNT`, bound cluster-wide to the chart's read-only role, so the API server refuses its writes and Secret reads. Fails closed. Never provisioned by the server. |
| `READONLY_IDENTITY_SERVICE_ACCOUNT` | `kubeintellect-readonly` | The read-only ServiceAccount. |
| `READONLY_IDENTITY_NAMESPACE` | `""` | Where it lives; empty = the server pod's own namespace (the chart sets it). |
| `AUTONOMY_A3_ALLOWLIST` | `""` | Patterns eligible for `A3` auto-fix, as `<playbook>/<namespace-glob>` entries, e.g. `CrashLoopBackOff/dev-*`. |

### Anthropic provider

Optional model provider for the Cortex reasoning graph (`LLM_PROVIDER=anthropic`).
Requires `CORTEX_V4_ENABLED=true` and the `anthropic` extra (`pip install "kubeintellect[anthropic]"`; the
container image includes it). On the
default ReAct graph the server refuses to start (see [LLM provider](#llm-provider)).

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Anthropic API key |
| `ANTHROPIC_LARGE_MODEL` | `claude-sonnet-4-6` | Model for the synthesis (final answer) tier |
| `ANTHROPIC_SMALL_MODEL` | `claude-haiku-4-5-20251001` | Model for the triage and gather-loop tiers |
