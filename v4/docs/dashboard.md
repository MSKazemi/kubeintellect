# Dashboard (Grafana)

The Helm chart ships two Grafana dashboards for KubeIntellect:

| Dashboard | Shows |
|---|---|
| **KubeIntellect overview** | what detection cannot see right now, cluster errors, recent detections, the last 24 hours, safety settings |
| **KubeIntellect agent metrics** | the server process, tool calls and approvals, model use |

Grafana draws these dashboards (the server's own
[web console](web-console.md) is a separate, optional page),
and [Headlamp](https://headlamp.dev/) can sit beside it for browsing objects.
Everything here only reads. Approving or running a change stays in
[`kq`](cli-reference.md).

!!! note "Chart version"
    The `grafanaDashboard` values arrive with chart 2.9.0. Earlier charts do not
    have them.

Tested together on a Kind cluster: kube-prometheus-stack 94.4.1 (Grafana
13.3.2), the Infinity datasource plugin 4.1.8 and Headlamp 0.46.0.

## Who can see what

- Anyone who can view these dashboards in Grafana sees what KubeIntellect
  reports, for **every namespace the server watches**.
- A Grafana viewer can also send requests of their own through a datasource.
  That is why the datasource takes a [dashboard key](security.md#dashboard-keys):
  it can `GET` four read endpoints and nothing else. The chart refuses any other
  key.
- The key is stored in a Secret in Grafana's namespace. Anyone who can read
  Secrets there can read it.

## 1. Grafana with the Infinity plugin

The overview reads the KubeIntellect API through the
[Infinity datasource](https://grafana.com/grafana/plugins/yesoreyeram-infinity-datasource/).
Add the plugin to your kube-prometheus-stack values:

```yaml
grafana:
  plugins:
    - yesoreyeram-infinity-datasource@4.1.8
```

For a new installation:

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --version 94.4.1 --namespace monitoring --create-namespace \
  -f monitoring-values.yaml
```

Grafana downloads the plugin when it starts, so it needs to reach the plugin
catalogue or a mirror of it. The repository's `make monitoring-install` already
includes the plugin.

## 2. KubeIntellect

Make a key for the dashboard:

```bash
openssl rand -hex 32
```

Put it in `dashboard-values.yaml`, in both places:

```yaml
secrets:
  dashboardApiKeys: ""    # paste the key here
grafanaDashboard:
  enabled: true
  headlampUrl: "https://headlamp.example.com"   # optional, for the links on detections
  datasource:
    enabled: true
    key: ""               # and the same key here
    # namespace: monitoring                     # Grafana's namespace
serviceMonitor:
  enabled: true
  additionalLabels:
    release: kube-prometheus-stack              # your Prometheus release's name
```

Then add `-f dashboard-values.yaml` to your `helm upgrade --install` command,
together with the values you already use. The file holds a credential; keep it
out of version control.

The datasource is created in `networkPolicy.monitoringNamespace` (`monitoring`),
so the account running Helm must be allowed to create Secrets there.

The datasource needs `replicaCount: 1`, and the chart refuses it otherwise.
Findings are held by the one replica that watches the cluster, standby replicas
report none, and each panel is a separate request through the Service. A
datasource added by hand in front of several replicas shows panels that disagree,
including an empty detection list from a standby.

Everyone viewing the dashboard shares its key, and one load of the overview is
about sixteen requests. The key's rate limit (600 a minute, 120 at once) fits
about six people loading at the same moment. For a larger audience raise
`RATE_LIMIT_DASHBOARD_PER_MIN` and `RATE_LIMIT_DASHBOARD_BURST` through
`config.extraEnv`.

## 3. Headlamp (optional)

```bash
helm repo add headlamp https://kubernetes-sigs.github.io/headlamp/
helm upgrade --install headlamp headlamp/headlamp --version 0.46.0 \
  --namespace headlamp --create-namespace
```

Headlamp has its own sign-in and uses your Kubernetes permissions; follow its
[documentation](https://headlamp.dev/docs/latest/) to give people access. Set
`grafanaDashboard.headlampUrl` to the address your browser uses to reach it.

The links assume Headlamp installed in the cluster, where the cluster is named
`main`, and they open the detected object **as a pod**. A detection about a node
or a deployment leads to a "not found" page.

## 4. Open it

In Grafana, open **KubeIntellect overview**. Check the top row first:

- **Known gaps in detection** says `No known gaps`. If it shows a number, the
  table beside it says why detections may be missing.
- **Pods reported** shows a number. If it does not, Prometheus has no
  kube-state-metrics data and the cluster panels beside it mean nothing.
- On the agent dashboard, **Metrics scrape** says `Up`.

## What the panels can and cannot tell you

| Panels | Source | Read them like this |
|---|---|---|
| Coverage | `/v1/findings` | Lists the gaps the server knows about. `No known gaps` is not proof that nothing is wrong. |
| Cluster errors now | Prometheus (kube-state-metrics) | Works without KubeIntellect. "Containers waiting" includes containers that are only starting. |
| Recent detections | `/v1/findings` | The latest 500 since the server started, not a list of open problems. Recovered conditions stay listed, one object can appear more than once, and a restart empties it. |
| Activity | `/v1/digest` | The last 24 hours as the server recorded them, with its own list of reasons the digest may be incomplete. |
| Safety | `/v1/v5/status` | What the server reports about its brakes and memory. Nothing here changes them. |
| Server | `/metrics` | The server process and its HTTP traffic. |
| Tools and approvals | `/metrics` | `ok` means a tool returned, not that its command succeeded. Servers up to 2.8.0 record these only on the Cortex graph: on the default ReAct graph the panels stay empty, which does not mean no tool ran or no approval was asked. |
| Model use | `/metrics` | Chat requests only. Automatic investigations are not counted. |

A new crash loop does not appear in **Recent detections** at once. A check fires
only after its condition has held (60 seconds for a crash loop), and early
restarts interrupt it. In the Kind test (Kubernetes 1.37) it took about five
minutes. **Cluster errors now** reads Prometheus and can show it sooner.

## Importing by hand

Without the chart values, import
`v4/deploy/helm/kubeintellect/dashboards/*.json` in Grafana. Add an Infinity
datasource first: base URL of the KubeIntellect API, bearer token set to a
dashboard key, and that URL as the only allowed host. Then pick it in the
**KubeIntellect** variable at the top of the overview.

## When something is empty

| You see | Check |
|---|---|
| `Unknown: no answer from the server` or error icons on the server panels | the datasource URL and key, and that a NetworkPolicy allows Grafana to reach port 8000 |
| `Disabled` under Sensorium | the table beside it, which names the cause: switched off, no detectors loaded, a **failed start** (an outage), a standby replica, or shutting down |
| `Nothing returned` on a panel with an error mark | the request failed, so the answer is unknown; hover the mark for the reason |
| `No data` on the cluster panels | the Prometheus variable, and that kube-state-metrics is scraped |
| `Not scraped` on the agent dashboard | `serviceMonitor.enabled` and the label your Prometheus selects |
| no KubeIntellect datasource in Grafana | the Secret is in Grafana's namespace and the datasource sidecar is enabled |
