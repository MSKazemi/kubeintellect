---
description: >-
  How to move between KubeIntellect generations and safely enable the default-off
  V4 platform layers and V5 experimental flags — one flag at a time, with rollback.
---

# Upgrade & Feature-Flag Guide

KubeIntellect grows by **flags, not forks**. The current implementation is V4: the
proven ReAct reasoning graph (carried forward from V2) plus feature-gated V4 platform layers, with a set of
additive V5 experimental slices layered on top. Everything risky ships
**default-off**, and you turn it on one flag at a time — with a clear way to roll
back. This page is the runbook for doing that safely.

---

## The generation model (v1 → v5)

KubeIntellect is described in five generations, but they are not five codebases:

- **V1** — the original single-agent tool (legacy; lives on the `v1-legacy` branch).
- **V2** — the LangGraph coordinator + parallel subagents + playbooks + reflexion. This is the **default reasoning engine** that answers every query today, called the **ReAct graph** in these docs.
- **V4** — the current branch: **V2 plus** the feature-flagged platform layers (sensorium + detectors, memory hierarchy, flight recorder, autonomy ladder + watchtower, and the opt-in **Cortex graph**).
- **V5** — additive, default-off experimental slices layered on the V4 server (not a fork). With every `KI_V5_*` flag unset and `CORTEX_V5_ENABLED=false`, the server is byte-identical to V4.

There is no `v3` in the feature story (`exp/v3` was an abandoned spike). For the
reasoning-engine differences between the ReAct graph and the Cortex graph, see
[ReAct vs Cortex graphs](v2-vs-v4-models.md).

---

## The safe-enablement philosophy

Three rules govern every flag on this page:

1. **Risky ships off.** Anything that could change cluster state on its own, spend
   unexpected tokens, or alter behavior in a hard-to-reason-about way defaults to
   off. The default configuration is safe to run in production.
2. **One flag at a time.** Enable a single flag, restart, verify it does what you
   expect, then move to the next. This keeps cause and effect legible.
3. **Failures degrade, never break.** Memory, flight-recorder, and sensorium write
   paths are fire-and-forget — a failure there is logged as a warning and **never
   breaks a user response**. Protected namespaces are always pinned to autonomy
   `A0`, and detector candidates always require human review before they can act.

---

## V4 platform layers you might toggle

These are the layers that make up the V4 surface. Most are **on by default**; the
opt-in ones are called out. Defaults below are verified against
`app/core/config.py`.

| Flag | Default | Unlocks | Prerequisites | Risk |
|---|---|---|---|---|
| `FLIGHT_RECORDER_ENABLED` | `true` | Hash-chained, append-only decision log; `kq replay`, `kq postmortem`, rollback points. | **PostgreSQL** | Low — audit only; an outage degrades auditability, never availability. |
| `SENSORIUM_ENABLED` | `true` | Always-on `kubectl --watch` perception feeding the zero-token detector engine (`kq findings`). | kubectl + RBAC (degrades gracefully) | Low — read-only observation. |
| `MEMORY_HIERARCHY_ENABLED` | `true` | L1 episodes + L2 temporal knowledge graph + consolidation worker. | **PostgreSQL** | Low — recall only; fail-open writes. |
| `PREFERENCE_MEMORY_ENABLED` | `true` | Learned operator preferences (explicit + inferred), `kq preference`. | **PostgreSQL** | Low — fail-open. |
| `POSTMORTEM_ENABLED` | `true` | Read-only grounded postmortem view; `kq postmortem`. | Flight recorder (PostgreSQL) | Low — read-only. |
| `WATCHTOWER_ENABLED` | `true` | Autonomous follow-up on detector findings, bounded by the autonomy ladder. | Sensorium | Medium — governed entirely by `AUTONOMY_LEVEL`. |
| `AUTONOMY_LEVEL` | `A1` | Ladder: `A0` observe · `A1` investigate+report · `A2` propose · `A3` auto-fix. | Watchtower | `A1`/`A2` read-only; **`A3` mutates** — allowlist-gated only. |
| `CORTEX_V4_ENABLED` | `false` | The Cortex graph: explicit-node reasoning (triage→gather→synthesize→remember) with tiered models. | — | Medium — swaps the reasoning engine; opt-in preview (flips when `cluster_resolved` reaches parity with the ReAct graph). |
| `PREDICTIVE_DETECTION_ENABLED` | `false` | Anticipatory (trend) detection that warns before a slow-burn failure; still zero-token, capped at `A1`. | `PROMETHEUS_URL` | Low–Medium — never auto-fixes; fail-open. |
| `NL_DETECTOR_AUTHORING_ENABLED` | `false` | Compile a plain-English failure into a **shadow** detector; `kq detector`. | Sensorium | Low — shadow detectors never reach the watchtower until a human promotes them. |
| `POSTMORTEM_LLM_NARRATIVE` | `false` | Adds an LLM narrative on top of the deterministic postmortem timeline. | `POSTMORTEM_ENABLED` | Low — the only token-spending part; falls back to the deterministic timeline on failure, and says in the document that it did. Unsupported claims are removed and, below `POSTMORTEM_MIN_GROUNDING` (`0.9`), the narrative is withheld. |

> **Anthropic note.** `LLM_PROVIDER=anthropic` is only wired through the Cortex graph —
> it has no effect unless `CORTEX_V4_ENABLED=true`.

### The Memory V5 slices (experimental, all default-off)

Additive, flag-gated upgrades to the memory hierarchy. **All default to `false`**;
each falls back to the V4 baseline on any error, and each is PostgreSQL-native. Turn
on at most one at a time. Full detail in [Configuration → V4](configuration.md#v4)
and [Memory](memory.md).

| Flag | Unlocks |
|---|---|
| `MEMORY_HYBRID_RETRIEVAL` | Reciprocal-Rank-Fusion recall (trigram + full-text), index-accelerated. |
| `MEMORY_BITEMPORAL_ENABLED` | Transaction-time axis on the KG: `as_of()` point-in-time queries, retract-not-delete. |
| `MEMORY_KG_PPR` | Multi-hop blast-radius via a bounded subgraph + in-process Personalized PageRank. |
| `MEMORY_WRITE_RECONCILE` | Mem0-style ADD/UPDATE/RETRACT/NOOP reconciliation behind a salience gate. |
| `MEMORY_PROMOTION` | The learning loop: verified episodes → `semantic_rules` → human-reviewed detector candidates. |
| `MEMORY_IMPORTANCE` | Importance/surprise-weighted recall ranking (never affects retention). |
| `MEMORY_PROSPECTIVE` | Post-fix "did the fix hold?" re-checks scheduled and fired through the autonomy ladder. |
| `MEMORY_SECURITY_HARDENING` | MINJA write-admission guard (trust + injection-signature + rate-limit + contradiction); RTBF; RLS scaffolding. |
| `MEMORY_SUMMARY_TREE` | RAPTOR/GraphRAG theme summaries, regenerated by KG change-rate. |

### The v5 trust-plane slices (experimental, all default-off)

A separate family of ~60 `KI_V5_*` / `CORTEX_V5_ENABLED` flags — ACI read verbs,
OTel spans, harness fan-out, the verification ladder, change-first RCA, and the
fail-closed write brakes (kill switch, change freeze, spend cap). `CORTEX_V5_ENABLED`
is the master switch; most slices need it **and** their own flag. Inspect the live
state with `kq v5-status`. These are documented in full in
[v5 experimental flags](v5-experimental-flags.md).

---

## Prerequisites: PostgreSQL vs SQLite

The cognitive layers are **PostgreSQL-native**. On SQLite all diagnostics still
work, but these are disabled:

| Needs PostgreSQL | Works on SQLite |
|---|---|
| Flight recorder, replay, postmortem, rollback points | All `kubectl` / Helm / Prometheus / Loki diagnostics |
| Memory hierarchy (episodes + temporal KG), memory loader | HITL approval and every safety gate |
| Reflexion (cross-session learned fixes) | Playbooks, subagent RCA, snapshot sufficiency |
| Operator preferences, all Memory V5 slices | Zero-token detection *itself* (sensorium runs; but findings persist to the DB) |

To switch to PostgreSQL, set `DATABASE_URL` (or the `POSTGRES_*` vars) and run
`kubeintellect db-init`. See [Configuration → Database](configuration.md#database).

---

## Runbook: enable a flag safely

Do this once per flag — never batch-enable a handful and hope.

**1. Check prerequisites.** If the flag is PostgreSQL-native, confirm you are on
PostgreSQL first (`kubeintellect status` shows the database mode). If it needs
Prometheus, confirm `PROMETHEUS_URL` is set.

**2. Set the flag.**

```bash
# pip install — updates ~/.kubeintellect/.env (restarts the service if active)
kubeintellect set PREDICTIVE_DETECTION_ENABLED=true

# Helm — set the corresponding config value in values.yaml, then helm upgrade
```

**3. Restart / redeploy.** Flags are read at startup (the cortex flag, for
example, is read once at graph-build time). `kubeintellect set` restarts the
systemd service automatically; otherwise restart `kubeintellect serve` or run
`helm upgrade`.

**4. Verify it took effect.**

```bash
kubeintellect status         # component health + database mode
kq v5-status                 # active KI_V5_* flags + trust-plane brakes (v5)
kq findings                  # zero-token detector firings (sensorium/predictive)
kq digest --hours 1          # what the watchtower did (autonomy)
```

Also check the server logs — e.g. `sensorium: started`, or
`CORTEX_V4_ENABLED — building the V4 explicit-node graph` when you enable the Cortex graph.

**5. Roll back if needed.** Flip the flag back and restart — the layers are
additive, so disabling one returns to the prior behavior with no migration:

```bash
kubeintellect set PREDICTIVE_DETECTION_ENABLED=false
```

---

## Upgrading to 2.11.2 (from 2.11.1)

These changes are in `CHANGELOG.md` under **[2.11.2]**. There is no database migration and no change to
configuration files. `kube-q` stays at 1.9.1 and `ki-protocol` at 1.2.0.

- **If `$KUBECONFIG` is how you point KubeIntellect at a cluster,** set `KUBECONFIG_PATH`. The sensorium's
  watcher now reads the same cluster as the tools, which never read `$KUBECONFIG`.
- **OpenAI users:** `gpt-6.1-terra` and `gpt-6.2-sol` now work with tool calls. They have not been tested
  live with KubeIntellect.

---

## Upgrading to 2.11.1 (from 2.11.0)

These changes are in `CHANGELOG.md` under **[2.11.1]**. There is no database migration. `kube-q` moves to
1.9.1; `ki-protocol` stays at 1.2.0.

- The container image now runs `LLM_PROVIDER=anthropic` (with `CORTEX_V4_ENABLED=true`) and has `helm`. If you
  built your own image on top to add them, you can drop those layers.
- **OpenAI users:** the default model is now `gpt-6-luna`. `kubeintellect init` and the Helm chart wrote
  `gpt-4o` and `gpt-4o-mini` into your configuration, and those stay until you change them: edit
  `OPENAI_COORDINATOR_MODEL` and `OPENAI_SUBAGENT_MODEL` in `~/.kubeintellect/.env` (Helm:
  `secrets.openaiCoordinatorModel`, `secrets.openaiSubagentModel`) before 2027-01-14. To keep the old models
  until then, set them explicitly. `gpt-6-luna` has not been tested live with KubeIntellect.
- If you delete a user's rows from `rca_outcomes`, delete the matching rows from `failure_patterns` too. A
  pattern taken from a `readonly` turn's report is hidden only while that report exists.

---

## Upgrading to 2.11.0 (from 2.10.4)

These changes are in `CHANGELOG.md` under **[2.11.0]**. There is no database migration. `kube-q` moves to
1.9.0; `ki-protocol` stays at 1.2.0.

### Docker Compose publishes on `127.0.0.1` only

`v4/docker-compose.yaml` used to publish the API, Postgres, Prometheus, Loki, Grafana and Langfuse on
every network interface. They are now published on `127.0.0.1`. **If you reach the stack from another
machine, that connection is refused after you update the file.** Use an SSH tunnel, or set
`KI_BIND_ADDRESS`; see [Reaching the stack from another
machine](deploy/docker-compose.md#reaching-the-stack-from-another-machine). Run `docker compose up -d`
to apply it to a running stack (add the `--profile` flags you use).

### Helm: the upgrade restarts Postgres

The chart's database pod loses its API token, so `helm upgrade` recreates it. While it comes back the server
can fail its liveness probe and restart once or twice; it settles without help.

### Other changes you may notice

- `NodeNotReady` and Node conditions now produce findings. A server without permission to list Nodes logs
  one error and keeps watching pods and events.
- On a Helm install, the automatic investigation of a Node finding is refused node reads by RBAC. Its
  report says it could not be completed and gives only the detected status.
- With more than one replica, leader election needs a session-mode pooler or a direct database connection.
- Detector promote and demote answer `503` when the store cannot be reached (was `404`).
- The default OpenAI models shut down on 2027-01-14. The server now says so at startup; set
  `OPENAI_COORDINATOR_MODEL` and `OPENAI_SUBAGENT_MODEL` before then.

---

## Upgrading to 2.10.4 (from 2.10.3)

These changes are in `CHANGELOG.md` under **[2.10.4]**. There is no database migration.
**Upgrade if you hand out `readonly` keys, run the Helm chart, or serve the `kq` web terminal.**

### What changes for you

- Investigations run with a `readonly` key are no longer remembered. Rows that `readonly` turns saved
  before are kept and not read back. With `MEMORY_HIERARCHY_ENABLED=false` an old root-cause report from a
  multi-agent analysis has no record of who made it and is still read for the `user` name it was stored under.
- On chart installs, `helm list`, `status`, `get` and `history` now come back `Forbidden` for a `readonly`
  turn and for a namespace-bound investigation: Helm keeps releases in Secrets, which those identities may
  not read. A stock chart does not let the server's own account read Secrets either, and the published
  image has no `helm` binary, so `admin` and `operator` turns could not list releases there before and
  still cannot.
- `run_helm` and `run_kubectl` refuse some arguments they accepted before.
- The web terminal without `PTY_AUTH_TOKEN` accepts only pages it served. Behind a proxy that rewrites
  `Host`, pass the original host through or set `PTY_ALLOWED_ORIGINS`.
- An unknown `WATCHTOWER_ROLE` stops the server at startup.

The one-off Postgres container that `kubeintellect` starts, and the `docker run` commands it
suggests, now publish on `127.0.0.1` too. A container you already have keeps its old binding until
you recreate it.

---

## Upgrading to 2.10.3 (from 2.10.2)

These changes are in `CHANGELOG.md` under **[2.10.3]**. There is no database migration.
**Upgrade, then check your API keys.**

This release also replaces `orjson`, which has unpatched vulnerabilities, with the patched `meteorjson`;
`pip uninstall orjson` removes the old copy if nothing else in the environment needs it.

### Rotate API keys you copied from our files

Check your `.env` now (`~/.kubeintellect/.env` if you used `kubeintellect init`). Our own files
produced keys that anyone can read:

- `kubeintellect init` wrote `ki-admin-...`, `ki-op-...`, `ki-ro-...` and `ki-dash-...` as real
  keys for the roles you did not choose.
- The Docker Compose steps showed `KUBEINTELLECT_ADMIN_KEYS=ki-admin-$(openssl rand -hex 10)`.
  `.env` is not a shell script, so that text itself became your admin key.
- `.env.example` had lines such as `KUBEINTELLECT_ADMIN_KEYS=   # e.g. ki-admin-...`. Docker Compose
  reads the comment as the value, so every one of the admin, operator, read-only and dashboard
  lines you left unfilled is a valid, public key.
- Our pages showed example keys such as `ki-admin-abc123` and placeholders such as
  `<pick-a-strong-token>`. A copied one works as a key.

For each such line, run `openssl rand -hex 20` in a terminal and paste the output as the value, or
delete the line if you do not use that role (keep at least one key set). Then restart the server
(`docker compose up -d` for Compose) and update your clients. The server now logs `public_api_key:`
at startup for each affected setting. It still accepts the key, so nothing stops working before you
rotate it.

### A new `.env` needs a key to start

`.env.example` now sets `REQUIRE_AUTH=true`. A file you already have is not changed. A new copy with
no key stops the server at startup; set a key, or `REQUIRE_AUTH=false` for keyless development on your
own machine.

---

## Upgrading to 2.10.2 (from 2.10.1)

These changes are in `CHANGELOG.md` under **[2.10.2]**. There is no database migration. `kube-q`
stays at 1.8.0 and `ki-protocol` at 1.2.0. **Upgrade if you hand out `readonly` keys.**

### A read-only key can no longer write into an operator's session

`POST /v1/chat/completions` now answers a `readonly` key with `403` where it used to run a turn.
If something of yours relied on that, check it:

- A session that a `superadmin`, `admin` or `operator` key has written in is closed to `readonly`
  keys, as is every `auto-` session.
- **Conversations stored before the upgrade are closed to `readonly` keys**, including ones a
  `readonly` key started: nothing says who wrote in them. Start a new session.

Reading by session id is unchanged. See [who can write](security.md#who-can-write).

---

## Upgrading to 2.10.1 (from 2.10.0)

These changes are in `CHANGELOG.md` under **[2.10.1]**. There is no database migration. `kube-q`
stays at 1.8.0 and `ki-protocol` at 1.2.0. **Upgrade if you hand out `readonly` keys.**

### A read-only key can no longer cancel or read a waiting change

2.9.2 closed this only in part. If something of yours relied on a `readonly` key, check it:

- A `readonly` key's message into a session that is waiting for approval is no longer passed to
  the agent. It is told that something is waiting, and the change keeps waiting.
- On the postmortem route, and for rollback points and automatic outcomes on the replay routes, a
  `readonly` key now gets `Not shown to a read-only key.` Use an `operator` or `admin` key to read
  them.

In 2.10.1 a `readonly` key could still start a chat turn in a session that was not waiting; 2.10.2
closes that. See [who can answer](security.md#who-can-answer).

---

## Upgrading to 2.10.0 (from 2.9.2)

These changes are in `CHANGELOG.md` under **[2.10.0]**. There is no database migration. `kube-q`
stays at 1.8.0 and `ki-protocol` at 1.2.0.

### A read-only web console, off by default

Nothing changes until you switch it on. With `WEB_CONSOLE_ENABLED=true` (Helm:
`--set webConsole.enabled=true`) the server serves a read-only page at `/ui/`. It asks nothing of
the agent and approves nothing. How to switch it on, sign in and what it shows are in
[Web console](web-console.md).

The wheel and the container image now carry the built pages. If you run from a source checkout,
build them first (see the same page); without them `/ui/` answers 503 and the API still starts.

Three small API additions come with it, all read-only: `GET /v1/sessions/{session_id}/answer`,
a `session_id` on each automatic investigation in `GET /v1/digest`, and
`GET /v1/episodes/{id}/postmortem?narrative=false`.

---

## Upgrading to 2.9.2 (from 2.9.1)

These changes are in `CHANGELOG.md` under **[2.9.2]**. There is no database migration. `kube-q`
stays at 1.8.0 and `ki-protocol` at 1.2.0.

### Read-only keys no longer see the command of a waiting change

The two replay routes and `GET /v1/digest` now give a change's `command` and `stdin_yaml` only to
`superadmin`, `admin` and `operator` keys. A read-only key gets `Not shown to a read-only key.`
instead, and still sees that an approval was asked for and at what risk.

If you use `kq replay`, a dashboard or a script with a `readonly` key and it printed those
commands, it will now print the notice. Use an `operator` or `admin` key to read them. Nothing
else changes: who may run, approve or refuse a change is not touched.

---

## Upgrading to 2.9.1 (from 2.9.0)

These changes are in `CHANGELOG.md` under **[2.9.1]**. There is no database migration. `kube-q`
stays at 1.8.0 and `ki-protocol` at 1.2.0.

### Two changes requested at once

On the default graph, this left a session unable to continue: every reply failed with
`multiple pending interrupts`. Nothing ran. Now you approve the changes one at a time, and any
reply other than an approval refuses all of those still waiting.

A session already stuck this way continues on its next message: an approval applies to the command
that was shown.

### A Helm disruption budget of `0` now takes effect

Check your values if you set either of these and run more than one replica:

- `podDisruptionBudget.maxUnavailable: 0` used to render as `1`. Now no pod may be evicted, so
  node drains wait on these pods.
- `podDisruptionBudget.minAvailable: 0` used to be ignored, leaving the `maxUnavailable` budget.
  Now it replaces that budget, so every pod may be evicted at once.

---

## Upgrading to 2.9.0 (from 2.8.0)

These changes are in `CHANGELOG.md` under **[2.9.0]**. There is no database migration. `kube-q`
moves to 1.8.0; `ki-protocol` stays at 1.2.0.

### If you set `config.watchtowerEnabled=false`

Until this release the Helm chart ignored it and automatic investigations kept running. After
the upgrade the watchtower is off. Detections and the digest are unaffected. Check that off is
still what you want.

### A "no" at the approval gate is final for the turn

Further changes requested in the same turn are refused without a second prompt. Reading the
cluster still works. Send a new message to ask for a different change. A script that denies one
command and expects a second prompt in the same turn will not get one.

### The digest and `kq findings` report more

- Automatic investigations that recorded no conclusion are now listed, with outcome
  `no_conclusion`, so investigation counts can be higher than before.
- With only some watch streams connected, or a namespace scope, `kq findings` names the gap and
  no longer prints the green *No findings* line.

### Optional: Grafana dashboards

Set `grafanaDashboard.enabled=true`, or import the JSON by hand. The overview dashboard reads the
server with a dashboard key (`secrets.dashboardApiKeys`) through the Infinity datasource plugin,
and that datasource needs `replicaCount: 1`. Do not give Grafana a `readonly` key: anyone who can
view the dashboard could start a chat turn with it. See [Dashboard](dashboard.md).

### Cortex graph (`CORTEX_V4_ENABLED=true`)

- An approved change could run a second time when one model reply held several changes. Fixed.
- With `LLM_PROVIDER=anthropic` and the default models, investigations failed at the final
  answer. Fixed.

---

## Upgrading to 2.8.0 (from 2.7.2)

These changes are in `CHANGELOG.md` under **[2.8.0]**. There is no database migration. One
change can stop a Helm release from starting. `kube-q` stays at 1.7.0.

### The Helm chart requires authentication

`config.requireAuth` is now `true` by default. A release with no API keys exits at startup
with `REQUIRE_AUTH=true but no API keys are configured`. Add a key to the upgrade command:

```bash
--set-string secrets.adminApiKeys="ki-admin-$(openssl rand -hex 20)"
```

or set `config.requireAuth=false` if an open API is what you intend; every caller that
reaches it is then `admin`. A release upgraded with `--reuse-values` keeps its old setting,
so set it yourself. `kubeintellect serve` on your own machine still starts without keys.

### `gpt-6-sol` and `gpt-6-luna` can be set as server models

The default models are unchanged. OpenAI retires the dated `gpt-4o` and `gpt-4o-mini`
snapshots on 2027-01-14; see [Configuration](configuration.md) before choosing a
replacement. These two models have not been checked against the live service.

### Deployment scripts need your host name

`setup-nginx.sh` needs `DOMAIN`; `setup-tls.sh` needs `DOMAIN` and `CERT_EMAIL`.

### If you copied a version from an example

Until this release the AWS, GCP and production examples, the chart README, the Hetzner page
and the checked-in `Chart.yaml` named releases older than 2.7.0, which
[GHSA-m5p2-7hv8-hpvx](https://github.com/MSKazemi/kubeintellect/security/advisories/GHSA-m5p2-7hv8-hpvx)
covers. Check what you are running and move to 2.7.0 or later. Published image tags have no
`v`: the `v2.4.1` on the Hetzner page never existed.

---

## Upgrading to 2.7.2 (from 2.7.1)

These changes are in `CHANGELOG.md` under **[2.7.2]**. The server's behaviour, settings and
database are unchanged. `kubeintellect` 2.7.2 requires `kube-q` 1.7.0.

### `kq` defaults to your own server

`kq` and the `KubeQClient` SDK now default to `http://localhost:8000`. The previous
default, `https://api.kubeintellect.com`, was the project's hosted server and is retired.
If you already set `KUBE_Q_URL`, `url` or `--url`, there is nothing to do. Otherwise point
`kq` at your server:

```bash
kq config set url=http://HOST:8000
```

### Release archives contain `LICENSE`

Each `kq_<os>_<arch>.tar.gz` now holds `LICENSE` beside the `kq` binary. A script that unpacks an
archive straight into a `bin` directory should extract `kq` only: `tar -xzf kq_linux_amd64.tar.gz kq`.

---

## Upgrading to 2.7.1 (from 2.7.0)

These changes are in `CHANGELOG.md` under **[2.7.1]**. Upgrade: it closes ways around the approval
prompt that 2.7.0 has. There is no database migration and no new setting.

1. **An auto-approved, namespace-bound session now asks before an irreversible write.** Deleting a
   PersistentVolumeClaim or a StatefulSet, `delete -f`, a `create` of a workload, and a verb the
   write gate does not recognise stop at the approval prompt. An engaged kill switch or a declared
   change freeze refuses the write outright. A chat session where a human approves is unchanged.
   If you run automation that relied on those writes going through unattended, expect it to wait.
2. **`kubectl -v …` and `--vmodule …` no longer skip the always-confirm prompt.** A logging flag in
   front of `delete namespace`, `set image` or `drain` now prompts like the command without it.
3. **The server requires `langfuse>=5.2.0`** (also in the `tracing` extra). If something else in the
   same environment pins `langfuse<5`, install the server in its own environment. `LANGFUSE_HOST`
   is still the setting you configure. Traces were checked against Langfuse server 3.225.4; other
   server versions were not tested.
4. **`kubeintellect backup verify-restore` reports an unknown table or chain in a manifest** as a
   problem instead of querying it.

## Upgrading to 2.7.0 (from 2.5.x or 2.6.x)

These changes are in `CHANGELOG.md` under **[2.7.0]**. Items 1 and 2 below already apply from 2.6.0;
items 3 to 6 are new in 2.7.0. Read the breaking changes before you upgrade; everything new is
default-off.

### Breaking changes

1. **`LLM_PROVIDER=anthropic` on the default ReAct graph now refuses to start.** Before, the server
   logged a warning and sent cluster data to OpenAI/Azure instead. It now exits with code 1 before
   the port opens and says which vendor the data would have gone to. Fix: set
   `CORTEX_V4_ENABLED=true` (the Cortex graph supports Anthropic), or choose `openai`, `azure`,
   `qwen` or the new `local` provider. See [Configuration](configuration.md).
2. **NL detector authoring (`POST /v1/detectors`) no longer always answers 200.** It returns
   `422` (the compiled detector cannot fire), `409` (name or prose clash), `202` (stored but not
   loaded — `staged:false` with a reason), `502` (model unavailable) or `503` (store unavailable).
   `kq detector new` reports 422, 409 and 202 explicitly (it exits successfully only when the
   new rule is staged; 422 and 409 exit with code 3, and 202 with code 1) and treats 502 and 503
   as an ordinary failed request; any other client must handle all six. Authoring compiles at a
   temperature of zero, so a model that rejects that setting cannot author rules. See the
   [API reference](api-reference.md).
3. **Auto-approve is off unless `AUTO_APPROVE_ENABLED=true`.** The `auto_approve` request flag,
   `kq --auto-approve` and the "approve all" phrase are ignored, and A3 namespaces propose their
   fix instead of applying it. If you run the evaluation harness, a demo, or automation that relied
   on auto-approve, set `AUTO_APPROVE_ENABLED=true` on **that** server only. Even then, an
   autonomous investigation's bypass now applies only inside the namespace it was opened for
   ([details](security.md#namespace-bound-auto-approve)). A fix that touched a sibling namespace,
   used no `-n`, or piped a manifest without `metadata.namespace` now stops at the approval prompt.
   `kubectl delete <kind> --all` is now always-confirm.
4. **An auto-approved session is bounded and its outcome is judged by the system.** Each of these changes what an
   unattended (A3, or `auto_approve`) session may do; a chat session with a human approving is unchanged except for
   the first two items:
   * a manifest whose field has the wrong type or a misspelt name is refused before it is sent
     (`MANIFEST_LINT_ENABLED`, on; it fetches the cluster's OpenAPI schema with `kubectl get --raw`, so the
     deployment's identity needs `get` on `/openapi/v3/*`, which every authenticated user has by default);
   * kubectl errors end with `[permanent error: …]` or `[transient error: …]`;
   * a bound session's read that names no namespace runs in the bound namespace;
   * an identical write that already failed permanently is refused; at most `AUTO_APPROVE_MAX_WRITES` (10) writes run
     without a human; a session that repeats itself is stopped;
   * `run`, `create` of a workload, and a change to a container's `command`/`args` are always-confirm;
   * `JobBackoffLimitExceeded` is never auto-fixed (`auto_fixable: false`);
   * the watchtower polls the finding's own workload after a fix for up to `AUTOFIX_VERIFY_TIMEOUT_SECONDS` (120 s,
     holding that investigation's slot), records a typed outcome (`autonomy_outcome` in the flight recorder), and a
     `not_fixed`, `stuck` or `budget_exhausted` outcome demotes that (namespace, playbook) to A2 for
     `AUTOFIX_BREAKER_SECONDS` (24 h). Log lines to alert on: `watchtower_outcome … outcome=not_fixed|stuck|budget_exhausted`,
     `watchtower: A3 breaker open`.
   See [what else bounds an unattended session](security.md#unattended-session-bounds).
5. **Helm: investigations and the `readonly` role act as their own Kubernetes identities** (`sessionIdentity.enabled`,
   `readonlyIdentity.enabled`, both on). The chart adds the `kubeintellect-session`, `kubeintellect-session-issuer`
   ClusterRoles, the `kubeintellect-readonly` ServiceAccount and their bindings; on a namespace's first investigation
   the server creates a `kubeintellect-session` ServiceAccount and RoleBinding there. What changes:
   * a watchtower investigation can no longer read or write outside its namespace, read a Secret, read anything
     cluster-scoped (`get nodes` is now `Forbidden` inside an investigation), create or delete a workload, or exec —
     whatever the command; its writes are only those listed in [security](security.md#session-identity), and only if
     the server itself holds writes (`rbac.createClusterOps` or `rbac.clusterAdmin`);
   * a `readonly` API key can no longer write or read a Secret even where the server is cluster-admin;
   * if the identity cannot be issued, nothing runs (`[Session identity unavailable] …`; watchtower log
     `watchtower: not investigating … session identity unavailable`). Alert on it.
   * with `rbac.createClusterReadOnly=false` the chart renders no session ClusterRole (the server could not read
     another namespace either), so investigations fail closed naming it; the `readonly` identity then reads only the
     server's own namespace, through the server's namespaced read Role.
   To keep the previous behaviour: `--set sessionIdentity.enabled=false --set readonlyIdentity.enabled=false`.
6. **Every role: kubectl commands that act on the KubeIntellect server itself are refused, with or without approval.**
   `kubectl cp`, `proxy`, `kustomize`, `kuberc`, every `kubectl config` subcommand except `view`, `current-context`,
   `get-contexts`, `get-clusters` and `get-users`, and the flags that read or write a file on the server (`--from-file`,
   `--from-env-file`, `--patch-file`, `-o *-file` formats, `debug --custom`, `--profile`, `--profile-output`,
   `--cache-dir`, `--kuberc`, `--exec-*`, `--auth-provider*`), plus `--proxy-url`. `kubectl cp` used to reach the
   approval prompt for `admin`; it is now refused. Use the inline forms (`--from-literal`, `-p '<json>'`,
   `-o jsonpath=…`, `-f -` with stdin). [Why](security.md#session-identity).

### New default-off flags

| Flag | What it adds | Before you enable it |
|---|---|---|
| `KUBECTL_ALLOWED_CONTEXTS` (Helm `multiCluster.*`) | Lets a command select another listed cluster with `--context` | A kubeconfig holding those contexts (Helm: a Secret, `multiCluster.kubeconfigSecret`); least-privilege credentials per context; `kubeintellect-readonly` on each cluster if `readonly` keys should read there. [Multi-cluster](configuration.md#multi-cluster) |
| `LLM_PROVIDER=local` | Ollama / vLLM / LM Studio / llama.cpp as a first-class provider | [Local LLM guide](local-llm.md). Startup makes one real tool call per model; a cold CPU load can exceed a short liveness probe |
| `SELF_GOVERN_ENABLED` | Exactly-once irreversible calls with single-use approvals (ADR-008), and a grounding check on the Cortex graph (ADR-009) | Needs the flight recorder on Postgres and **`kubeintellect db-init`** (schema version 3 adds the `effect_log` table). Without the ledger every irreversible call falls back to a human approval |
| `PROMQL_DETECTION_ENABLED` | Evaluates the `promql:` queries in `detect:` blocks | Needs `PROMETHEUS_URL`. The 20 shipped queries have never run before, so expect new findings; an unreachable Prometheus shows as `promql: blind` on `GET /v1/findings`, never as "all clear" |
| `POSTMORTEM_MIN_GROUNDING` | Threshold for the claim-level grounding gate on postmortem narratives | Only matters with `POSTMORTEM_LLM_NARRATIVE=true` (still default-off). Below the threshold the narrative is withheld and the deterministic postmortem returned |

Enable them one at a time, as in [the runbook above](#runbook-enable-a-flag-safely).

### Database

Schema version goes from 2 to 3 (two additive tables, `effect_log` and its `effect_log_head`
anchor; append-only, never pruned by retention). `kubeintellect db-init` applies it; `/healthz` reports a mismatch between the applied
and expected version. Nothing in version 2 is altered.

---

## Turning on autonomy carefully

Autonomy is the one area where a flag can *change your cluster*. The safe path:

1. Leave `AUTONOMY_LEVEL=A1` (the default) — the watchtower investigates and
   reports but never mutates. Watch `kq findings` and `kq digest` for a while.
2. Raise specific namespaces to `A2` (propose) with
   `AUTONOMY_NAMESPACE_LEVELS=dev=A2` — still no execution.
3. Only then consider `A3` (auto-fix), which requires **both** a namespace at `A3`
   **and** a matching `AUTONOMY_A3_ALLOWLIST` entry (e.g. `CrashLoopBackOff/dev-*`).
   An empty allowlist makes `A3` behave like `A2`.

Protected namespaces (`KUBECTL_BLOCKED_NAMESPACES`) are pinned to `A0` for
autonomous action no matter what you configure. Full detail in
[Autonomous Operations](autonomy.md).

---

## Related

- [Configuration Reference](configuration.md) — every flag, default, and Helm value.
- [v5 experimental flags](v5-experimental-flags.md) — the full `KI_V5_*` catalog and `kq v5-status`.
- [Autonomous Operations](autonomy.md) — the autonomy ladder, allowlist, and watchtower guard rails.
- [Security](security.md) — HITL, RBAC roles, and the protection layers you keep when enabling features.
- [ReAct vs Cortex graphs](v2-vs-v4-models.md) — what changes when you enable the Cortex graph.
