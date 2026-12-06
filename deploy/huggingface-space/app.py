"""KubeIntellect — Hugging Face Space.

Replays synthetic Kubernetes incidents: a question, the read-only evidence, a diagnosis and
the change that would wait for approval. It calls no server and no model, and holds no key.
KubeIntellect itself is self-hosted; the footer says how to run it.
"""

from __future__ import annotations

import html

import gradio as gr

import playground  # the bundled synthetic incidents

try:  # provided by the ZeroGPU runtime; absent when running locally
    import spaces
except ImportError:
    spaces = None

if spaces is not None:
    # This app holds no model and needs no GPU. But a Gradio Space on the free tier is pinned
    # to ZeroGPU hardware, whose startup check aborts with "No @spaces.GPU function detected"
    # unless at least one decorated function exists. This probe exists solely to satisfy that
    # check; nothing calls it, so no GPU is ever allocated.
    @spaces.GPU(duration=1)
    def _zerogpu_startup_probe() -> str:
        return "ok"


# Loaded once at boot. A missing or empty dataset is shown on the page as what it is.
try:
    _REPLAY_ROWS, _REPLAY_ERROR = playground.load_incidents(), ""
except (OSError, ValueError) as exc:
    _REPLAY_ROWS, _REPLAY_ERROR = [], f"{type(exc).__name__}: {exc}"


def replay_view(incident_id: str) -> str:
    """Markdown replay of one bundled synthetic incident (no network, no model)."""
    return playground.replay(incident_id)


# ── UI ────────────────────────────────────────────────────────────────────────

LOGO = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="52" height="52"
     role="img" aria-label="KubeIntellect">
  <defs>
    <linearGradient id="kiG" x1="30" y1="30" x2="226" y2="226" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#4f46e5"/><stop offset="100%" stop-color="#06b6d4"/>
    </linearGradient>
  </defs>
  <rect width="256" height="256" rx="58" fill="#0b1020"/>
  <rect x="1" y="1" width="254" height="254" rx="57" fill="none" stroke="#1e2642" stroke-width="1.5"/>
  <path d="M 53,96 L 86,128 L 53,160" fill="none" stroke="url(#kiG)" stroke-width="14"
        stroke-linecap="round" stroke-linejoin="round"/>
  <text x="104" y="170" font-family="'JetBrains Mono','SF Mono',monospace"
        font-weight="700" font-size="112" fill="url(#kiG)">ki</text>
  <rect x="214" y="141" width="18" height="30" rx="2" fill="url(#kiG)"/>
</svg>
"""

HEADER = f"""
<div class="ki-header">
  <div class="ki-brand">{LOGO}
    <div>
      <h1>KubeIntellect</h1>
      <p>Human-governed AI SRE for Kubernetes — replay <strong>synthetic incidents</strong>
         here, run it on your own cluster.</p>
    </div>
  </div>
  <div class="ki-links">
    <a href="https://kubeintellect.com/demo" target="_blank" rel="noopener">Recorded demo</a>
    <a href="https://github.com/MSKazemi/kubeintellect" target="_blank" rel="noopener">GitHub</a>
    <a href="https://pypi.org/project/kubeintellect/" target="_blank" rel="noopener">PyPI</a>
    <a href="https://doi.org/10.1007/s10723-026-09837-6" target="_blank" rel="noopener">Paper</a>
  </div>
</div>
"""

INTRO = (
    "Pick an incident. Each one is **synthetic**: the original cases come from the "
    "[incident dataset](https://huggingface.co/datasets/mskazemi/kubeintellect-synthetic-incidents), "
    "with additional hand-written DNS and RBAC examples bundled here. "
    "Nothing here runs against a cluster or asks a model. "
    "The first replay is already open; use the Incident picker to try DNS or RBAC."
)

FOOTER = """
<div class="ki-footer">
  <p><strong>Ask about your own cluster.</strong> KubeIntellect is self-hosted:</p>
  <p><code>pip install kubeintellect</code> · <code>kubeintellect init</code> ·
     <code>kubeintellect serve</code>, then <code>kq</code> in a second terminal.</p>
  <p><a href="https://github.com/MSKazemi/kubeintellect#quick-start" target="_blank"
        rel="noopener">Quick start / installation</a> ·
     <a href="https://github.com/MSKazemi/kubeintellect" target="_blank" rel="noopener">Source</a> ·
     <a href="https://github.com/MSKazemi/kubeintellect/tree/main/v4/docs" target="_blank"
        rel="noopener">Documentation</a> ·
     <a href="https://doi.org/10.1007/s10723-026-09837-6" target="_blank" rel="noopener">Paper</a> · built by
     <a href="https://github.com/MSKazemi" target="_blank" rel="noopener">Mohsen Seyedkazemi Ardebili</a></p>
</div>
"""

CSS = """
.gradio-container { max-width: 900px !important; margin: 0 auto !important; }
footer { display: none !important; }

.ki-header { text-align: center; padding: 4px 0 2px; }
.ki-brand { display: flex; align-items: center; justify-content: center; gap: 14px; }
.ki-brand h1 { font-size: 1.9rem; line-height: 1.1; margin: 0; letter-spacing: -0.02em; }
.ki-brand p { margin: 3px 0 0; font-size: 0.93rem; opacity: 0.85; text-align: left; }
.ki-links { margin-top: 10px; display: flex; gap: 8px; justify-content: center; flex-wrap: wrap; }
.ki-links a {
  font-size: 0.82rem; text-decoration: none; padding: 3px 11px; border-radius: 999px;
  border: 1px solid rgba(128,128,128,0.32); opacity: 0.92;
}
.ki-links a:hover { border-color: #4f46e5; opacity: 1; }

.ki-footer { margin-top: 14px; font-size: 0.82rem; opacity: 0.78; line-height: 1.5; }
.ki-footer p { margin: 0 0 6px; }
@media (max-width: 480px) {
  .ki-brand { align-items: flex-start; gap: 8px; }
  .ki-brand h1 { font-size: 1.5rem; }
  .ki-brand svg { flex-shrink: 0; width: 40px; height: 40px; }
  .ki-links a { display: inline-flex; align-items: center; min-height: 44px; }
  .ki-footer code { overflow-wrap: anywhere; }
}
"""

with gr.Blocks(title="KubeIntellect — AI SRE for Kubernetes", fill_height=False) as demo:
    gr.HTML(HEADER)
    gr.Markdown(INTRO)
    if _REPLAY_ERROR:
        gr.Markdown(f"**Replay unavailable:** {html.escape(_REPLAY_ERROR)}")
    else:
        _choices = playground.choices(_REPLAY_ROWS)
        picker = gr.Dropdown(_choices, value=_choices[0][1], label="Incident", interactive=True)
        replay_out = gr.Markdown(playground.render_replay(_REPLAY_ROWS[0]), sanitize_html=True)
        picker.change(replay_view, picker, replay_out, queue=False)
    gr.HTML(FOOTER)


if __name__ == "__main__":
    # Gradio 6 moved `theme` and `css` from the Blocks constructor to launch().
    demo.queue(default_concurrency_limit=6).launch(
        theme=gr.themes.Soft(primary_hue="indigo", secondary_hue="cyan"),
        css=CSS,
    )
