"""
config_cmd.py — `kq config` subcommand: show / set / reset values in ~/.kube-q/.env.

Subcommands:
  kq config show                  Print effective config with each value's source.
  kq config set KEY=VAL           Write KEY=VAL to ~/.kube-q/.env (creates file).
  kq config reset KEY             Remove KEY from ~/.kube-q/.env.
  kq config reset                 Wipe ~/.kube-q/.env entirely (asks for confirmation).

KEY may be the full env var (``KUBE_Q_URL``) or its config-field alias (``url``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from rich.table import Table

from kube_q.cli.renderer import console
from kube_q.core.config import (
    _ENV_MAP,
    CONFIG_DIR,
    PROFILES_DIR,
    Config,
    config_sources,
    load_config,
    validate_config,
    write_private,
)
from kube_q.invocation import as_invoked, command_name

ENV_FILE = CONFIG_DIR / ".env"

_PROFILE_TEMPLATE = """\
# kube-q profile — loaded after ~/.kube-q/.env, before ./.env.
# Uncomment and edit the keys you want to override for this profile.
#
# KUBE_Q_URL=http://prod-cluster.example.com:8000
# KUBE_Q_API_KEY=
# KUBE_Q_MODEL=kubeintellect-v2
# KUBE_Q_BACKEND=kube-q
# KUBE_Q_CONTEXT=prod
"""


# ── Helpers ───────────────────────────────────────────────────────────────────


def _normalize_key(raw: str) -> str | None:
    """Return the canonical ``KUBE_Q_*`` env var for a user-supplied key.

    Accepts either the env var (``KUBE_Q_URL``) or the field name (``url``).
    Returns None if the key is not recognised.
    """
    raw = raw.strip()
    if raw in _ENV_MAP:
        return raw
    upper = raw.upper()
    if upper in _ENV_MAP:
        return upper
    # Field-name alias
    for env_key, (field_name, _typ) in _ENV_MAP.items():
        if field_name == raw.lower():
            return env_key
    return None


def _read_env_file(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _write_env_file(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private(path, "\n".join(lines) + ("\n" if lines else ""))


def _set_key(path: Path, env_key: str, value: str) -> None:
    lines = [ln for ln in _read_env_file(path)
             if not ln.strip().startswith(f"{env_key}=")]
    lines.append(f"{env_key}={value}")
    _write_env_file(path, lines)


def _remove_key(path: Path, env_key: str) -> bool:
    """Remove ``env_key`` from *path*. Returns True if something was removed."""
    original = _read_env_file(path)
    filtered = [ln for ln in original if not ln.strip().startswith(f"{env_key}=")]
    if len(filtered) == len(original):
        return False
    _write_env_file(path, filtered)
    return True


# ── `kq config show` ──────────────────────────────────────────────────────────


def _value_source(env_key: str) -> str:
    """Report where the current value came from: shell env / file / profile / default.

    Read from the loader, which knows which layer won. Deriving it here by comparing the
    environment against `~/.kube-q/.env` — as this did until 2026-08-24 — cannot see a profile or
    a project-local `./.env` at all, so it reported both of those as "shell env" while the
    documented column claims to name them.
    """
    source = config_sources().get(env_key)
    if source:
        return source
    return "shell env" if env_key in os.environ else "default"


def _mask(env_key: str, value: object) -> str:
    if value is None:
        return ""
    s = str(value)
    if not s:
        return ""
    if "API_KEY" in env_key or "TOKEN" in env_key:
        # Show only last 4 chars
        tail = s[-4:] if len(s) > 4 else ""
        return f"***{tail}" if tail else "***"
    return s


def _print_errors(errors: list[str]) -> None:
    """Render config errors in full.

    `validate_config` builds each message in three parts on purpose — its docstring promises
    "the offending value, the matching env var (so the user knows what to edit), and what a
    valid value looks like" — and the last two live on lines 2 and 3. Both call sites here used
    to print `err.splitlines()[0]`, which kept the complaint and dropped the remedy: the user
    saw `Invalid URL: 'not-a-url' — must start with http://` and never saw
    `Fix: set KUBE_Q_URL in ~/.kube-q/.env`. `load_config(strict=True)` has always printed the
    whole message; these two are now consistent with it.
    """
    for err in errors:
        lines = err.splitlines()
        console.print(f"  [red]•[/red] {lines[0]}")
        for cont in lines[1:]:
            if cont.strip():
                console.print(f"    [dim]{cont.strip()}[/dim]")


def cmd_show() -> int:
    cfg = load_config(strict=False)

    table = Table(
        "Key", "Value", "Source",
        title=f"[bold cyan]kube-q config[/bold cyan]  [dim]({ENV_FILE})[/dim]",
        border_style="dim cyan",
    )

    for env_key, (field_name, _typ) in _ENV_MAP.items():
        current = getattr(cfg, field_name, None)
        table.add_row(
            env_key,
            _mask(env_key, current),
            _value_source(env_key),
        )

    console.print(table)

    errors = validate_config(cfg)
    if errors:
        console.print()
        console.print("[red bold]⚠ Invalid values detected:[/red bold]")
        _print_errors(errors)
        # Exit non-zero. Printing "⚠ Invalid values detected" and then reporting success is the
        # human-readable and the machine-readable answer disagreeing, and only one of them is
        # read by `kq config show || …` in an install script or a CI pre-flight. 2 is the code
        # `load_config(strict=True)` already uses for a configuration error, so a caller does
        # not have to learn a second one.
        return 2
    return 0


# ── `kq config set KEY=VAL` ───────────────────────────────────────────────────


def cmd_set(assignment: str) -> int:
    if "=" not in assignment:
        console.print(
            as_invoked(
                "[red]Usage:[/red] kq config set KEY=VALUE  "
                "[dim](example: kq config set url=https://kubeintellect.example.com)[/dim]"
            )
        )
        return 2
    raw_key, _, value = assignment.partition("=")
    env_key = _normalize_key(raw_key)
    if not env_key:
        console.print(
            f"[red]Unknown key:[/red] {raw_key!r}.  "
            "Run [yellow]{command_name()} config show[/yellow] for the list of valid keys."
        )
        return 2

    # Validate just the new value. We only block the write if the error
    # clearly relates to the field we're about to set — unrelated pre-existing
    # errors in the user's env shouldn't stop them from fixing things.
    os.environ[env_key] = value
    cfg = load_config(strict=False)
    field_name = _ENV_MAP[env_key][0]
    field_marker = f"Invalid {field_name}"
    url_marker = "Invalid URL"  # validate_config labels URL errors specially
    related = [
        e for e in validate_config(cfg)
        if field_marker in e or (field_name == "url" and url_marker in e)
    ]
    if related:
        console.print("[red]Refusing to write — value would be invalid:[/red]")
        _print_errors(related)
        return 2

    _set_key(ENV_FILE, env_key, value)
    console.print(
        f"[green]✓[/green] Set [bold]{env_key}[/bold]={_mask(env_key, value)}  "
        f"[dim]→ {ENV_FILE}[/dim]"
    )
    return 0


# ── `kq config reset [KEY]` ───────────────────────────────────────────────────


def cmd_reset(raw_key: str | None) -> int:
    if raw_key:
        env_key = _normalize_key(raw_key)
        if not env_key:
            console.print(
                f"[red]Unknown key:[/red] {raw_key!r}.  "
                "Run [yellow]{command_name()} config show[/yellow] for the list of valid keys."
            )
            return 2
        if _remove_key(ENV_FILE, env_key):
            console.print(
                f"[green]✓[/green] Removed [bold]{env_key}[/bold] from {ENV_FILE}"
            )
        else:
            console.print(
                f"[dim]{env_key} was not present in {ENV_FILE} — nothing to do.[/dim]"
            )
        return 0

    # Full reset
    if not ENV_FILE.exists():
        console.print(f"[dim]{ENV_FILE} does not exist — nothing to reset.[/dim]")
        return 0

    try:
        ENV_FILE.unlink()
    except OSError as exc:
        console.print(f"[red]Failed to delete {ENV_FILE}: {exc}[/red]")
        return 1
    console.print(f"[green]✓[/green] Deleted {ENV_FILE} — all keys reset to defaults.")
    return 0


# ── Entry point ───────────────────────────────────────────────────────────────


_HELP = """\
Usage:
  kq config show                  Print effective config with each value's source.
  kq config set KEY=VALUE         Write KEY=VALUE to ~/.kube-q/.env.
  kq config reset KEY             Remove KEY from ~/.kube-q/.env.
  kq config reset                 Delete ~/.kube-q/.env entirely.

  kq config profile list          List profiles in ~/.kube-q/profiles/.
  kq config profile new NAME      Create a new profile (~/.kube-q/profiles/NAME.env).
  kq config profile delete NAME   Delete ~/.kube-q/profiles/NAME.env.
  kq config profile show NAME     Print the contents of a profile.

KEY may be the full env var (KUBE_Q_URL) or its alias (url).
"""


# ── `kq config profile` subcommand ────────────────────────────────────────────


def _profile_path(name: str) -> Path:
    return PROFILES_DIR / f"{name}.env"


def cmd_profile_list() -> int:
    if not PROFILES_DIR.exists():
        console.print(f"[dim]{PROFILES_DIR} does not exist yet.[/dim]")
        console.print(
            as_invoked(
                "[dim]Create a profile with [yellow]kq config profile new <name>[/yellow].[/dim]"
            )
        )
        return 0
    profiles = sorted(p.stem for p in PROFILES_DIR.glob("*.env"))
    if not profiles:
        console.print(f"[dim]No profiles in {PROFILES_DIR}.[/dim]")
        return 0
    console.print(f"[bold cyan]Profiles[/bold cyan] [dim]({PROFILES_DIR})[/dim]")
    active = os.environ.get("KUBE_Q_PROFILE")
    for name in profiles:
        mark = "→ " if name == active else "  "
        console.print(f"  {mark}[bold]{name}[/bold]")
    if active:
        console.print(f"\n[dim]Active: KUBE_Q_PROFILE={active}[/dim]")
    return 0


def cmd_profile_new(name: str) -> int:
    if not name.replace("-", "").replace("_", "").isalnum():
        console.print(
            f"[red]Invalid profile name {name!r}[/red] — "
            "must contain only alphanumerics, '-', or '_'."
        )
        return 2
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    path = _profile_path(name)
    if path.exists():
        console.print(f"[yellow]Profile already exists:[/yellow] {path}")
        return 1
    write_private(path, _PROFILE_TEMPLATE)
    console.print(f"[green]✓[/green] Created [bold]{path}[/bold]")
    console.print(
        f"[dim]Use it with:[/dim]\n  [yellow]{command_name()} --profile {name}[/yellow]\n"
        f"  [yellow]KUBE_Q_PROFILE={name} {command_name()}[/yellow]"
    )
    return 0


def cmd_profile_delete(name: str) -> int:
    path = _profile_path(name)
    if not path.exists():
        console.print(f"[dim]{path} does not exist — nothing to do.[/dim]")
        return 0
    try:
        path.unlink()
    except OSError as exc:
        console.print(f"[red]Failed to delete {path}: {exc}[/red]")
        return 1
    console.print(f"[green]✓[/green] Deleted {path}")
    return 0


def cmd_profile_show(name: str) -> int:
    path = _profile_path(name)
    if not path.exists():
        console.print(f"[red]No such profile:[/red] {path}")
        return 1
    console.print(f"[dim]# {path}[/dim]")
    shown = []
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            line = f"{key}={_mask(key.strip().upper(), value.strip())}"
        shown.append(line)
    # markup=False: a value containing "[...]" is part of the file, not a style tag.
    console.print("\n".join(shown).rstrip(), markup=False)
    return 0


def _cmd_profile(argv: list[str]) -> int:
    if not argv:
        print(as_invoked(_HELP), file=sys.stderr)
        return 2
    sub = argv[0]
    if sub == "list" and len(argv) == 1:
        return cmd_profile_list()
    if sub == "new" and len(argv) == 2:
        return cmd_profile_new(argv[1])
    if sub in ("delete", "rm") and len(argv) == 2:
        return cmd_profile_delete(argv[1])
    if sub == "show" and len(argv) == 2:
        return cmd_profile_show(argv[1])
    print(as_invoked(_HELP), file=sys.stderr)
    return 2


def run(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(as_invoked(_HELP))
        return 0

    sub = argv[0]
    rest = argv[1:]

    if sub == "show":
        if rest:
            print(f"{command_name()} config show takes no arguments.", file=sys.stderr)
            return 2
        return cmd_show()

    if sub == "set":
        if len(rest) != 1:
            print(as_invoked(_HELP), file=sys.stderr)
            return 2
        return cmd_set(rest[0])

    if sub == "reset":
        if len(rest) > 1:
            print(as_invoked(_HELP), file=sys.stderr)
            return 2
        return cmd_reset(rest[0] if rest else None)

    if sub == "profile":
        return _cmd_profile(rest)

    print(
        f"{command_name()} config: unknown subcommand {sub!r}\n\n{as_invoked(_HELP)}",
        file=sys.stderr,
    )
    return 2


# Fallback when the module is exec'd directly (unused by the CLI, kept for devs).
if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))


__all__ = [
    "Config",  # re-exported for type hints in callers
    "cmd_reset",
    "cmd_set",
    "cmd_show",
    "run",
]
