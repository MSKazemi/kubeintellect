"""Derive the v2 research format and its checksum manifest from the 24-row dataset.

    python build_release.py            # writes data/incidents-v2.jsonl and manifest.json
    python build_release.py --check    # fails if any committed artifact differs from a fresh build

Nothing here talks to Hugging Face, a cluster or a model.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
SPLIT_SEED = "ki-split-1"
SCHEMA_VERSION = "2.0.0"
HUB_REVISION = "8523d15615f30e9ca53916d1ebd1d49430f26bf7"
KNOWN_LIMITATIONS = [
    "stuck_rollout_bad_probe: one log line states the answer ('the app serves ...').",
    "pvc_storageclass_missing: the proposed command only deletes the claim; it does not recreate it.",
    "One template per fault class, so a template-grouped split holds out whole fault classes.",
]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"ki_dataset_{name}", HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generator = _load("build_dataset")
validator = _load("validate_dataset")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def assign_split(template_id: str, origin: str, seed: str = SPLIT_SEED) -> str:
    """Per template and independent of the other templates, so adding one never moves another."""
    if origin == "demo":
        return "demo"
    bucket = int(hashlib.sha256(f"{seed}:{template_id}".encode()).hexdigest(), 16) % 10
    return "test" if bucket < 2 else "validation" if bucket == 2 else "train"


def load_templates() -> dict[str, dict]:
    registry = json.loads((HERE / "templates" / "registry.json").read_text(encoding="utf-8"))
    return {entry["fault_class"]: entry for entry in registry["templates"]}


def build_records() -> list[dict]:
    templates = load_templates()
    generator_sha = _sha256((HERE / "build_dataset.py").read_bytes())
    records = []
    for row in generator.build():
        template = templates[row["fault_class"]]
        variant = int(row["id"].rsplit("-", 1)[1])
        records.append({
            **row,
            "schema_version": SCHEMA_VERSION,
            "generator_sha256": generator_sha,
            "template_id": template["template_id"],
            "template_version": template["version"],
            "seed": f"{generator.SEED}:{row['fault_class']}:{variant}",
            "variant": variant,
            "split": assign_split(template["template_id"], template["origin"]),
        })
    return records


def artifacts() -> dict[str, str]:
    """Relative path -> exact content of every generated file."""
    records = build_records()
    problems = validator.validate(records)
    if problems:
        raise ValueError("\n".join(problems))
    base = generator.render(generator.build())
    research = generator.render(records)
    splits = {name: sum(r["split"] == name for r in records) for name in ("demo", "train", "validation", "test")}
    inputs = ["build_dataset.py", "schema/incident-v2.schema.json", "templates/registry.json"]
    manifest = {
        "dataset": "mskazemi/kubeintellect-synthetic-incidents",
        "status": "draft - nothing here has been uploaded",
        "synthetic": True,
        "license": "MIT",
        "source_hub_revision": HUB_REVISION,
        "generator_version": generator.GENERATOR_VERSION,
        "seed": generator.SEED,
        "schema_version": SCHEMA_VERSION,
        "split_seed": SPLIT_SEED,
        "split_rows": splits,
        "held_out_evaluation": "available" if splits["test"] else
            "none: every current template is shown by the Space; held-out evaluation needs new templates",
        "known_limitations": KNOWN_LIMITATIONS,
        "inputs_sha256": {name: _sha256((HERE / name).read_bytes()) for name in inputs},
        "files": {
            "data/incidents.jsonl": {"rows": len(records), "sha256": _sha256(base.encode())},
            "data/incidents-v2.jsonl": {"rows": len(records), "sha256": _sha256(research.encode())},
        },
    }
    return {
        "data/incidents.jsonl": base,
        "data/incidents-v2.jsonl": research,
        "manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify, do not write")
    parser.add_argument("--out", type=Path, default=HERE, help="directory to write or check")
    args = parser.parse_args(argv)
    try:
        built = artifacts()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    stale = []
    for name, text in built.items():
        path = args.out / name
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if stale:
        print(f"differs from a fresh build: {', '.join(stale)}", file=sys.stderr)
        return 1
    print(f"ok: {len(built)} artifacts {'match' if args.check else 'written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
