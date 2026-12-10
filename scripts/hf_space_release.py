#!/usr/bin/env python3
"""Build and check a release candidate of the Hugging Face Space. Publishes nothing.

`prepare` reads the five Space files out of one commit of the public repository, checks them and
writes a deterministic payload and manifest. `verify` rechecks a candidate. `plan` shows what a
release would do. There is no real Hub transport in this file: `publish` and `rollback` accept an
object with `head`, `files` and `commit`, and only a fake one exists, in the tests.

Run with the tool environment of `deploy/huggingface-space-release/` (needs PyYAML).
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path
from typing import Protocol

import yaml

SOURCE_DIR = "deploy/huggingface-space"
PYTHON = "3.10"  # the lock's target: the documented Space default while the card names none
ALLOW = ("README.md", "app.py", "incidents.jsonl", "playground.py", "requirements.txt")
HUB_METADATA = frozenset({".gitattributes"})  # the Hub writes it; kept, never touched
TARGET = {"repo_type": "space", "repo_id": "mskazemi/kubeintellect", "revision": "main"}
PUBLIC_REMOTE = re.compile(r"(git@github\.com:|https://github\.com/)MSKazemi/kubeintellect(\.git)?/?")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
LOCK = Path(__file__).resolve().parents[1] / "deploy" / "huggingface-space-release" / "requirements.lock"
SECRETS = {
    "huggingface token": r"\bhf_[A-Za-z0-9]{20,}",
    "github token": r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    "api key": r"\bsk-[A-Za-z0-9_-]{20,}",
    "aws key": r"\bAKIA[0-9A-Z]{16}\b",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "bearer token": r"\bBearer [A-Za-z0-9._~+/-]{16,}",
    "credentials in a url": r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@",
    "retired server or key": r"api\.kubeintellect\.com|ki-ro-dev|KI_API_KEY",
}
APPROVAL_FIELDS = ("manifest_sha256", "source_sha", "expected_hub_head", "rollback_sha", "approver",
                   "approved_at", "gate_276_evidence", "gate_277_evidence")


class ReleaseError(Exception):
    """The release must stop. The message never carries file content."""


def _git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if done.returncode:
        raise ReleaseError(f"git {args[0]} failed")
    return done.stdout


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def extract(repo: Path, commit: str, *, allow_unmerged: bool = False) -> tuple[dict[str, bytes], bool]:
    """The exact blobs of the five files at ``commit``, and whether it is merged into public main."""
    if not FULL_SHA.fullmatch(commit):
        raise ReleaseError("the source must be a full 40-character commit SHA")
    if not PUBLIC_REMOTE.fullmatch(_git(repo, "remote", "get-url", "origin").decode().strip()):
        raise ReleaseError("origin is not the public repository")
    merged = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit,
                             "refs/remotes/origin/main"], capture_output=True).returncode == 0
    if not merged and not allow_unmerged:
        raise ReleaseError("the commit is not on origin/main")
    files: dict[str, bytes] = {}
    listing = _git(repo, "ls-tree", "-r", "-z", commit, "--", f"{SOURCE_DIR}/")
    for entry in filter(None, listing.split(b"\0")):
        meta, path = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        name = path.decode("utf-8").removeprefix(f"{SOURCE_DIR}/")
        if name not in ALLOW:
            raise ReleaseError(f"unexpected source file: {name!r}")
        if mode != "100644" or kind != "blob":
            raise ReleaseError(f"not a plain file: {name} (mode {mode})")
        data = _git(repo, "cat-file", "blob", oid)
        if data.startswith(b"version https://git-lfs.github.com/"):
            raise ReleaseError(f"LFS pointer instead of content: {name}")
        files[name] = data
    if missing := sorted(set(ALLOW) - set(files)):
        raise ReleaseError(f"missing source files: {missing}")
    return files, merged


def scan(files: dict[str, bytes]) -> list[str]:
    """Findings as ``path: category``. A file that cannot be read as text is itself a finding."""
    findings = []
    for name, data in sorted(files.items()):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(f"{name}: not UTF-8 text")
            continue
        findings += [f"{name}: {category}" for category, pattern in SECRETS.items() if re.search(pattern, text)]
    return findings


def _card(readme: str) -> tuple[dict, str]:
    parts = readme.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ReleaseError("README.md has no front matter")
    card = yaml.safe_load(parts[1])
    if not isinstance(card, dict):
        raise ReleaseError("README.md front matter is not a mapping")
    return card, parts[2]


def validate(files: dict[str, bytes]) -> dict:
    """Card, pins, syntax and synthetic-data rules. Returns what the manifest records."""
    try:
        card, body = _card(files["README.md"].decode("utf-8"))
        pins = [line.strip() for line in files["requirements.txt"].decode("utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
        if len(pins) != 1 or not re.fullmatch(r"gradio==\d+\.\d+\.\d+", pins[0]):
            raise ReleaseError("requirements.txt must hold exactly one pinned gradio line")
        version = pins[0].split("==")[1]
        if (card.get("sdk"), card.get("app_file"), str(card.get("sdk_version"))) != ("gradio", "app.py", version):
            raise ReleaseError("the card's sdk, app_file or sdk_version does not match")
        if card.get("models") or card.get("hf_oauth") or card.get("preload_from_hub"):
            raise ReleaseError("the card asks for models, OAuth or preloading")
        for name in ("app.py", "playground.py"):
            ast.parse(files[name], filename=name)
        rows = [json.loads(line) for line in files["incidents.jsonl"].decode("utf-8").splitlines() if line.strip()]
        if not rows:
            raise ReleaseError("incidents.jsonl is empty")
        labels = [(r["fault_class"], r["workload"], r["namespace"], r["id"].rsplit("-", 1)[1]) for r in rows]
        if len({r["id"] for r in rows}) != len(rows) or len(set(labels)) != len(rows):
            raise ReleaseError("incident ids or picker labels repeat")
        for row in rows:
            if row.get("synthetic") is not True:
                raise ReleaseError(f"{row['id']}: not marked synthetic")
            if row["proposed_fix"].get("requires_approval") is not True:
                raise ReleaseError(f"{row['id']}: fix does not require approval")
            for step in [*row["evidence"], *([row["verification"]] if "verification" in row else [])]:
                words = step.get("query", "").split()
                tool = step.get("tool", "kubectl" if words[:1] == ["kubectl"] else None)
                if tool not in ("kubectl", "promql", "logql"):
                    raise ReleaseError(f"{row['id']}: unknown evidence tool")
                if tool == "kubectl":
                    verb = words[1:3]
                    if words[:1] != ["kubectl"] or not (
                            verb[:1] == ["rollout"] and verb[1:] in (["status"], ["history"])
                            or verb == ["auth", "can-i"]
                            or verb[:1] and verb[0] in ("get", "describe", "logs", "top", "events")):
                        raise ReleaseError(f"{row['id']}: evidence is not read-only")
        if f"{len(rows)} synthetic incidents" not in body:
            raise ReleaseError("the card does not state the shipped incident count")
    except ReleaseError:
        raise
    except Exception as error:  # noqa: BLE001 - any malformed input stops the release
        raise ReleaseError(f"payload does not parse: {type(error).__name__}") from None
    return {"gradio": version, "incidents": len(rows)}


def check_lock(lock_text: str, gradio_version: str) -> None:
    """Every requirement exact and hashed, no index or VCS options, and the card's gradio."""
    entries = [e for e in re.split(r"\n(?=\S)", lock_text.replace(" \\\n", " ")) if e and not e.startswith("#")]
    if not entries:
        raise ReleaseError("the lock is empty")
    for entry in entries:
        line = entry.split("\n")[0]
        if line.startswith("-") or " @ " in line or not re.match(r"[A-Za-z0-9._-]+(\[[a-z,]+\])?==", line):
            raise ReleaseError(f"lock entry is not an exact release: {line[:40]!r}")
        if "--hash=sha256:" not in line:
            raise ReleaseError(f"lock entry has no hash: {line.split('==')[0]}")
    if not any(re.match(rf"gradio=={re.escape(gradio_version)}[ ;]", e) for e in entries):
        raise ReleaseError("the lock's gradio is not the card's gradio")


def archive(files: dict[str, bytes]) -> bytes:
    """An uncompressed tar with fixed metadata: same files, same bytes."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime, info.uid, info.gid = len(files[name]), 0o644, 0, 0, 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(files[name]))
    return out.getvalue()


def hashes(files: dict[str, bytes]) -> list[dict]:
    return [{"path": n, "size": len(files[n]), "sha256": sha256(files[n])} for n in sorted(files)]


def prepare(repo: Path, commit: str, out: Path, *, lock: Path = LOCK, allow_unmerged: bool = False) -> dict:
    files, merged = extract(repo, commit, allow_unmerged=allow_unmerged)
    if findings := scan(files):
        raise ReleaseError("secret scan failed: " + "; ".join(findings))
    facts = validate(files)
    lock_bytes = lock.read_bytes()
    check_lock(lock_bytes.decode("utf-8"), facts["gradio"])
    if out.exists() and any(out.iterdir()):
        raise ReleaseError("the output directory is not empty")
    (out / "payload").mkdir(parents=True)
    for name, data in files.items():
        (out / "payload" / name).write_bytes(data)
    payload = archive(files)
    (out / "payload.tar").write_bytes(payload)
    manifest = {"schema_version": 1, "source_repo": "MSKazemi/kubeintellect", "source_sha": commit,
                "release_eligible": merged, "target": TARGET, "files": hashes(files),
                "payload_tar_sha256": sha256(payload), "lock_sha256": sha256(lock_bytes), "lock_python": PYTHON, **facts}
    (out / "manifest.json").write_bytes(canonical(manifest) + b"\n")
    return manifest


def verify(candidate: Path) -> tuple[dict, dict[str, bytes], str]:
    """Rehash a candidate. Returns manifest, files and the manifest's digest."""
    try:
        raw = (candidate / "manifest.json").read_bytes()
        manifest = json.loads(raw)
        present = sorted(p.name for p in (candidate / "payload").iterdir())
        if present != sorted(ALLOW):
            raise ReleaseError("the payload does not hold exactly the five files")
        files = {n: (candidate / "payload" / n).read_bytes() for n in ALLOW}
        if hashes(files) != manifest["files"] or sha256(archive(files)) != manifest["payload_tar_sha256"] \
                or (candidate / "payload.tar").read_bytes() != archive(files):
            raise ReleaseError("the payload differs from the manifest")
        if manifest["target"] != TARGET:
            raise ReleaseError("wrong release target")
    except (OSError, KeyError, ValueError) as error:
        raise ReleaseError(f"unreadable candidate: {type(error).__name__}") from None
    if findings := scan(files):
        raise ReleaseError("secret scan failed: " + "; ".join(findings))
    validate(files)
    return manifest, files, sha256(raw.rstrip(b"\n"))


class Hub(Protocol):
    def head(self) -> str: ...
    def files(self, revision: str) -> dict[str, bytes]: ...
    def commit(self, additions: dict[str, bytes], deletions: list[str], parent: str, message: str) -> str: ...


def check_approval(approval: dict, manifest: dict, digest: str) -> None:
    if missing := [f for f in APPROVAL_FIELDS if not str(approval.get(f) or "").strip()]:
        raise ReleaseError(f"approval is missing: {missing}")
    if approval["manifest_sha256"] != digest or approval["source_sha"] != manifest["source_sha"]:
        raise ReleaseError("the approval is for a different candidate")
    for field in ("expected_hub_head", "rollback_sha"):
        if not FULL_SHA.fullmatch(approval[field]):
            raise ReleaseError(f"{field} must be a full SHA")
    try:
        if datetime.fromisoformat(approval["approved_at"]).utcoffset() is None:
            raise ValueError
    except ValueError:
        raise ReleaseError("approved_at must be an ISO time with a zone") from None


def _managed(files: dict[str, bytes]) -> dict[str, str]:
    if unknown := sorted(set(files) - set(ALLOW) - HUB_METADATA):
        raise ReleaseError(f"unexplained files on the Space: {unknown}")
    return {n: sha256(d) for n, d in files.items() if n in ALLOW}


def _commit_and_confirm(hub: Hub, wanted: dict[str, bytes], parent: str, message: str) -> str:
    """One atomic commit on the expected parent, then read it back. Never retries a write."""
    want = {n: sha256(d) for n, d in wanted.items()}
    try:
        revision = hub.commit(wanted, [], parent, message)
    except TimeoutError:
        head = hub.head()
        if head == parent:
            raise ReleaseError("the commit timed out and the Space did not move; nothing was retried") from None
        if _managed(hub.files(head)) != want:
            raise ReleaseError(f"uncertain result: the Space is at {head} with other content") from None
        revision = head
    if _managed(hub.files(revision)) != want:
        raise ReleaseError(f"published revision {revision} does not match the candidate: roll back")
    if hub.head() != revision:
        raise ReleaseError(f"the Space moved after revision {revision}: reconcile by hand")
    return revision


def publish(candidate: Path, hub: Hub, approval: dict) -> str:
    manifest, files, digest = verify(candidate)
    if not manifest["release_eligible"]:
        raise ReleaseError("the candidate was built from an unmerged commit")
    check_approval(approval, manifest, digest)
    parent = approval["expected_hub_head"]
    if hub.head() != parent:
        raise ReleaseError("the Space is not at the approved revision")
    current = _managed(hub.files(parent))
    _managed(hub.files(approval["rollback_sha"]))  # the rollback target must be readable and clean
    if current == {n: sha256(d) for n, d in files.items()}:
        return parent
    return _commit_and_confirm(hub, files, parent, f"release from GitHub {manifest['source_sha']}")


def rollback(hub: Hub, failed: str, previous: str, expected: dict[str, str]) -> str:
    """Restore the verified previous files with a new commit. History is not rewritten."""
    if hub.head() != failed:
        raise ReleaseError("the Space moved since the failed release: reconcile by hand")
    old = hub.files(previous)
    if _managed(old) != expected or set(expected) != set(ALLOW):
        raise ReleaseError("the rollback revision does not match its recorded hashes")
    return _commit_and_confirm(hub, {n: old[n] for n in ALLOW}, failed, f"roll back to {previous}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--repo", type=Path, default=Path("."))
    build.add_argument("--sha", required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--allow-unmerged", action="store_true", help="for review only; never publishable")
    for name in ("verify", "plan"):
        commands.add_parser(name).add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            manifest = prepare(args.repo, args.sha, args.out, allow_unmerged=args.allow_unmerged)
            digest = sha256(canonical(manifest))
        else:
            manifest, _, digest = verify(args.candidate)
    except (ReleaseError, OSError) as error:
        print(f"refused: {error if isinstance(error, ReleaseError) else type(error).__name__}", file=sys.stderr)
        return 1
    if args.command == "plan":
        print("DRY RUN: nothing is sent anywhere.")
        print(f"target   {TARGET['repo_type']} {TARGET['repo_id']}@{TARGET['revision']}")
        print(f"eligible {manifest['release_eligible']}")
        for item in manifest["files"]:
            print(f"upload   {item['path']:18} {item['size']:7}  {item['sha256']}")
        print(f"needs approval fields: {', '.join(APPROVAL_FIELDS)}")
    else:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    print(f"manifest_sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
