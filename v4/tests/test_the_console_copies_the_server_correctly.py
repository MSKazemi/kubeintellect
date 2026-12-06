"""The console repeats two server facts in TypeScript. If the server changes either, this fails."""

import re
from pathlib import Path

from app.autonomy import watchtower
from app.utils.redact import redact_secrets

LIB = (
    Path(__file__).resolve().parents[1]
    / "packages"
    / "kubeintellect-web"
    / "src"
    / "lib"
)


def test_a_repeat_detection_is_linked_using_the_watchtowers_own_cooldown():
    source = (LIB / "now.ts").read_text(encoding="utf-8")
    seconds = re.search(r"INVESTIGATION_COOLDOWN_SECONDS = (\d+)", source)
    assert seconds and float(seconds.group(1)) == watchtower._COOLDOWN_SECONDS


def test_the_console_knows_the_marker_for_a_removed_line():
    marker = redact_secrets("the pod needs a secret that is not there")
    assert f'"{marker}"' in (LIB / "text.ts").read_text(encoding="utf-8")
