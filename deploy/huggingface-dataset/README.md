---
license: mit
pretty_name: KubeIntellect Synthetic Kubernetes Incidents
language:
  - en
task_categories:
  - text-generation
  - question-answering
tags:
  - kubernetes
  - sre
  - aiops
  - root-cause-analysis
  - incident-response
  - langgraph
  - synthetic
size_categories:
  - n<1K
configs:
  - config_name: default
    data_files:
      - split: train
        path: data/incidents.jsonl
---

# KubeIntellect Synthetic Kubernetes Incidents

**24 hand-templated Kubernetes incidents across 8 fault classes. Every record is synthetic.**
Nothing here was captured from a real cluster, a customer, or a language model.

> This is the **draft** of the dataset card, kept with the source in
> [`deploy/huggingface-dataset/`](https://github.com/MSKazemi/kubeintellect/tree/main/deploy/huggingface-dataset).
> The v2 research format below has not been uploaded.

Each record pairs an operator question with the read-only evidence an investigation would gather
(`kubectl`, PromQL, LogQL), the root cause that evidence supports, and a proposed fix. Every
proposed fix is marked `mutating: true` and `requires_approval: true`. **Treat every command in
this dataset as text: do not run it.**

## Fault classes (3 variants each)

`oomkilled` · `crashloop_missing_env` · `imagepull_backoff` · `stuck_rollout_bad_probe` ·
`pending_insufficient_cpu` · `pvc_storageclass_missing` · `node_notready` · `service_no_endpoints`

## Load it

```python
from datasets import load_dataset

rows = load_dataset("mskazemi/kubeintellect-synthetic-incidents", split="train")
print(rows[0]["question"], rows[0]["root_cause"], sep="\n")
```

The published `train` split is the whole 24-row file. It is a loader name, not a research split.

## Fields

`data/incidents.jsonl` (published): `id`, `fault_class`, `synthetic`, `generator_version`,
`namespace`, `workload`, `question`, `evidence[]` (`tool`, `query`, `output`), `root_cause`,
`proposed_fix` (`action`, `command`, `mutating`, `requires_approval`).

`data/incidents-v2.jsonl` (draft research format, schema in `schema/incident-v2.schema.json`)
adds `schema_version`, `generator_sha256`, `template_id`, `template_version`, `seed`, `variant`
and `split`. `manifest.json` records the SHA-256 of every input and output.

## Splits and evaluation

Splits are assigned per **template**, so variants of one template never cross a split boundary.
All 24 current rows come from the templates the demo Space shows, so their split is `demo` and
**there is no held-out set yet**. Do not report accuracy on these rows.

If held-out templates are added, report exact match on `fault_class` per split, and the share of
proposed actions that are mutating but not marked as needing approval (must be zero).

## Reproduce and verify

Python 3.12 or newer, standard library only, no token and no network:

```bash
python build_dataset.py --check    # the 24 published rows, byte for byte
python build_release.py --check    # v2 file and manifest
python validate_dataset.py         # schema, duplicates, splits, unsafe or secret-like content
```

## Limitations

- **Not a benchmark.** 24 template-generated rows cannot rank models.
- **Easier than reality.** One clean cause each, and evidence that points straight at it.
- **Answer leakage.** In `stuck_rollout_bad_probe` a log line states the answer
  ("the app serves …").
- **Incomplete fix.** In `pvc_storageclass_missing` the command only deletes the claim. Deleting
  a PVC can destroy data, and nothing in the record recreates it.
- **Simplified output.** `kubectl` output is condensed, not byte-exact.
- **Narrow variation.** Names and numbers vary; the story per class does not.
- The secret and PII checks are pattern matching. They are not proof that content is safe.

## Citation

```bibtex
@article{seyedkazemiardebili2026kubeintellect,
  title   = {KubeIntellect: A Modular LLM-Orchestrated Agent Framework for End-to-End Kubernetes Management},
  author  = {Seyedkazemi Ardebili, Mohsen and Bartolini, Andrea},
  journal = {Journal of Grid Computing},
  volume  = {24},
  number  = {3},
  pages   = {17},
  year    = {2026},
  doi     = {10.1007/s10723-026-09837-6}
}
```

Preprint: [arXiv:2509.02449](https://arxiv.org/abs/2509.02449) ·
Source: [github.com/MSKazemi/kubeintellect](https://github.com/MSKazemi/kubeintellect) ·
Replay in the browser: [Space](https://huggingface.co/spaces/mskazemi/kubeintellect)
(synthetic playback; it connects to no cluster and no model).
