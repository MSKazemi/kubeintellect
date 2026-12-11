"""Gate: the Snap Store's stable channel serves the kube-q version in the tree.

Exercises scripts/check-snap-release.py, the check added for #212: publishing
is a manual workflow_dispatch, so a version bump could merge green while
snapcraft.io kept serving the previous release.

No test here touches the network. The store's answer is passed in as data,
either to the pure functions or through --store-json. The red cases carry the
weight: a drift check that can only pass is worth nothing, and the specific
ways this one could rot (an unreachable store, an empty channel map, a
snapcraft.yaml whose platforms it can no longer see) each have a test.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _REPO_ROOT / "scripts" / "check-snap-release.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_snap_release", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _entry(arch: str, version: str, track: str = "latest", risk: str = "stable") -> dict:
    return {
        "channel": {"architecture": arch, "name": risk, "risk": risk, "track": track},
        "version": version,
    }


def _answer(*entries: dict) -> dict:
    return {"name": "kubeintellect", "channel-map": list(entries)}


# ── reading the tree ──────────────────────────────────────────────────────────


def test_the_real_tree_has_a_version_and_two_platforms():
    """The live files, so a reshaped pyproject or snapcraft.yaml fails here first."""
    checker = _load_checker()
    pyproject = (_REPO_ROOT / "v4" / "packages" / "kube-q" / "pyproject.toml").read_text(encoding="utf-8")
    snapcraft = (_REPO_ROOT / "snap" / "snapcraft.yaml").read_text(encoding="utf-8")

    assert checker.tree_version(pyproject)
    assert checker.snapcraft_architectures(snapcraft) == ["amd64", "arm64"]


def test_tree_version_reads_the_first_version_line_only():
    checker = _load_checker()
    text = '[project]\nname = "kube-q"\nversion = "1.7.0"\n\n[tool.x]\nversion = "9.9.9"\n'
    assert checker.tree_version(text) == "1.7.0"


def test_tree_version_is_none_without_a_version_line():
    checker = _load_checker()
    assert checker.tree_version('[project]\nname = "kube-q"\n') is None


def test_platforms_block_ends_at_the_next_top_level_key():
    checker = _load_checker()
    yaml = "name: x\nplatforms:\n  amd64:\n\n  # a comment\n  arm64:\nplugs:\n  dot-kube:\n"
    assert checker.snapcraft_architectures(yaml) == ["amd64", "arm64"]




# ── reading the store ─────────────────────────────────────────────────────────


def test_only_latest_stable_entries_count():
    checker = _load_checker()
    answer = _answer(
        _entry("amd64", "1.7.0"),
        _entry("amd64", "1.8.0", risk="edge"),
        _entry("arm64", "1.5.0", track="1.x"),
    )
    assert checker.stable_versions(answer) == {"amd64": "1.7.0"}


# ── comparing ────────────────────────────────────────────────────────────────


def test_matching_store_passes():
    checker = _load_checker()
    store = {"amd64": "1.7.0", "arm64": "1.7.0"}
    assert checker.compare("1.7.0", ["amd64", "arm64"], store) == []


def test_drift_is_reported_per_architecture():
    checker = _load_checker()
    problems = checker.compare("1.7.0", ["amd64", "arm64"], {"amd64": "1.6.0", "arm64": "1.7.0"})
    assert len(problems) == 1
    assert "amd64" in problems[0]
    assert "1.6.0" in problems[0] and "1.7.0" in problems[0]


def test_an_architecture_missing_from_stable_is_reported():
    checker = _load_checker()
    problems = checker.compare("1.7.0", ["amd64", "arm64"], {"amd64": "1.7.0"})
    assert len(problems) == 1
    assert problems[0].startswith("arm64: nothing on latest/stable")


def test_an_empty_channel_map_is_a_failure_not_a_pass():
    checker = _load_checker()
    problems = checker.compare("1.7.0", ["amd64", "arm64"], {})
    assert len(problems) == 1
    assert "lists no latest/stable release" in problems[0]


def test_no_visible_platforms_is_a_failure_not_a_pass():
    checker = _load_checker()
    problems = checker.compare("1.7.0", [], {"amd64": "1.7.0"})
    assert len(problems) == 1
    assert "no `platforms:`" in problems[0]




# ── end to end through main(), still offline ─────────────────────────────────


def _tree_version() -> str:
    checker = _load_checker()
    pyproject = (_REPO_ROOT / "v4" / "packages" / "kube-q" / "pyproject.toml").read_text(encoding="utf-8")
    version = checker.tree_version(pyproject)
    assert version
    return version


def test_main_passes_when_the_store_matches(tmp_path, capsys):
    checker = _load_checker()
    version = _tree_version()
    store = tmp_path / "store.json"
    store.write_text(
        json.dumps(_answer(_entry("amd64", version), _entry("arm64", version))), encoding="utf-8"
    )

    assert checker.main(["--store-json", str(store)]) == 0
    assert "snap release OK" in capsys.readouterr().out


def test_main_fails_on_drift(tmp_path, capsys):
    checker = _load_checker()
    version = _tree_version()
    store = tmp_path / "store.json"
    store.write_text(
        json.dumps(_answer(_entry("amd64", "0.0.1"), _entry("arm64", version))), encoding="utf-8"
    )

    assert checker.main(["--store-json", str(store)]) == 1
    assert "amd64: the store serves 0.0.1" in capsys.readouterr().out


def test_main_fails_when_the_store_cannot_be_read(tmp_path, capsys):
    checker = _load_checker()
    assert checker.main(["--store-json", str(tmp_path / "missing.json")]) == 1
    assert "An unreachable store is not a pass" in capsys.readouterr().out


def test_main_fails_on_a_garbled_store_answer(tmp_path, capsys):
    checker = _load_checker()
    store = tmp_path / "store.json"
    store.write_text("<html>rate limited</html>", encoding="utf-8")
    assert checker.main(["--store-json", str(store)]) == 1
    assert "could not read the store" in capsys.readouterr().out


def test_main_fails_when_the_network_is_down(monkeypatch, capsys):
    checker = _load_checker()

    def unreachable(*_args, **_kwargs):
        raise checker.urllib.error.URLError("no route to host")

    monkeypatch.setattr(checker.urllib.request, "urlopen", unreachable)
    assert checker.main([]) == 1
    assert "no route to host" in capsys.readouterr().out


@pytest.mark.parametrize("payload", ["[]", '"a string"', "42"])
def test_main_fails_when_the_store_answer_is_not_an_object(monkeypatch, capsys, payload):
    checker = _load_checker()

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return payload.encode("utf-8")

    monkeypatch.setattr(checker.urllib.request, "urlopen", lambda *_a, **_k: _Response())
    assert checker.main([]) == 1
    assert "not a JSON object" in capsys.readouterr().out




@pytest.mark.parametrize(
    "answer",
    [
        {"channel-map": None},
        {"channel-map": "not a list"},
        {"channel-map": [None, 42, {"channel": None, "version": "1.0.0"}]},
    ],
)
def test_main_fails_cleanly_on_a_malformed_channel_map(monkeypatch, capsys, answer):
    checker = _load_checker()
    monkeypatch.setattr(checker, "fetch_store", lambda: answer)
    assert checker.main([]) == 1
    assert "lists no latest/stable release" in capsys.readouterr().out
