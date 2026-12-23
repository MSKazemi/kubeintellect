"""Structural and semantic validation of the v2 research records. Standard library only.

    python validate_dataset.py                 # validates data/incidents-v2.jsonl
    python validate_dataset.py path/to.jsonl

Nothing in a record is ever executed.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
SCHEMA_PATH = HERE / "schema" / "incident-v2.schema.json"
DEFAULT_DATA = HERE / "data" / "incidents-v2.jsonl"

_TYPES = {"object": dict, "array": list, "string": str, "integer": int}
_READ_ONLY = ("kubectl get ", "kubectl describe ", "kubectl logs ", "kubectl rollout status ")
_SHELL = re.compile(r"[;&|`<>\n\r]|\$\(")
_SECRET_RESOURCE = re.compile(r"\bsecrets?\b", re.IGNORECASE)
_SENSITIVE = {
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
    "provider API key": r"\b(?:sk-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,})",
    "JSON web token": r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "bearer token": r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}",
    "credential assignment": r"(?i)(?:password|passwd|token|secret|api[_-]?key)\s*[=:]\s*[^\s<\"']{6,}",
    "credentials in a URL": r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@",
    "IP address": r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
    "e-mail address": r"\b[\w.+-]+@[\w-]+\.[A-Za-z]{2,}\b",
}


def check_schema(value, schema: dict, where: str = "record") -> list[str]:
    """The subset of JSON Schema that incident-v2.schema.json uses."""
    if "const" in schema:
        expected = schema["const"]
        return [] if type(value) is type(expected) and value == expected else [f"{where}: must be {expected!r}"]
    if "enum" in schema:
        return [] if value in schema["enum"] else [f"{where}: {value!r} is not an allowed value"]
    kind = schema.get("type")
    if kind and (not isinstance(value, _TYPES[kind]) or isinstance(value, bool)):
        return [f"{where}: must be of type {kind}"]
    problems = []
    if kind == "string":
        if len(value) < schema.get("minLength", 0):
            problems.append(f"{where}: is empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            problems.append(f"{where}: does not match {schema['pattern']}")
    elif kind == "array":
        if len(value) < schema.get("minItems", 0):
            problems.append(f"{where}: has too few items")
        for i, item in enumerate(value):
            problems += check_schema(item, schema["items"], f"{where}[{i}]")
    elif kind == "object":
        properties = schema.get("properties", {})
        problems += [f"{where}: missing {name}" for name in schema.get("required", []) if name not in value]
        if schema.get("additionalProperties") is False:
            problems += [f"{where}: unknown field {name}" for name in value if name not in properties]
        for name, sub in properties.items():
            if name in value:
                problems += check_schema(value[name], sub, f"{where}.{name}")
    return problems


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def exact_key(record: dict) -> str:
    """Everything the record says, without the labels that merely locate it."""
    return json.dumps([record["question"], record["evidence"], record["root_cause"]], sort_keys=True)


def normalized_key(record: dict) -> str:
    """The story with names and numbers removed, so a renamed copy still matches."""
    # Joined decoded strings, not the JSON dump: an escaped newline would glue "\n" onto a name.
    story = [record["question"], record["evidence"], record["root_cause"]]
    text = " | ".join(_strings(story)).lower()
    for name, placeholder in ((record["workload"], "<wl>"), (record["namespace"], "<ns>")):
        text = re.sub(rf"\b{re.escape(name.lower())}\b", placeholder, text)
    text = re.sub(r"<wl>-[0-9a-f]{8}-[a-z]\d{3}", "<pod>", text)
    return re.sub(r"\s+", " ", re.sub(r"\d+", "0", text))


def validate(records: list[dict]) -> list[str]:
    """Return every violation; an empty list means the records are releasable."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if not records:
        return ["no records"]
    problems: list[str] = []
    ids: set[str] = set()
    exact: dict[str, str] = {}
    normalized: dict[str, tuple[str, str]] = {}
    template_split: dict[str, str] = {}
    for index, record in enumerate(records):
        rid = record.get("id", f"#{index}") if isinstance(record, dict) else f"#{index}"
        structural = check_schema(record, schema, str(rid))
        problems += structural
        for text in _strings(record):
            problems += [f"{rid}: looks like a {label}" for label, pattern in _SENSITIVE.items()
                         if re.search(pattern, text)]
        if structural:
            continue
        if rid in ids:
            problems.append(f"{rid}: duplicate id")
        ids.add(rid)
        if record["id"] != f"ki-syn-{record['fault_class']}-{record['variant']}":
            problems.append(f"{rid}: id does not match its fault_class and variant")
        if record["template_id"] != f"ki-tpl-{record['fault_class']}":
            problems.append(f"{rid}: template_id does not match fault_class")
        for item in record["evidence"]:
            query = item["query"]
            if item["tool"] == "kubectl":
                if not query.startswith(_READ_ONLY) or _SHELL.search(query) or _SECRET_RESOURCE.search(query):
                    problems.append(f"{rid}: unsafe evidence query {query!r}")
            elif query.startswith("kubectl "):
                problems.append(f"{rid}: kubectl command labelled {item['tool']}")
        previous = template_split.setdefault(record["template_id"], record["split"])
        if previous != record["split"]:
            problems.append(f"{rid}: template {record['template_id']} is in both {previous} and {record['split']}")
        key = exact_key(record)
        if key in exact:
            problems.append(f"{rid}: exact duplicate of {exact[key]}")
        exact.setdefault(key, rid)
        other, split = normalized.setdefault(normalized_key(record), (rid, record["split"]))
        if split != record["split"]:
            problems.append(f"{rid}: normalized duplicate of {other} across {split} and {record['split']}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0]) if args else DEFAULT_DATA
    if not path.is_file():
        print(f"no such file: {path}", file=sys.stderr)
        return 1
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    problems = validate(records)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"ok: {len(records)} records valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
