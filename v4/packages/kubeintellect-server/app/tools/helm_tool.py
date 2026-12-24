"""
run_helm — read-only Helm inspection tool.

Allows the agent to query Helm release state, values, manifests, and history
without any risk of mutating the cluster.

Safety layers:
  1. Shell injection prevention  — reject dangerous shell metacharacters
  2. Write-verb block            — install/upgrade/rollback/uninstall are refused
  3. Protected-namespace block   — the same blocklist `run_kubectl` enforces
  4. Secret stripping            — `helm get` and `helm status` can render the chart's own Secret
                                   objects; those documents are removed from the output
  4b. Argument allowlist         — each command accepts only the flags it needs to inspect a
                                   release; `helm show` takes only `<repo>/<chart>` from an
                                   already configured repository, `helm search` only `repo`
  4c. Environment report         — `helm env` runs without the `HELM_KUBE*` variables
  5. subprocess with shell=False — no shell interpolation
  6. Output cap                  — truncate at 6 000 chars
  7. Identity                    — helm runs with the same kubeconfig `run_kubectl` would use for
                                   this request (`kubectl_tool._kubectl_env`)

Helm keeps releases in Secrets, so a restricted identity without Secret access gets Forbidden from
the API server. That is the answer; this tool never retries as the server's own identity.

Layers 3 and 4 were absent until 2026-08-20. "Read-only" was enforced against the *cluster*
and not against *what may be read*, so this tool answered questions `run_kubectl` refuses:
`helm get values kubeintellect -n kubeintellect`, `helm get manifest … -n kube-system`, and
`helm list -n monitoring` all ran. `docs/security.md` states that infrastructure namespaces are
blocked including reads and that Secrets are shielded for every role — guarantees about the
product, not about one of its two tools.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from typing import Annotated

import yaml

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg, tool

from app.core.config import settings
from app.tools import kubectl_errors, session_identity
from app.tools.output_policy import mark_unavailable, truncation_marker, unavailable_notice
from app.tools.kubectl_tool import (
    _blocked_resources,
    _bound_namespace_of,
    _flag_value,
    _kubectl_env,
    _resource_spellings,
)
from app.tools.namespace_guard import withheld_note
from app.utils.logger import get_logger
from app.utils.redact import redact_command, redact_secrets

logger = get_logger(__name__)

_OUTPUT_CAP = 6_000

# ── Allowed read-only verbs ───────────────────────────────────────────────────
_READ_ONLY_VERBS = {
    "list", "get", "status", "history", "env", "version", "show", "search",
}

# ── Blocked write verbs ───────────────────────────────────────────────────────
_WRITE_VERBS = {
    "install", "upgrade", "rollback", "uninstall", "delete", "repo",
    "plugin", "dependency", "package", "push", "pull", "create", "lint",
    "template",  # allowed conceptually but excluded to keep scope narrow
}

# Shell metacharacters that are never needed in a Helm inspection command.
_SHELL_METACHAR = re.compile(r"[;&`$\\|<>]")


# Helm's own connection/identity family — the same guarantee as `run_kubectl`'s
# `_CONNECTION_FLAGS`, spelled the way Helm spells it. Both tools talk to the same cluster with
# the same pinned kubeconfig, so a hole in either is a hole in the product: `helm list -A
# --kube-as-user system:masters` and `--kube-apiserver https://attacker.example.com` both reached
# `subprocess.run` byte-for-byte until 2026-08-20. `--kube-*` is matched by prefix because every
# Helm connection override is spelled that way.
_HELM_CONNECTION_FLAGS = frozenset({"--kubeconfig", "--registry-config", "--repository-config"})


def _connection_flag_in(tokens: list[str]) -> str | None:
    """The first connection/identity override in the command, or None."""
    for tok in tokens:
        if not tok.startswith("-"):
            continue
        name = tok.split("=", 1)[0]
        if name in _HELM_CONNECTION_FLAGS or name.startswith("--kube-"):
            return name
    return None


def _normalise(command: str) -> str:
    """Strip leading 'helm' if the LLM doubled it, and lowercase the verb."""
    cmd = command.strip()
    if not cmd.startswith("helm"):
        cmd = f"helm {cmd}"
    return cmd


def _extract_verb(tokens: list[str]) -> str:
    """The helm subcommand, ignoring any global flags that precede it.

    This was `tokens[1]`, the same parse `run_kubectl` had until pass 51 — but here it failed
    *closed*, because the check below is an allowlist: `helm -n prod list` was answered
    "'helm -n' is not a supported subcommand" rather than executed. A usability bug, not a
    bypass, and a direct demonstration of why the kubectl verb sets were inverted to an
    allowlist: the identical parser defect is catastrophic behind a deny-list and merely
    annoying behind an allowlist.
    """
    i = _skip_flags(tokens, 1)
    return tokens[i].lower() if i < len(tokens) else ""


def _skip_flags(tokens: list[str], start: int) -> int:
    """Index of the first token from `start` that is neither a flag nor a flag's value."""
    i = start
    while i < len(tokens):
        tok = tokens[i]
        if not tok.startswith("-"):
            return i
        # `-n prod` consumes its value; `-n=prod`, `-nprod`, `-A` do not.
        if tok in ("-n", "--namespace", "-o", "--output", "--kube-context", "--kubeconfig"):
            i += 2
        else:
            i += 1
    return len(tokens)


# ── Argument allowlist ────────────────────────────────────────────────────────
# Per command, the flags it may take, each mapped to "consumes a value". Anything absent is refused:
# several helm flags read a file, fetch an address, or re-render output past the filters below.
_ANYWHERE = {"-n": True, "--namespace": True, "-h": False, "--help": False}
_OUTPUT = {"-o": True, "--output": True}
# The only flags accepted before the (sub)command is known. Both consume a value, so helm's own
# command lookup and this parser cannot disagree about which token is the command.
_BEFORE_COMMAND = {"-n": True, "--namespace": True, **_OUTPUT}
_CANONICAL_FLAG = {"-n": "--namespace", "-o": "--output"}


def _flags(value: str = "", boolean: str = "") -> dict[str, bool]:
    return {**{f: True for f in value.split()}, **{f: False for f in boolean.split()}}


_GET = {**_flags(value="--revision"), **_OUTPUT}
_SHOW = _flags(value="--version", boolean="--devel")
_COMMAND_FLAGS: dict[str, dict[str, bool]] = {
    # No `-q`/`--short` or `--no-headers`: the namespace filter needs the namespace column.
    "list": {
        **_flags(
            value="-f --filter -l --selector -m --max --offset",
            boolean="-A --all-namespaces -a --all -d --date -r --reverse --deployed --failed "
                    "--pending --superseded --uninstalled --uninstalling",
        ),
        **_OUTPUT,
    },
    "status": {**_flags(value="--revision", boolean="--show-desc"), **_OUTPUT},
    "history": {**_flags(value="--max"), **_OUTPUT},
    "env": {},
    "version": _flags(boolean="--short"),
    "get all": _GET,
    "get hooks": _GET,
    "get manifest": _GET,
    "get metadata": _GET,
    "get notes": _GET,
    "get values": {**_GET, **_flags(boolean="-a --all")},
    "show all": _SHOW,
    "show chart": _SHOW,
    "show crds": _SHOW,
    "show readme": _SHOW,
    "show values": {**_SHOW, **_flags(value="--jsonpath")},
    "search repo": {
        **_flags(
            value="--version --max-col-width",
            boolean="-r --regexp -l --versions --devel --fail-on-no-result",
        ),
        **_OUTPUT,
    },
}
_VERBS_WITH_SUBCOMMANDS = {"get", "show", "search"}

# `<repo>/<chart>` and nothing else: no URL scheme, no `oci://`, no absolute or dotted path.
_CHART_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")


def _parse_command(tokens: list[str]) -> tuple[str, list[str], list[tuple[str, str]]] | str:
    """`(command, arguments, valued_flags)`, or the refusal for the first thing not on the list.

    Reads flags as pflag does: `--flag=value`, `--flag value`, `-nVALUE`, `-n=VALUE`, shorthand
    groups and `--`.
    """
    positionals: list[str] = []
    values: list[tuple[str, str]] = []
    command: str | None = None
    allowed = _BEFORE_COMMAND
    options_ended = False
    i = 1

    def refuse(what: str) -> str:
        return (
            f"[Not Allowed] '{what}' is not accepted for 'helm {command or '<command>'}'. "
            "run_helm only takes the arguments needed to inspect releases and configured "
            "repositories; write flags other than -n after the command."
        )

    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not options_ended and tok == "--":
            if command is None:
                return refuse(tok)
            options_ended = True
        elif options_ended or not tok.startswith("-") or tok == "-":
            positionals.append(tok)
            if command is None:
                verb = positionals[0].lower()
                if verb not in _VERBS_WITH_SUBCOMMANDS:
                    command = verb
                elif len(positionals) == 2:
                    command = f"{verb} {positionals[1]}"
                if command is not None:
                    if command not in _COMMAND_FLAGS:
                        return (
                            f"[Not Allowed] 'helm {command}' is not a supported command. "
                            f"Supported: {', '.join(sorted(_COMMAND_FLAGS))}."
                        )
                    allowed = {**_ANYWHERE, **_COMMAND_FLAGS[command]}
        elif tok.startswith("--"):
            name, eq, value = tok.partition("=")
            if name not in allowed:
                return refuse(name)
            if allowed[name]:
                if not eq:
                    value = tokens[i] if i < len(tokens) else ""
                    i += 1
                values.append((name, value))
        else:
            for j in range(1, len(tok)):
                name = f"-{tok[j]}"
                if name not in allowed:
                    return refuse(name)
                if allowed[name]:
                    rest = tok[j + 1:]
                    if rest:
                        value = rest.removeprefix("=")
                    else:
                        value = tokens[i] if i < len(tokens) else ""
                        i += 1
                    values.append((_CANONICAL_FLAG.get(name, name), value))
                    break
                if tok[j + 1:j + 2] == "=":
                    break  # `-A=false`: the rest is this boolean's value

    if command is None:
        return (
            "[Not Allowed] Name a complete command. "
            f"Supported: {', '.join(sorted(_COMMAND_FLAGS))}."
        )
    arguments = positionals[len(command.split()):]

    # `-o` is accepted before the command is known; hold it to the command's own list too.
    if "--output" not in _COMMAND_FLAGS[command] and any(f == "--output" for f, _ in values):
        return refuse("--output")

    if command == "status" and any(v != "table" for f, v in values if f == "--output"):
        return (
            "[Not Allowed] 'helm status' is only available as a table: its JSON and YAML forms "
            "embed the whole release, Secrets included. Use 'helm get values' or "
            "'helm get manifest' for those parts."
        )

    if command.startswith("show "):
        ref = arguments[0] if len(arguments) == 1 else ""
        # helm reads a local path in preference to a repository chart of the same name.
        if not _CHART_REF.fullmatch(ref) or os.path.exists(ref):
            return (
                "[Not Allowed] 'helm show' takes one chart written as repository/chart, from a "
                "repository that is already configured. Local paths, URLs and oci:// references "
                "are not permitted."
            )

    return command, arguments, values


def _blocked_namespace(tokens: list[str]) -> str | None:
    """The protected namespace this helm command targets, if any."""
    ns = _flag_value(tokens, "-n", "--namespace")
    if ns and ns.lower() in settings.kubectl_blocked_namespaces:
        return ns.lower()
    return None


# `kind: Secret`, `kind: "Secret"`, `kind: \'Secret\'` and `kind: Secret  # managed by …` are one
# line. The value used to be matched as a bare token to end-of-line, so measured 2026-08-20 both
# the quoted form and a trailing comment kept the document — and the base64 `data:` with it.
# A quote is not a kind, and a comment is not part of the value.
_KIND_RE = re.compile(r"""(?mi)^kind:\s*(?:"|')?([A-Za-z0-9.-]+)(?:"|')?\s*(?:\#.*)?$""")


# The same line at any depth, as a mapping key or the first key of a list item.
_ANY_KIND_RE = re.compile(
    r"""(?mi)^[ \t]*(?:-[ \t]+)*["']?kind["']?:[ \t]*["']?([A-Za-z0-9.-]+)["']?[ \t]*(?:\#.*)?$"""
)
# `helm get all` writes these headings between YAML documents. Split on them too, or the heading
# of the next section makes the document before it unparseable.
_SECTION_RE = re.compile(
    r"(?m)^(---|(?:HOOKS|MANIFEST|NOTES|USER-SUPPLIED VALUES|COMPUTED VALUES):)[ \t]*$"
)
_MAX_LIST_DEPTH = 8


def _is_blocked_kind(kind: str, blocked: frozenset[str]) -> bool:
    # `SecretList` holds Secrets, and its items need not repeat their kind.
    names = {kind, kind.removesuffix("List")}
    return any(_resource_spellings(name) & blocked for name in names)


def _holds_blocked_kind(node: object, blocked: frozenset[str], depth: int = 0) -> bool:
    """Whether a parsed object is a protected one, or a List that wraps one.

    Only `*List` objects are descended into: a RoleBinding's `subjects` name a ServiceAccount
    without containing one.
    """
    if not isinstance(node, dict):
        return False
    kind = node.get("kind")
    if not isinstance(kind, str):
        return False
    if _is_blocked_kind(kind, blocked):
        return True
    items = node.get("items")
    if not kind.endswith("List") or not isinstance(items, list):
        return False
    if depth >= _MAX_LIST_DEPTH:
        return True
    return any(_holds_blocked_kind(item, blocked, depth + 1) for item in items)


def _is_blocked_document(doc: str, blocked: frozenset[str]) -> bool:
    match = _KIND_RE.search(doc)
    if match and _is_blocked_kind(match.group(1), blocked):
        return True
    try:
        # Reads what the line match cannot: List items, JSON, flow style, an indented root.
        return any(_holds_blocked_kind(node, blocked) for node in yaml.safe_load_all(doc))
    except Exception:
        # Not YAML (release headers, notes). For a List that cannot be read, any protected
        # kind at any depth is enough to withhold it.
        if not (match and match.group(1).endswith("List")):
            return False
        return any(_is_blocked_kind(kind, blocked) for kind in _ANY_KIND_RE.findall(doc))


def _strip_blocked_kinds(output: str) -> str:
    """Remove YAML documents whose `kind` is a protected resource, or a List holding one.

    `helm get manifest` and `helm get all` render every object in the release, Secrets included
    and with their base64 `data:` intact. `run_kubectl` blocks Secrets and ServiceAccounts for
    **every** role and regardless of namespace, so leaving them readable here would make that
    guarantee a statement about one tool rather than about the product. Document-level removal
    keeps the rest of the manifest intact and readable, which is the point of the tool.
    """
    # Expanded on both sides — the rendered manifest's `kind:` is folded by
    # `_resource_spellings`, and so is what the operator configured.
    blocked = _blocked_resources()
    parts = _SECTION_RE.split(output)  # [document, separator, document, ...]
    kept, dropped = [], 0
    for index in range(0, len(parts), 2):
        separator = parts[index - 1] if index else ""
        if _is_blocked_document(parts[index], blocked):
            dropped += 1
            if separator != "---":
                kept.append(separator + "\n")
            continue
        kept.append(separator + parts[index])
    result = "".join(kept)
    if dropped:
        result += (
            f"\n[{dropped} object(s) of a protected kind were removed from this manifest. "
            "Kubernetes Secrets and ServiceAccount tokens are shielded from inspection "
            "to protect cluster credentials.]"
        )
    return result


# The headings `helm status` writes: a top-level one (`TEST SUITE:`, `NOTES:`) and one per kind.
_HEADING_RE = re.compile(r"[A-Z][A-Z -]*:")
_RESOURCE_KIND_RE = re.compile(r"==> (?:\S+/)?([A-Za-z0-9.-]+)(?:\(related\))?\s*$")


def _strip_protected_resources(output: str) -> str:
    """Remove protected kinds from the `RESOURCES:` section of a `helm status` table.

    Helm 4 always prints it, one small table per kind. The Secret tables hold no values, but they
    name each Secret with its type and key count, which `run_kubectl` refuses for every role.
    Only that section is read: the notes after it are the chart author's text.
    """
    blocked = _blocked_resources()
    kept, dropped, inside, skipping = [], 0, False, False
    for line in output.splitlines(keepends=True):
        text = line.rstrip()
        if not inside:
            inside = text == "RESOURCES:"
        elif _HEADING_RE.match(text):
            inside = skipping = False
        elif text.startswith("==> "):
            match = _RESOURCE_KIND_RE.match(text)
            skipping = not match or _is_blocked_kind(match.group(1), blocked)
            dropped += skipping
        if not skipping:
            kept.append(line)
    result = "".join(kept)
    if dropped:
        result += (
            f"\n[{dropped} protected resource listing(s) were removed from RESOURCES. "
            "Kubernetes Secrets and ServiceAccount tokens are shielded from inspection "
            "to protect cluster credentials.]"
        )
    return result


def _log_silent_filter(dropped: int, out_format: str) -> None:
    """The one path where withholding cannot be announced in-band. Say so in the log.

    A bare JSON/YAML sequence has no field to carry the notice and no room after it, so
    `helm list -A -o json` returns a short array with nothing marking it short. Asserted as a
    limit in `tests/test_a_filtered_listing_says_so.py` rather than left to be discovered.
    """
    if dropped:
        logger.warning(
            f"run_helm: {dropped} release(s) withheld from a '-o {out_format}' listing; "
            "that format cannot carry the notice — the table format can."
        )


def _noting_releases(text: str, dropped: int) -> str:
    """Say when `helm list` came back short — same rule as the kubectl filters.

    A release listing is how the agent learns what is deployed. Removing rows without saying so
    turns "prometheus is not installed" into a conclusion the tool invited.
    """
    return text + withheld_note(dropped, "release") if dropped else text


def _filter_release_namespaces(output: str) -> str:
    """Drop rows/entries for protected namespaces from a `helm list -A` result.

    Handles the default table, `-o json` and `-o yaml`, because a filter that only covers the
    format nobody asked for is not a filter — see `_filter_namespace_output` in `kubectl_tool`.
    """
    blocked = settings.kubectl_blocked_namespaces
    stripped = output.lstrip()
    if stripped.startswith(("[", "{")):
        try:
            doc = json.loads(output)
        except ValueError:
            return (
                "[Protected] This release listing could not be parsed, so releases in "
                "protected namespaces could not be removed from it."
            )
        if isinstance(doc, list):
            # `helm list -o json` is a bare array, so there is nowhere inside the document to
            # put the notice and nothing may be appended after it without making the payload
            # unparseable. Documented limit — the table format says what was withheld.
            kept = [r for r in doc
                    if not (isinstance(r, dict)
                            and str(r.get("namespace", "")).lower() in blocked)]
            _log_silent_filter(len(doc) - len(kept), "json")
            return json.dumps(kept, indent=2)
        return output
    if stripped.startswith("- "):
        try:
            doc = yaml.safe_load(output)
        except yaml.YAMLError:
            return (
                "[Protected] This release listing could not be parsed, so releases in "
                "protected namespaces could not be removed from it."
            )
        if isinstance(doc, list):
            kept = [r for r in doc
                    if not (isinstance(r, dict)
                            and str(r.get("namespace", "")).lower() in blocked)]
            _log_silent_filter(len(doc) - len(kept), "yaml")
            return yaml.safe_dump(kept, default_flow_style=False, sort_keys=False)
        return output
    # Default table: NAME<tab>NAMESPACE<tab>...
    lines = output.splitlines(keepends=True)
    kept = []
    for idx, line in enumerate(lines):
        parts = line.split()
        if idx == 0 or len(parts) < 2 or parts[1].lower() not in blocked:
            kept.append(line)
    return _noting_releases("".join(kept), len(lines) - len(kept))


def _helm_env(config) -> tuple[dict[str, str], bool]:
    """The environment helm runs with for this request, and whether it is a restricted identity.

    The kubeconfig is the one `run_kubectl` would use. For a restricted one, Helm's own `HELM_KUBE*`
    variables are removed because they override the kubeconfig, and the SQL release driver is refused
    because it reads releases from a database without asking the API server.
    """
    env = _kubectl_env(config)
    restricted = env["KUBECONFIG"] != os.path.expanduser(settings.KUBECONFIG_PATH)
    if not restricted:
        return env, False
    if env.get("HELM_DRIVER", "").strip().lower() == "sql":
        raise session_identity.IdentityUnavailable(
            "HELM_DRIVER=sql reads releases from a database, which a restricted identity does not bound"
        )
    return {k: v for k, v in env.items() if not k.startswith("HELM_KUBE")}, True


@tool
def run_helm(
    command: str,
    # The annotation MUST stay exactly `RunnableConfig` (AGENTS.md safety invariant 6): widened,
    # the run config is not injected and helm silently runs as the server's own identity.
    config: Annotated[RunnableConfig, InjectedToolArg] = None,  # type: ignore[assignment]
) -> str:
    """Run a read-only Helm command to inspect release state.

    Use this whenever you need to understand the current Helm release
    configuration, history, or values — especially when diagnosing workloads
    that were deployed via Helm.

    Supported subcommands:
      helm list [-n <ns>] [-A]                — list releases
      helm status <release> [-n <ns>]         — show release status and notes
      helm get values <release> [-n <ns>]     — show user-supplied values
      helm get manifest <release> [-n <ns>]   — show rendered manifests
      helm get notes <release> [-n <ns>]      — show chart notes
      helm get all <release> [-n <ns>]        — all of the above
      helm history <release> [-n <ns>]        — show revision history
      helm show chart <repo>/<chart>          — inspect chart metadata
      helm show values <repo>/<chart>         — inspect chart default values
      helm search repo <keyword>              — search the configured repositories
      helm env                                — show Helm environment (no HELM_KUBE* values)
      helm version                            — show Helm client version

    NOT supported (write operations):
      install, upgrade, rollback, uninstall, repo add/update, plugin install

    NOT accepted:
      local chart paths, chart URLs, oci:// references, --repo, search hub, --template,
      --debug, 'status -o json|yaml', 'list -q', and any flag not needed for inspection

    Examples:
      helm list -A
      helm status my-release -n production
      helm get values my-release -n staging
      helm history my-release -n default
    """
    cmd = _normalise(command)
    logger.debug(f"run_helm: {redact_command(cmd)}")

    # ── 1. Shell injection guard ──────────────────────────────────────────────
    if _SHELL_METACHAR.search(cmd):
        return (
            "[Error] Command contains disallowed shell characters. "
            "Use plain helm subcommands without shell operators."
        )

    # ── 2. Parse tokens ───────────────────────────────────────────────────────
    try:
        tokens = shlex.split(cmd)
    except ValueError as exc:
        return f"[Error] Could not parse command: {exc}"

    if tokens[0] != "helm":
        return "[Not Allowed] run_helm only runs the helm binary."

    # ── 2b. Connection and identity are the deployment's, not the caller's ────
    conn_flag = _connection_flag_in(tokens)
    if conn_flag:
        logger.warning(f"run_helm: refused connection/identity override {conn_flag!r}: {redact_command(cmd)!r}")
        return (
            f"[Protected] '{conn_flag}' is not permitted. Which cluster this connects to, and "
            "the identity it uses, are fixed by the deployment — they are not part of a query. "
            "Ask the question without it."
        )

    verb = _extract_verb(tokens)

    # ── 3. Write-verb block ───────────────────────────────────────────────────
    if verb in _WRITE_VERBS:
        return (
            f"[Not Allowed] 'helm {verb}' is a write operation. "
            "run_helm only supports read-only inspection commands "
            "(list, get, status, history, env, version, show, search). "
            "To apply Helm changes, ask the user to run the command manually."
        )

    if verb not in _READ_ONLY_VERBS:
        return (
            f"[Not Allowed] 'helm {verb}' is not a supported subcommand. "
            f"Supported: {', '.join(sorted(_READ_ONLY_VERBS))}."
        )

    # ── 3b. Protected namespace ───────────────────────────────────────────────
    # The same blocklist run_kubectl enforces, read with the same parser, so the two tools
    # cannot disagree about which namespaces are off limits.
    blocked_ns = _blocked_namespace(tokens)
    if blocked_ns:
        logger.warning(f"run_helm: blocked protected access: {redact_command(cmd)!r}")
        return (
            f"[Protected] Access to namespace '{blocked_ns}' is not permitted. "
            "This is an infrastructure namespace."
        )

    # ── 3c. Arguments ─────────────────────────────────────────────────────────
    parsed = _parse_command(tokens)
    if isinstance(parsed, str):
        logger.warning(f"run_helm: refused arguments: {redact_command(cmd)!r}")
        return parsed
    for flag, value in parsed[2]:
        if flag == "--namespace" and value.lower() in settings.kubectl_blocked_namespaces:
            logger.warning(f"run_helm: blocked protected access: {redact_command(cmd)!r}")
            return (
                f"[Protected] Access to namespace '{value.lower()}' is not permitted. "
                "This is an infrastructure namespace."
            )

    # ── 3d. Whose identity ────────────────────────────────────────────────────
    try:
        env, restricted = _helm_env(config)
    except session_identity.IdentityUnavailable as exc:
        logger.warning(f"run_helm: session identity unavailable, nothing run: {exc}")
        return (
            f"[Session identity unavailable] {exc}. This session may only use helm as its own "
            "restricted Kubernetes identity, so nothing was run. Stop and report this; it is a "
            "deployment problem, not something a different command can fix."
        )

    # `helm env` prints the HELM_KUBE* variables, bearer token included. It contacts no cluster,
    # so it runs without them rather than having its output scrubbed.
    if verb == "env":
        env = {k: v for k, v in env.items() if not k.startswith("HELM_KUBE")}

    # ── 4. Run with shell=False ───────────────────────────────────────────────
    try:
        proc = subprocess.run(
            tokens,
            env=env,
            shell=False,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=30,
            check=False,
        )
    except FileNotFoundError:
        return mark_unavailable(
            "[Error] 'helm' binary not found on PATH. "
            "Helm may not be installed in this environment.",
            "helm is not on PATH.",
        )
    except subprocess.TimeoutExpired:
        return "[Error] helm command timed out after 30 seconds."
    except Exception as exc:
        return f"[Error] Failed to run helm: {exc}"

    stdout, stderr = proc.stdout or "", proc.stderr or ""
    if restricted and proc.returncode != 0 and "unauthorized" in stderr.lower():
        # Revoked or expired early: the next call mints a fresh token (as in run_kubectl).
        bound = _bound_namespace_of(config)
        if bound and settings.SESSION_IDENTITY_ENABLED:
            session_identity.forget(bound)
        else:
            session_identity.forget(session_identity.READONLY_KEY)

    # ── 4b. Strip what run_kubectl would never have returned ──────────────────
    # Every `helm get`, not an enumerated pair of subcommands. This read the subcommand as the
    # first non-flag token in `tokens[2:]`, so measured 2026-08-20 `helm -n prod get manifest shop`
    # — the flag written first, which is how anyone writes it — took `prod` as the subcommand and
    # returned the release's Secrets with their base64 `data:` intact. `helm get hooks` renders
    # manifests too and was never on the list at all. The stripper is a no-op on output that has
    # no protected `kind:` line, so there is nothing to gain from guessing which subcommand
    # produces one.
    # STDOUT ONLY. Merging stderr in first made a routine `WARNING: Kubernetes configuration
    # file is group-readable` part of the document handed to `json.loads`, so measured 2026-08-24
    # a **successful** `helm list -A -o json` and an unreachable cluster returned the same string
    # — "[Protected] This release listing could not be parsed" — with the release and the error
    # both deleted. A filter parses a listing; it must never be shown an error message.
    # `status` too: with HELM_DEBUG set on the server it prints the release manifest.
    if verb in ("get", "status"):
        stdout = _strip_blocked_kinds(stdout)
    if verb == "status":
        stdout = _strip_protected_resources(stdout)
    if verb == "list":
        stdout = _filter_release_namespaces(stdout)
    # helm quotes URLs, and sometimes values, in its errors. Classification below reads the
    # raw text; only the redacted copy is returned.
    raw_detail = stderr.strip()
    stdout, detail = stdout.strip(), redact_secrets(raw_detail, max_chars=None)

    # ── 4c. Compose the answer ────────────────────────────────────────────────
    # `run_kubectl` says `[kubectl exited N]`; the exit code reached this answer only when helm
    # printed nothing at all, so every other failure was returned as if it were the result.
    if proc.returncode != 0:
        output = f"[helm exited {proc.returncode}] " + (
            detail or "(helm wrote nothing to stderr)"
        )
        # helm talks to the same apiserver kubectl does, so it fails the same way and is
        # classified by the same patterns rather than a second copy of them.
        if kubectl_errors.interpret(raw_detail)[0] in kubectl_errors.TERMINAL_PATTERNS:
            output += "\n" + unavailable_notice("The cluster is not reachable from here.")
        if restricted and "forbidden" in raw_detail.lower():
            output += (
                "\n[This session reads Helm as its own restricted Kubernetes identity. Helm keeps "
                "releases in Secrets, which that identity may not be allowed to read. This says "
                "nothing about which releases exist; do not retry.]"
            )
        # `run_kubectl` has to record whether kubectl printed anything *before* its pipe
        # emulator runs, because `_apply_pipes("")` manufactures "(no matching lines)". Neither
        # helm filter does that — both are the identity on input with nothing in it, which
        # `test_a_helm_warning_is_not_a_parse_failure.py` pins so this stays true.
        if stdout:
            output += (
                "\n\nhelm also produced this output before/alongside the error — it may be "
                f"partial, and absence from it is NOT evidence:\n{stdout}"
            )
    else:
        output = stdout or detail or "(no output)"
        if stdout and detail:
            output += (
                f"\n\n[helm also wrote to stderr. helm exited 0, so this is a warning about "
                f"the client, not part of the result:\n{detail}]"
            )

    if verb == "env":
        output += (
            "\n[HELM_KUBE* connection and credential variables are withheld; an empty value "
            "above does not mean the server leaves it unset.]"
        )

    # ── 5. Output cap ─────────────────────────────────────────────────────────
    if len(output) > _OUTPUT_CAP:
        omitted = len(output) - _OUTPUT_CAP
        # Until 2026-08-24 this said "[... N chars truncated]" — which matches neither string
        # the coordinator prompt tells the model to watch for, so the one reader of this line
        # was never looking for it. The wording is not this module's to choose.
        output = output[:_OUTPUT_CAP] + "\n" + truncation_marker(
            omitted, hint="narrow with `-n` and one namespace, or name a single release"
        )

    logger.debug(f"run_helm: exit={proc.returncode} output_len={len(output)}")
    return output or "(no output)"
