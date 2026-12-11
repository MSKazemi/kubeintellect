#!/usr/bin/env python3
# ─────────────────────────────────────────────────────────────────────────────
# check-snap-release.py — the Snap Store serves the kube-q version in the tree.
#
# WHY THIS EXISTS
#
# The `kubeintellect` snap is the `kq` client, and its version is taken from
# v4/packages/kube-q/pyproject.toml at build time (see snap/snapcraft.yaml).
# Publishing to the store is a manual `workflow_dispatch` in snap.yml, so a
# version bump can merge with every required check green while
# snapcraft.io keeps serving the previous release. Nothing noticed. See #212,
# and #66 / #56 for the same pattern on other surfaces.
#
# This is deliberately stdlib only, like the other check-*.py scripts: no
# virtualenv, no third-party HTTP client. Unlike them it needs the NETWORK,
# so it is not one of the gates `make setup` runs; it is `make check-snap`.
#
# WHAT IT CHECKS
#
#   1. The tree version can be read from kube-q's pyproject.toml.
#   2. Every architecture snapcraft.yaml builds (`platforms:`) has a release
#      on the `latest/stable` channel.
#   3. That release's version equals the tree version.
#   4. AN UNREACHABLE STORE IS A FAILURE, not a pass. A drift check that
#      shrugs at a timeout guards nothing on exactly the days it matters.
#      Likewise a store answer with no channels in it, or a snapcraft.yaml
#      with no platforms this script can see.
#
# It does NOT check edge/beta/candidate. Those are allowed to run ahead of
# the tree's last release; only stable is a promise to users.
# ─────────────────────────────────────────────────────────────────────────────
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SNAP_NAME = "kubeintellect"
TRACK = "latest"
RISK = "stable"
STORE_URL = f"https://api.snapcraft.io/v2/snaps/info/{SNAP_NAME}"
TIMEOUT_SECONDS = 20

# The same expression snapcraft.yaml's override-pull uses to set the version,
# so this script and the build can never read two different numbers.
VERSION_LINE = re.compile(r'^version = "(.*)"$', re.M)


def repo_root() -> Path:
    return Path(
        subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True, encoding="utf-8",
            check=True,
        ).stdout.strip()
    )


def tree_version(pyproject: str) -> str | None:
    """The first `version = "..."` line, exactly as the snap build reads it."""
    match = VERSION_LINE.search(pyproject)
    return match.group(1) if match else None


def snapcraft_architectures(snapcraft_yaml: str) -> list[str]:
    """The keys under the top-level `platforms:` block, in file order.

    Parsed by hand to stay stdlib only. The block is a mapping of bare
    architecture names (`amd64:`), indented under a `platforms:` line that
    starts at column 0; it ends at the next line that starts at column 0.
    """
    arches: list[str] = []
    in_block = False
    for line in snapcraft_yaml.splitlines():
        if not in_block:
            in_block = line.rstrip() == "platforms:"
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        match = re.match(r"^ {2}([A-Za-z0-9_-]+):", line)
        if match:
            arches.append(match.group(1))
    return arches


def stable_versions(store_answer: dict[str, Any]) -> dict[str, str]:
    """architecture -> version for every latest/stable entry in the channel map."""
    versions: dict[str, str] = {}
    channel_map = store_answer.get("channel-map")
    if not isinstance(channel_map, list):
        return versions
    for entry in channel_map:
        if not isinstance(entry, dict):
            continue
        channel = entry.get("channel")
        if not isinstance(channel, dict):
            continue
        if channel.get("track") == TRACK and channel.get("risk") == RISK:
            arch = channel.get("architecture")
            version = entry.get("version")
            if arch and version:
                versions[arch] = version
    return versions


def compare(tree: str, arches: list[str], store: dict[str, str]) -> list[str]:
    """Every way the store can disagree with the tree, as printable lines."""
    if not arches:
        return [
            (
                "snap/snapcraft.yaml has no `platforms:` this script can see — the block "
                "moved or changed shape. Fix snapcraft_architectures(), or the gate is "
                "passing while guarding nothing."
            )
        ]
    if not store:
        return [
            (
                f"the store answered, but lists no {TRACK}/{RISK} release for any "
                f"architecture of '{SNAP_NAME}'. Either nothing is released to stable, "
                "or the store's answer changed shape."
            )
        ]

    problems: list[str] = []
    for arch in arches:
        served = store.get(arch)
        if served is None:
            problems.append(f"{arch}: nothing on {TRACK}/{RISK} (the tree is at {tree})")
        elif served != tree:
            problems.append(f"{arch}: the store serves {served}, the tree is at {tree}")
    return problems


def fetch_store() -> Any:
    request = urllib.request.Request(  # noqa: S310 — fixed https URL
        STORE_URL,
        headers={"Snap-Device-Series": "16", "User-Agent": "kubeintellect-check-snap-release"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        data: Any = json.loads(response.read())
    return data


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Check that the Snap Store's stable channel serves the kube-q version in the tree."
    )
    parser.add_argument(
        "--store-json",
        type=Path,
        help="read the store's answer from this file instead of the network (for testing)",
    )
    args = parser.parse_args(argv)

    root = repo_root()
    pyproject_path = root / "v4" / "packages" / "kube-q" / "pyproject.toml"
    snapcraft_path = root / "snap" / "snapcraft.yaml"

    try:
        tree = tree_version(pyproject_path.read_text(encoding="utf-8"))
        arches = snapcraft_architectures(snapcraft_path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"snap release FAILED — cannot read the tree: {exc}")
        return 1
    if tree is None:
        print(f"snap release FAILED — no `version = \"...\"` line in {pyproject_path}")
        return 1

    try:
        if args.store_json is not None:
            answer = json.loads(args.store_json.read_text(encoding="utf-8"))
        else:
            answer = fetch_store()
        if not isinstance(answer, dict):
            raise TypeError("the store's answer is not a JSON object")
    except (OSError, urllib.error.URLError, ValueError, TypeError) as exc:
        # URLError covers HTTPError and timeouts; ValueError covers bad JSON;
        # TypeError covers JSON that parses but is not an object.
        print(
            f"snap release FAILED — could not read the store ({exc}).\n"
            "An unreachable store is not a pass: this check cannot say the store\n"
            "matches the tree if it never saw the store."
        )
        return 1

    problems = compare(tree, arches, stable_versions(answer))
    if problems:
        print(f"{len(problems)} snap release problem(s):\n")
        for line in problems:
            print(f"  {line}")
        print(
            f"\nThe '{SNAP_NAME}' snap on {TRACK}/{RISK} should be the kube-q version in"
            "\nv4/packages/kube-q/pyproject.toml. Publish with the Snap workflow"
            "\n(Actions → Snap → Run workflow, channel: stable). See #212."
        )
        return 1

    print(f"snap release OK — {TRACK}/{RISK} serves {tree} on {', '.join(arches)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
