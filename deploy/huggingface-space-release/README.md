# Releasing the Hugging Face Space (#281)

`deploy/huggingface-space/` on public `main` is the only source of
[`mskazemi/kubeintellect`](https://huggingface.co/spaces/mskazemi/kubeintellect). This folder
prepares and checks a release. **Nothing here can publish**: there is no Hub client and no token.

## Gates for a real release

- #276: the live Space audit, including that it holds no secret or variable.
- #277: the replay fits a 375px screen with the intended incidents. `smoke.py` fails until it does.
- A person approves, using [`APPROVAL.md`](APPROVAL.md).

## Prepare and check (no credentials)

Run from a clean checkout of the public repository. Keep outputs outside the checkout.

```bash
uv venv -p 3.10 "$OUT/tools" && uv pip install -p "$OUT/tools/bin/python" --require-hashes -r deploy/huggingface-space-release/requirements-tools.lock
uv venv -p 3.10 "$OUT/app" && uv pip install -p "$OUT/app/bin/python" --require-hashes -r deploy/huggingface-space-release/requirements.lock
"$OUT/tools/bin/playwright" install chromium

"$OUT/tools/bin/python" -m pytest deploy/huggingface-space-release/tests -q
"$OUT/tools/bin/python" scripts/hf_space_release.py prepare --sha "$(git rev-parse origin/main)" --out "$OUT/candidate"
unshare -rn sh -c "ip link set lo up; exec '$OUT/tools/bin/python' deploy/huggingface-space-release/smoke.py '$OUT/candidate/payload' '$OUT/app/bin/python'"
"$OUT/tools/bin/python" scripts/hf_space_release.py plan "$OUT/candidate"
```

Also run `cd v4 && uv run python -m pytest tests/test_the_space_needs_no_server.py -q`.
`unshare -rn` needs unprivileged user namespaces; without them the browser guard still applies,
but the server process is not isolated, so do not claim an offline test.

`--allow-unmerged` builds a candidate from a branch for review. It is marked ineligible and
`publish` refuses it.

## Dependencies

`requirements.lock` pins and hashes everything under the card's Gradio version for Python 3.10,
the documented Space default while the card names none. Regenerate with the command in its
header, then rerun the smoke test.

**Limit:** the Space installs from the payload's one-line `requirements.txt`, not from this
lock, and its base image and `spaces` package are the platform's. A release is therefore
reproducible in its five files, **not** in its running environment. Putting the lock in the
payload would change the allow-list and needs a reviewed change.

## The ZeroGPU probe

`app.py` declares one `@spaces.GPU` function that nothing calls, so that the ZeroGPU startup
check passes. The smoke test starts the app with a stand-in `spaces` module and fails if the
probe runs. Whether CPU hardware would remove the need is an owner decision (#276).

## What a publisher still has to do

`publish()` and `rollback()` in `scripts/hf_space_release.py` take any object with `head()`,
`files(revision)` and `commit(additions, deletions, parent, message)`. Only the test fake exists.
A real one must target the Space named in `TARGET`, pass the expected parent
(`HfApi.create_commit(parent_commit=...)`), never create a repository or change settings, and be
reviewed on its own, with a token limited to this one Space. After publishing, the runtime must
still be checked: a matching Hub commit does not show that the app is running it.

## Rollback

Record the current revision and the SHA-256 of its five files **before** releasing, and confirm
that revision replays correctly: an old revision with the retired live chat is not eligible.
`rollback()` writes a new commit restoring those files; it never rewrites history. It stops if
the Space moved since the failed release or the old revision does not match the record. If no
verified earlier revision exists, stop and plan the recovery by hand.

| Failure | Meaning | Action |
|---|---|---|
| refused: parent or revision | someone else changed the Space | reconcile by hand, new approval |
| commit timed out, Space unchanged | nothing was written | check, then start again |
| published content differs | bad write | roll back |
| build or startup error ("No @spaces.GPU function detected") | probe or hardware | roll back; see above |
| right files, wrong runtime revision | build not finished or failed | read the build log before deciding |
