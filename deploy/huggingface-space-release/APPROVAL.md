# Space release approval

Copy, fill in and keep with the release evidence. The first block becomes the approval record
that `publish()` checks. Any change to the candidate or to the Space voids it.

- manifest_sha256:
- source_sha:
- expected_hub_head:
- rollback_sha:
- approver:
- approved_at (ISO 8601 with zone):
- gate_276_evidence (link):
- gate_277_evidence (link):

Before signing:

- [ ] `prepare` ran from merged public `main`; two builds gave the same `payload.tar`.
- [ ] Release tests, the replay tests and `smoke.py` (network isolated) passed; logs attached.
- [ ] I read the diff between the payload and the live files.
- [ ] The Space has no secret or variable, and no pending hardware or visibility change.
- [ ] The rollback revision's five hashes are recorded and it replays correctly.
- [ ] The token, if any, can write only this Space and is not stored in the repository or the Space.

After publishing:

- [ ] Files at the new revision match the manifest.
- [ ] The runtime reports that revision and the replay renders; a few incidents selected by hand.
