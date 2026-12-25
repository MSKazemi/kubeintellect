"""The release tool refuses what it should. Temporary repositories and a fake Hub; no network."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("hf_space_release", ROOT / "scripts" / "hf_space_release.py")
assert _spec and _spec.loader
rel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rel)

SPACE = ROOT / rel.SOURCE_DIR
HEAD, OLD = "a" * 40, "b" * 40


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("release tooling must not open a connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def source() -> dict[str, bytes]:
    return {name: (SPACE / name).read_bytes() for name in rel.ALLOW}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                          check=True, capture_output=True, encoding="utf-8").stdout.strip()


def make_repo(tmp: Path, files: dict[str, bytes], *, origin="git@github.com:MSKazemi/kubeintellect.git",
              merged=True, extra=None) -> tuple[Path, str]:
    repo = tmp / "repo"
    folder = repo / rel.SOURCE_DIR
    folder.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "remote", "add", "origin", origin)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    if extra:
        extra(folder)
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-qm", "space")
    commit = git(repo, "rev-parse", "HEAD")
    if merged:
        git(repo, "update-ref", "refs/remotes/origin/main", commit)
    return repo, commit


def candidate(tmp: Path, files=None) -> Path:
    repo, commit = make_repo(tmp, files or source())
    out = tmp / "out"
    rel.prepare(repo, commit, out)
    return out


# ── extraction ───────────────────────────────────────────────────────────────

def test_the_payload_is_the_committed_bytes_not_the_working_tree(tmp_path):
    repo, commit = make_repo(tmp_path, source())
    (repo / rel.SOURCE_DIR / "app.py").write_text("print('uncommitted')\n", encoding="utf-8")
    files, merged = rel.extract(repo, commit)
    assert merged and files == source()


@pytest.mark.parametrize(("extra", "message"), [
    (lambda d: (d / ".env").write_text("X=1", encoding="utf-8"), "unexpected source file"),
    (lambda d: ((d / "sub").mkdir(), (d / "sub" / "a").write_text("x", encoding="utf-8")), "unexpected"),
    (lambda d: (d / "app.py").chmod(0o755), "not a plain file"),
    (lambda d: ((d / "app.py").unlink(), (d / "app.py").symlink_to("/etc/passwd")), "not a plain file"),
    (lambda d: (d / "playground.py").unlink(), "missing source files"),
    (lambda d: (d / "app.py").write_text("version https://git-lfs.github.com/spec/v1\n", encoding="utf-8"), "LFS"),
])
def test_a_source_tree_that_is_not_exactly_the_five_files_is_refused(tmp_path, extra, message):
    repo, commit = make_repo(tmp_path, source(), extra=extra)
    with pytest.raises(rel.ReleaseError, match=message):
        rel.extract(repo, commit)


@pytest.mark.parametrize("origin", ["git@github.com:MSKazemi/kubeintellect-private.git",
                                    "https://github.com/someone/kubeintellect.git"])
def test_only_the_public_repository_is_a_source(tmp_path, origin):
    repo, commit = make_repo(tmp_path, source(), origin=origin)
    with pytest.raises(rel.ReleaseError, match="not the public repository"):
        rel.extract(repo, commit)


def test_an_unmerged_or_abbreviated_commit_is_refused_and_never_publishable(tmp_path):
    repo, commit = make_repo(tmp_path, source(), merged=False)
    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "commit-tree", "-m", "o", "HEAD^{tree}"))
    with pytest.raises(rel.ReleaseError, match="not on origin/main"):
        rel.extract(repo, commit)
    with pytest.raises(rel.ReleaseError, match="40-character"):
        rel.extract(repo, commit[:12])
    manifest = rel.prepare(repo, commit, tmp_path / "out", allow_unmerged=True)
    assert manifest["release_eligible"] is False
    with pytest.raises(rel.ReleaseError, match="unmerged"):
        rel.publish(tmp_path / "out", FakeHub(), approval_for(tmp_path / "out"))


# ── determinism and tampering ────────────────────────────────────────────────

def test_two_builds_give_identical_bytes(tmp_path):
    repo, commit = make_repo(tmp_path, source())
    first, second = (rel.prepare(repo, commit, tmp_path / n) for n in ("one", "two"))
    assert first == second
    for name in ("manifest.json", "payload.tar"):
        assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()
    assert str(tmp_path) not in (tmp_path / "one" / "manifest.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("tamper", [
    lambda out: (out / "payload" / "app.py").write_bytes(b"x = 1\n"),
    lambda out: (out / "payload" / "extra.txt").write_bytes(b"x"),
    lambda out: (out / "payload.tar").write_bytes(b""),
])
def test_a_changed_candidate_fails_verification(tmp_path, tamper):
    out = candidate(tmp_path)
    tamper(out)
    with pytest.raises(rel.ReleaseError):
        rel.verify(out)


def test_a_manifest_that_misstates_a_file_fails_verification(tmp_path):
    out = candidate(tmp_path)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"][0]["sha256"] = "0" * 64
    (out / "manifest.json").write_bytes(rel.canonical(manifest))
    with pytest.raises(rel.ReleaseError, match="differs from the manifest"):
        rel.verify(out)


# ── secrets and data ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("canary", ["hf_" + "A" * 34, "ghp_" + "b" * 36, "sk-proj-" + "c" * 30, "AKIA" + "D" * 16,
                                    "-----BEGIN " + "RSA PRIVATE KEY-----", "https://user:pw@example.invalid/x",
                                    "api.kubeintellect.com"])
def test_a_planted_secret_stops_the_build_and_is_not_echoed(tmp_path, canary):
    files = source()
    files["incidents.jsonl"] += json.dumps({"note": canary}).encode() + b"\n"
    repo, commit = make_repo(tmp_path, files)
    with pytest.raises(rel.ReleaseError, match="incidents.jsonl") as refused:
        rel.prepare(repo, commit, tmp_path / "out")
    assert canary not in str(refused.value) and not (tmp_path / "out").exists()


def test_a_file_the_scanner_cannot_read_is_a_finding():
    assert rel.scan({"app.py": b"\xff\xfe"}) == ["app.py: not UTF-8 text"]


def row_edit(change):
    def apply(files):
        lines = files["incidents.jsonl"].decode().splitlines()
        row = json.loads(lines[0])
        change(row)
        files["incidents.jsonl"] = ("\n".join([json.dumps(row), *lines[1:]]) + "\n").encode()
    return apply


def replace(name, old, new):
    def apply(files):
        assert old.encode() in files[name]
        files[name] = files[name].replace(old.encode(), new.encode(), 1)
    return apply


@pytest.mark.parametrize("edit", [
    row_edit(lambda r: r.update(synthetic=False)),
    row_edit(lambda r: r["proposed_fix"].update(requires_approval=False)),
    row_edit(lambda r: r["evidence"][0].update(tool="kubectl", query="kubectl delete pod x")),
    replace("requirements.txt", "gradio==6.33.0", "gradio>=6"),
    replace("requirements.txt", "gradio==6.33.0", "gradio==6.33.0\n--extra-index-url https://example.invalid"),
    replace("README.md", "sdk_version: 6.33.0", "sdk_version: 6.32.0"),
    replace("README.md", "models: []", "models: [org/model]"),
    replace("README.md", "24 synthetic incidents", "25 synthetic incidents"),
    replace("app.py", "import html", "import ("),
    lambda files: files.update({"incidents.jsonl": b""}),
    lambda files: files.update({"incidents.jsonl": b"{not json\n"}),
])
def test_an_unsafe_or_inconsistent_payload_is_refused(edit):
    files = source()
    rel.validate(files)
    edit(files)
    with pytest.raises(rel.ReleaseError):
        rel.validate(files)


@pytest.mark.parametrize(("command", "allowed"), [("kubectl auth can-i list pods -n shop", True),
                                                  ("kubectl auth reconcile -f x.yaml", False),
                                                  ("kubectl rollout restart deployment/x", False),
                                                  ("kubectl exec x -- sh", False)])
def test_only_reading_commands_count_as_evidence(command, allowed):
    files = source()
    row_edit(lambda r: r["evidence"][0].update(tool="kubectl", query=command))(files)
    if allowed:
        rel.validate(files)
    else:
        with pytest.raises(rel.ReleaseError, match="read-only"):
            rel.validate(files)


# ── the lock ─────────────────────────────────────────────────────────────────

def test_the_committed_lock_is_exact_hashed_and_matches_the_card():
    rel.check_lock(rel.LOCK.read_text(encoding="utf-8"), rel.validate(source())["gradio"])


@pytest.mark.parametrize("lock", ["", "gradio==6.33.0\n", "gradio>=6 --hash=sha256:aa\n",
                                  "--extra-index-url https://example.invalid\n",
                                  "gradio @ git+https://example.invalid/g --hash=sha256:aa\n",
                                  "gradio==6.32.0 --hash=sha256:aa\n",
                                  "gradio==6.33.0 --hash=sha256:aa\nidna==1.0\n"])
def test_a_floating_unhashed_or_drifted_lock_is_refused(lock):
    with pytest.raises(rel.ReleaseError):
        rel.check_lock(lock, "6.33.0")


# ── publish and rollback against a fake Hub ──────────────────────────────────

class FakeHub:
    def __init__(self, current=None, previous=None, behaviour=""):
        previous = previous or {**source(), ".gitattributes": b"meta"}
        self.revisions = {OLD: previous, HEAD: current or {**previous, "app.py": b"print(1)\n"}}
        self.current, self.behaviour, self.writes = HEAD, behaviour, 0

    def head(self):
        return self.current

    def files(self, revision):
        return dict(self.revisions[revision])

    def commit(self, additions, deletions, parent, message):
        if self.behaviour == "concurrent":
            self.current = OLD
        if parent != self.current:
            raise rel.ReleaseError("parent commit is not the head")
        if self.behaviour == "timeout-lost":
            raise TimeoutError
        self.writes += 1
        new = hashlib.sha1(f"{parent}{self.writes}".encode()).hexdigest()
        stored = {**self.revisions[parent], **additions}
        if self.behaviour == "corrupts":
            stored["app.py"] = b"print('other')\n"
        self.revisions[new], self.current = stored, new
        if self.behaviour == "timeout-applied":
            raise TimeoutError
        return new


def approval_for(out: Path, **change) -> dict:
    manifest, _, digest = rel.verify(out)
    return {"manifest_sha256": digest, "source_sha": manifest["source_sha"], "expected_hub_head": HEAD,
            "rollback_sha": OLD, "approver": "test", "approved_at": "2026-01-01T00:00:00+00:00",
            "gate_276_evidence": "test", "gate_277_evidence": "test", **change}


def test_an_approved_release_is_one_commit_and_is_read_back(tmp_path):
    out, hub = candidate(tmp_path), FakeHub()
    revision = rel.publish(out, hub, approval_for(out))
    assert hub.writes == 1 and hub.head() == revision
    assert {n: hub.files(revision)[n] for n in rel.ALLOW} == source()
    assert hub.files(revision)[".gitattributes"] == b"meta"


@pytest.mark.parametrize("change", [{"manifest_sha256": "0" * 64}, {"source_sha": OLD}, {"approver": ""},
                                    {"gate_276_evidence": None}, {"approved_at": "yesterday"},
                                    {"approved_at": "2026-01-01T00:00:00"}, {"rollback_sha": "abc"},
                                    {"expected_hub_head": OLD}])
def test_a_missing_or_stale_approval_writes_nothing(tmp_path, change):
    out, hub = candidate(tmp_path), FakeHub()
    with pytest.raises(rel.ReleaseError):
        rel.publish(out, hub, approval_for(out, **change))
    assert hub.writes == 0


@pytest.mark.parametrize(("behaviour", "writes", "message"), [
    ("concurrent", 0, "parent commit"),
    ("timeout-lost", 0, "did not move"),
    ("corrupts", 1, "roll back"),
])
def test_a_concurrent_or_failed_write_stops_without_retrying(tmp_path, behaviour, writes, message):
    out, hub = candidate(tmp_path), FakeHub(behaviour=behaviour)
    with pytest.raises(rel.ReleaseError, match=message):
        rel.publish(out, hub, approval_for(out))
    assert hub.writes == writes


def test_a_timeout_after_the_write_is_resolved_by_reading_not_rewriting(tmp_path):
    out, hub = candidate(tmp_path), FakeHub(behaviour="timeout-applied")
    assert rel.publish(out, hub, approval_for(out)) == hub.head()
    assert hub.writes == 1


def test_unexplained_remote_files_block_the_release(tmp_path):
    out = candidate(tmp_path)
    hub = FakeHub(current={**source(), "model.bin": b"x"})
    with pytest.raises(rel.ReleaseError, match="unexplained"):
        rel.publish(out, hub, approval_for(out))
    assert hub.writes == 0


def test_rollback_restores_the_verified_files_with_a_new_commit():
    hub = FakeHub()
    expected = {n: rel.sha256(d) for n, d in source().items()}
    revision = rel.rollback(hub, HEAD, OLD, expected)
    assert revision not in (HEAD, OLD) and HEAD in hub.revisions
    assert {n: hub.files(revision)[n] for n in rel.ALLOW} == source()


@pytest.mark.parametrize(("failed", "previous_hash"), [(OLD, None), (HEAD, "0" * 64)])
def test_rollback_stops_if_the_space_moved_or_the_snapshot_differs(failed, previous_hash):
    hub = FakeHub()
    expected = {n: rel.sha256(d) for n, d in source().items()}
    if previous_hash:
        expected["app.py"] = previous_hash
    with pytest.raises(rel.ReleaseError, match="does not match" if previous_hash else "moved since"):
        rel.rollback(hub, failed, OLD, expected)
    assert hub.writes == 0


def test_the_command_line_cannot_publish():
    with pytest.raises(SystemExit):
        rel.main(["publish"])
