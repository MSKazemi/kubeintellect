#!/usr/bin/env python3
"""Start a candidate's real Gradio app and drive it in a browser. Loopback only.

usage: smoke.py PAYLOAD_DIR APP_PYTHON

APP_PYTHON is an interpreter with requirements.lock installed; this script runs in the tool
environment. Run it inside `unshare -rn` so that the host itself refuses every outside address.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

SHIM = """import functools
def GPU(*a, **k):
    def wrap(f):
        @functools.wraps(f)
        def probe(*x, **y):
            open(PROBE_LOG, 'a').write('probe invoked\\n')
            return f(*x, **y)
        return probe
    return wrap
"""


def main(payload: Path, app_python: str) -> int:
    rows = [json.loads(x) for x in (payload / "incidents.jsonl").read_text(encoding="utf-8").splitlines() if x]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as scratch:
        probe_log = Path(scratch) / "probe.log"
        results = {}
        for shim in (False, True):  # without and with the hosting-only `spaces` module
            extra = Path(scratch) / f"shim-{shim}"
            extra.mkdir()
            if shim:
                (extra / "spaces.py").write_text(f"PROBE_LOG = {str(probe_log)!r}\n{SHIM}", encoding="utf-8")
            env = {"PATH": os.environ["PATH"], "HOME": scratch, "PYTHONPATH": str(extra),
                   "PYTHONDONTWRITEBYTECODE": "1", "GRADIO_SERVER_NAME": "127.0.0.1",
                   "GRADIO_SERVER_PORT": str(port), "GRADIO_ANALYTICS_ENABLED": "False",
                   "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_OFFLINE": "1"}
            url = f"http://127.0.0.1:{port}/"
            started = time.monotonic()
            with open(Path(scratch) / "server.log", "w", encoding="utf-8") as log:
                server = subprocess.Popen([app_python, "app.py"], cwd=payload, env=env, stdout=log, stderr=log)
                try:
                    for _ in range(120):
                        try:
                            urllib.request.urlopen(url, timeout=2)
                            break
                        except OSError:
                            if server.poll() is not None:
                                break
                            time.sleep(0.5)
                    else:
                        failures.append("server did not start")
                    if server.poll() is not None:
                        failures.append("server exited: " + (Path(scratch) / "server.log").read_text(
                            encoding="utf-8")[-600:])
                    else:
                        results[f"start_seconds_shim_{shim}"] = round(time.monotonic() - started, 1)
                        drive(url, rows, failures, results, full=not shim)
                finally:
                    server.terminate()
                    server.wait(timeout=20)
        if probe_log.exists():
            failures.append("the ZeroGPU probe was invoked")
    print(json.dumps({"results": results, "failures": failures}, indent=2))
    return 1 if failures else 0


def drive(url: str, rows: list[dict], failures: list[str], results: dict, *, full: bool) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in ((375, 667), (1280, 800)) if full else ((1280, 800),):
            page = browser.new_page(viewport={"width": width, "height": height})
            outside, errors = [], []

            def guard(route):
                if route.request.url.startswith((url, "data:", "blob:")):
                    route.continue_()
                else:
                    outside.append(route.request.url.split("?")[0])
                    route.abort()

            page.route("**/*", guard)
            page.on("pageerror", lambda e: errors.append(str(e)[:100]))
            page.goto(url)
            page.get_by_text("Evidence gathered").wait_for(timeout=30000)
            if "SYNTHETIC REPLAY" not in page.locator("main").inner_text():
                failures.append(f"{width}: no synthetic banner")
            shown = 0
            for row in (rows[1:] + rows[:1]) if full else rows[1:2]:
                label = f"{row['fault_class']} · {row['workload']}/{row['namespace']} · #{row['id'].rsplit('-', 1)[1]}"
                want = [x for e in row["evidence"] for x in (e["query"], e["output"])]
                want.append(row["proposed_fix"]["command"])
                if "verification" in row:
                    want.append(row["verification"]["query"])
                page.get_by_label("Incident").first.click()
                page.get_by_role("option", name=label, exact=True).click()
                try:
                    page.wait_for_function(
                        "w => JSON.stringify([...document.querySelectorAll('pre code')]"
                        ".map(e => e.textContent.replace(/\\n$/, ''))) === w",
                        arg=json.dumps(want, ensure_ascii=False, separators=(",", ":")), timeout=10000)
                    shown += 1
                except Exception:  # noqa: BLE001 - recorded as a failed incident
                    failures.append(f"{width}: {row['id']} does not match its record")
            scroll = page.evaluate("document.documentElement.scrollWidth")
            results[f"width_{width}"] = {"incidents_matched": shown, "scroll_width": scroll}
            if scroll > width:
                failures.append(f"{width}: page is {scroll}px wide")
            if outside:
                failures.append(f"{width}: browser tried to reach {sorted(set(outside))[:3]}")
            if errors:
                failures.append(f"{width}: page errors {errors[:2]}")
            page.close()
        browser.close()


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve(), sys.argv[2]))
