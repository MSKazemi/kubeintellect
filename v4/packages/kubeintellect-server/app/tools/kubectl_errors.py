"""kubectl error interpreter.

Pattern-matches common kubectl failure modes on stderr and returns a single-line
hint to append. The original error is always preserved verbatim by the caller —
this module only produces the diagnostic suggestion.

Designed for non-zero exit codes only. Successful kubectl output is never
interpreted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class _Pattern:
    name: str           # short identifier for structured logs / metrics
    regex: re.Pattern
    hint: str


_PATTERNS: tuple[_Pattern, ...] = (
    # A field of the wrong type in a manifest. Measured 2026-11-14: an unquoted `- echo 'ERROR: …'` in a container
    # command is a YAML *mapping*, and the cluster's three ways of saying so (client-side apply, server-side apply,
    # create) matched no hint here, so an unattended session resent the same manifest 73 times.
    _Pattern(
        "manifest_type_error",
        re.compile(
            r"unrecognized type|cannot unmarshal|expected (?:string|integer|boolean|map|list|array), got",
            re.IGNORECASE,
        ),
        "→ The manifest has a field of the wrong type (for example a mapping where a string is expected). In YAML a "
        "value containing ': ' must be quoted. Fix the field this error names; resending the same manifest cannot "
        "succeed.",
    ),
    _Pattern(
        "already_exists",
        re.compile(r"\(AlreadyExists\)|already exists", re.IGNORECASE),
        "→ The object already exists. Read it (same kind, name and namespace as in your command) and change it in "
        "place; do not create a substitute under another name.",
    ),
    _Pattern(
        "unknown_flag",
        re.compile(r"unknown (?:shorthand )?flag", re.IGNORECASE),
        "→ kubectl does not accept that flag — check that subcommand's `--help`; resending it cannot succeed.",
    ),
    _Pattern(
        "namespace_not_found",
        re.compile(r'namespaces?\s+"[^"]+"\s+not\s+found', re.IGNORECASE),
        "→ Namespace does not exist — run `kubectl get ns` to list valid namespaces.",
    ),
    _Pattern(
        "container_not_found",
        re.compile(r"container\s+\S+\s+is\s+not\s+valid|container\s+not\s+found", re.IGNORECASE),
        "→ Multi-container pod — pass `-c` with one of the container names this error or the pod spec lists.",
    ),
    _Pattern(
        "pod_not_found",
        re.compile(r'pods?\s+"[^"]+"\s+not\s+found', re.IGNORECASE),
        "→ Pod may have been rescheduled — re-run `kubectl get pods` in the same namespace to find the new name.",
    ),
    _Pattern(
        "not_found_generic",
        re.compile(r"\(NotFound\)|not found", re.IGNORECASE),
        "→ Resource not found — verify the namespace (`-n`) and the exact name.",
    ),
    _Pattern(
        "forbidden",
        re.compile(r"\(Forbidden\)|forbidden:", re.IGNORECASE),
        "→ Insufficient RBAC permissions — check the user/serviceaccount role bindings.",
    ),
    _Pattern(
        "apiserver_unreachable",
        # `connection refused` alone missed kubectl's most common form of this error, measured
        # 2026-08-24: "The connection to the server 127.0.0.1:6443 was refused - did you specify
        # the right host or port?" puts four words between "connection" and "refused", so a
        # cluster that is simply down matched no pattern here and got no hint at all.
        re.compile(
            r"connection refused|no route to host|i/o timeout"
            r"|connection to the server .{0,80}? was refused",
            re.IGNORECASE,
        ),
        "→ kube-apiserver unreachable — check cluster connectivity and kubeconfig.",
    ),
    _Pattern(
        "unable_to_connect",
        re.compile(r"unable to connect to the server", re.IGNORECASE),
        "→ Cluster unreachable — kubeconfig may be stale or the context is wrong.",
    ),
    _Pattern(
        "missing_resource_type",
        re.compile(r"the server could not find the requested resource", re.IGNORECASE),
        "→ CRD or API group missing on this cluster — verify with `kubectl api-resources`.",
    ),
    _Pattern(
        "crd_not_recognized",
        re.compile(r"error: unable to recognize", re.IGNORECASE),
        "→ CRD not installed — apply the operator/CRD manifest before this resource.",
    ),
    _Pattern(
        "dns_lookup_failed",
        re.compile(r"dial tcp .* lookup", re.IGNORECASE),
        "→ DNS resolution failed for the apiserver host — check resolv.conf or VPN.",
    ),
    _Pattern(
        "method_not_allowed",
        re.compile(r"MethodNotAllowed", re.IGNORECASE),
        "→ Verb not allowed for this resource — check the resource with `kubectl api-resources`.",
    ),
    _Pattern(
        "immutable_field",
        re.compile(r"cannot patch .* immutable|field is immutable", re.IGNORECASE),
        # Was "use `kubectl replace` or recreate the resource". Measured 2026-11-14: that sentence pointed an
        # unattended session at `replace` and then at a substitute Job under a new name that printed SUCCESS.
        "→ Field is immutable — it cannot be changed in place. Recreating the object deletes it first: that is a "
        "decision for a human, not a retry.",
    ),
    _Pattern(
        "etcd_recovering",
        re.compile(r"etcdserver:\s+(leader changed|request timed out)", re.IGNORECASE),
        "→ etcd is recovering — retry in a few seconds.",
    ),
    _Pattern(
        "yaml_parse_error",
        re.compile(r"error converting YAML to JSON|yaml: unmarshal errors", re.IGNORECASE),
        "→ YAML syntax error — validate with `kubectl apply --dry-run=client`.",
    ),
    _Pattern(
        "invalid_request",
        re.compile(r"The request is invalid|is invalid:|\(Invalid\)|\(BadRequest\)", re.IGNORECASE),
        "→ The API server rejected the request as invalid; the error names the field. Fix it before resending.",
    ),
    _Pattern(
        "concurrent_modification",
        re.compile(
            r"Operation cannot be fulfilled .* the object has been modified",
            re.IGNORECASE,
        ),
        "→ Resource was updated mid-flight — re-fetch and retry the patch.",
    ),
)


# The categories a retry cannot get past inside one investigation: the apiserver is not
# answering, the kubeconfig points nowhere, or the hostname does not resolve. Everything else in
# `_PATTERNS` describes a *cluster* fact (a missing namespace, an RBAC denial) that a differently
# shaped command can still answer, so it is not listed here.
TERMINAL_PATTERNS: frozenset[str] = frozenset({
    "apiserver_unreachable",
    "unable_to_connect",
    "dns_lookup_failed",
})


# Whether resending the *same* command can help. Permanent: the request itself is wrong (4xx-class: invalid, type,
# immutable, exists, unknown flag, not found, forbidden), so an identical retry gets the identical answer — the AWS
# Builders' Library rule that client errors are not worth retrying. Transient: the cluster's state, not the request,
# is the obstacle (a write conflict, etcd re-electing), so the same command may succeed shortly. Patterns in neither
# set, and unmatched errors, are not classified: the reply says nothing rather than guessing.
PERMANENT_PATTERNS: frozenset[str] = frozenset({
    "manifest_type_error", "already_exists", "unknown_flag", "invalid_request", "immutable_field",
    "yaml_parse_error", "forbidden", "method_not_allowed", "crd_not_recognized", "missing_resource_type",
})
# Not-found is deliberately NOT permanent: polling for an object about to be created gets NotFound until it exists,
# and "resending this exact command cannot succeed" would be false there (independent review F12). It keeps its hint.
TRANSIENT_PATTERNS: frozenset[str] = frozenset({"concurrent_modification", "etcd_recovering"})


def error_class(pattern_name: str | None) -> str | None:
    """``"permanent"``, ``"transient"`` or ``None`` (not classified) for a pattern name from `interpret`."""
    if pattern_name in PERMANENT_PATTERNS:
        return "permanent"
    if pattern_name in TRANSIENT_PATTERNS:
        return "transient"
    return None


def interpret(stderr: str) -> tuple[str | None, str | None]:
    """Return (pattern_name, hint) if any pattern matches, else (None, None).

    The caller is responsible for appending the hint to the original output.
    The original error text is never modified or replaced.
    """
    if not stderr:
        return None, None
    for pat in _PATTERNS:
        if pat.regex.search(stderr):
            return pat.name, pat.hint
    return None, None


def annotate(output: str) -> tuple[str, str | None]:
    """Append a hint to ``output`` when a known pattern is detected.

    Returns ``(annotated_output, pattern_name)``. ``pattern_name`` is ``None``
    when no pattern matched — useful for structured-log telemetry.
    """
    pattern_name, hint = interpret(output)
    if hint is None:
        return output, None
    if hint in output:  # already annotated; don't double-append
        return output, pattern_name
    return f"{output.rstrip()}\n{hint}", pattern_name
