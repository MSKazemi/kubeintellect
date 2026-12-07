# Web console

A read-only web page for the person on call: what was detected, what the agent looked at, and
what is not being watched. The KubeIntellect server serves it itself, so there is nothing else to
run. It is **off by default**.

Charts stay in [Grafana](dashboard.md). Questions to the agent and approvals of changes stay in
[`kq`](cli-reference.md).

## Switch it on

With pip or a container image, set one variable and restart the server:

```bash
WEB_CONSOLE_ENABLED=true
```

With Helm:

```bash
helm upgrade kubeintellect oci://ghcr.io/mskazemi/charts/kubeintellect \
  --namespace kubeintellect --reuse-values --set webConsole.enabled=true
kubectl -n kubeintellect port-forward svc/kubeintellect 8000:8000
```

Then open <http://localhost:8000/ui/>.

The released packages and images carry the built pages. From a source checkout, build them first:

```bash
cd v4/packages/kubeintellect-web
npm ci
npm run build
```

If the pages are missing, `/ui/` answers 503 and says so. The API starts either way.

## Sign in

Paste an API key. It is kept in this browser tab only (`sessionStorage`), sent only to the
KubeIntellect server, and forgotten when the tab closes or you choose **Sign out**. The page shows
the role of the key.

A server with no API keys lets you in without one and shows a warning, because anyone who can
reach it has admin access. A dashboard key can read the **Now** screen but not investigations.

The page files themselves are served without a key; they contain no data. Every piece of data is
read from the API with your key. Use HTTPS whenever the server is not on your own machine.

## Now

| Block | What it shows | What it cannot show |
|---|---|---|
| Headline | How many detections there are, and whether the picture is complete: not if a source cannot be read, reports a gap, or the flight recorder is off or has lost events | Whether a problem is solved: the server keeps no resolved state |
| Recent detections | What the detectors found; repeats of one problem on one object are one row | Anything from before a server restart: the list is held in memory |
| Automatic investigations | Investigations of the last 24 hours, their outcome, and what a check after a change found | Investigations that were not recorded |
| State captured before changes | What was saved before a change, and whether it can be restored | Who approved it, or whether the change ran or worked |
| What can be seen right now | Whether the cluster is watched, and the state of predictions, metric queries, the flight recorder and memory | Logs: they are listed as **Not checked** |

An empty block does not mean all is well. When a source cannot be read, or the server reports a
gap, the headline says the picture is incomplete and names the reason. A block that cannot be
refreshed keeps its last content and says when it was read.

Changes waiting for approval are not listed. Use `kq` for them.

## Investigation

Open one from a detection, from an investigation, or by typing a session id. A problem that repeats
within 30 minutes is investigated once, so a repeated detection leads to that investigation.

- **Evidence** lists the tool calls and their results in order. Results may be shortened.
  It says where it comes from: the durable record (with the result of the integrity check), or
  only this server's memory. A durable record needs Postgres; see
  [Flight recorder](flight-recorder.md).
- **Conclusion** is the agent's answer, read from the stored conversation. It is not part of the
  tamper-evident record. While an investigation is running, or after one that stopped early, no
  answer is shown. If there is no stored answer, a short recorded summary is shown, labelled as
  such.
- Secrets are removed from the answer before it is sent. This is cautious: a line that only
  *mentions* a secret, token or password can be removed whole (shown as
  **[line removed to protect secrets]**), so a diagnosis about a missing Secret or an expired token
  may lose its key line. The host of every `http://` and `https://` address is removed too, and
  such a link is shown as **(address removed)**. Other links stay, with their address shown.

"No record was found", "the records were removed" and "it cannot be told" are different answers,
and the page keeps them apart.

## Safety

- Read-only: the console sends no question to the agent and no approval.
- What a change is (its command, and the YAML of an `apply`) is shown only to `superadmin`, `admin` and `operator` keys. The server withholds it from any other key (from 2.9.2; the postmortem and captured manifests from 2.10.1), so a read-only key sees "Not shown to a read-only key." in its place, on both screens. Which approvals were asked for, and at what risk, stay visible.
- Text from the cluster or the model is shown as text: no raw HTML, and no image is loaded.
- The browser is told to load nothing from any other site.

## Limits

- Run one server replica. Detections, and evidence that is only in memory, live in one process.
- **Now** reads again by itself: detections every 15 seconds, automatic investigations every
  minute. On an investigation, **Read again** asks again.
- The console must be served at the root of its address. Behind an ingress that adds a path prefix, it does not work.
- The key stays in this browser tab until you sign out or close the tab. The API documentation page (`/docs`) on the same address loads scripts from a public CDN; set `DISABLE_API_DOCS=true` if you do not want that page next to the console.
- The files under `/ui/` are served without a key and without the request limit, which is why the console is off by default. A wrong key is slowed only by the server's general request limit.
- Text that mentions a secret, token or password has that whole line replaced by a notice before it is shown. A diagnosis about a missing Secret or an expired token can lose the line that names it. Read the full record with `kq replay` or the API when that happens.
- Where a removed address was a link, the console shows "(address removed)" and no link.
