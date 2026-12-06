---
title: KubeIntellect
emoji: ☸️
colorFrom: indigo
colorTo: blue
sdk: gradio
sdk_version: 6.33.0
app_file: app.py
pinned: true
license: mit
short_description: Replay synthetic Kubernetes incidents from an AI SRE
models: []
datasets:
  - mskazemi/kubeintellect-synthetic-incidents
tags:
  - kubernetes
  - devops
  - sre
  - agents
  - langgraph
  - observability
  - aiops
  - multi-agent
---

# ☸️ KubeIntellect — Human-governed AI SRE for Kubernetes

[KubeIntellect](https://github.com/MSKazemi/kubeintellect) answers questions about a Kubernetes
cluster by querying **kubectl**, **Prometheus** (PromQL) and **Loki** (LogQL). Changes to the
cluster wait for your approval unless you turn on auto-approval, and role-based access control
limits what a key may do. **You host it yourself.**

## What this Space is

An **incident replay**. It walks through 26 synthetic incidents: 24 from the
[`kubeintellect-synthetic-incidents`](https://huggingface.co/datasets/mskazemi/kubeintellect-synthetic-incidents)
dataset and two hand-authored Space extensions (DNS policy mismatch and RBAC denied). Each shows
read-only evidence, a diagnosis and a proposed fix. The new cases also show their initial state
and a read-only verification step. The bundled extensions are not yet a claim about the Hub dataset.

The incidents are hand-templated. Nothing here runs against a cluster, asks a model or collects
what you type, and a replay is not a sample of the product's answers. For a recording of a real
`kq` session, see [kubeintellect.com/demo](https://kubeintellect.com/demo).

## Run it on your own cluster

You need Python 3.12 or later and an OpenAI or Azure OpenAI API key.

```bash
pip install kubeintellect
kubeintellect init      # setup wizard
kubeintellect serve     # API server on :8000
```

Then, in a second terminal:

```bash
kq -q "why is my api-server pod crashlooping?"
```

Container, Docker Compose and Helm instructions are in the
[quick start](https://github.com/MSKazemi/kubeintellect#quick-start).

## Links

- **Website** — <https://kubeintellect.com/>
- **Source** — <https://github.com/MSKazemi/kubeintellect>
- **PyPI** — [`kubeintellect`](https://pypi.org/project/kubeintellect/) · [`kube-q`](https://pypi.org/project/kube-q/)
- **Dataset** — [`kubeintellect-synthetic-incidents`](https://huggingface.co/datasets/mskazemi/kubeintellect-synthetic-incidents) (MIT)
- **Paper** — [*Journal of Grid Computing*, 10.1007/s10723-026-09837-6](https://doi.org/10.1007/s10723-026-09837-6)
  · [arXiv:2509.02449](https://arxiv.org/abs/2509.02449)

Created and maintained by **[Mohsen Seyedkazemi Ardebili](https://github.com/MSKazemi)**.

## Citation

```bibtex
@article{seyedkazemiardebili2026kubeintellect,
  title     = {KubeIntellect: A Modular LLM-Orchestrated Agent Framework for
               End-to-End Kubernetes Management},
  author    = {Seyedkazemi Ardebili, Mohsen and Bartolini, Andrea},
  journal   = {Journal of Grid Computing},
  publisher = {Springer},
  volume    = {24},
  number    = {3},
  year      = {2026},
  doi       = {10.1007/s10723-026-09837-6},
  issn      = {1572-9184}
}
```
