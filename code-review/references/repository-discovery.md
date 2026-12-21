# Repository discovery rules

Use `scripts/discover_repo.py` to gather evidence without turning detection into authorisation. Run `python3 scripts/discover_repo.py --describe --pretty` for exact output fields, mode proof contracts, command classes, and observability/secret inventories.

- Never replace frozen `evidence_source` files (index or commit) with working-tree edits.
- When `worktree_divergence` is non-empty, isolate the frozen target or inspect the divergence before running any command manually.
- Report secret findings by location and type only; never expose a credential.

## Interpreting risk and coverage

- Treat `risk_tier` as evidence and a default effort guide, not a blind ceiling — escalate upward when a small diff touches subtle concurrency, security, or financial logic.
- Enable branch measurement where supported when generating coverage reports, and fix uncovered paths or report the blocker.

## Interpreting observability evidence

- An `observability` entry proves an SDK is declared in a manifest, not that it is initialised in the touched runtime — confirm initialisation before relying on it.
- An empty list means only that no supported SDK appeared in a manifest; search source and config for HTTP or script-tag telemetry before reporting a gap.
- Discovery never authorises adding a telemetry tool.

## Command authority

- Never run `mutation` commands during code review.
- Before running a `contextual` command, inspect repository documentation and confirm the caller's existing authority.

## Diff-coverage evidence

Record coverage runs on the clean reviewed commit with `scripts/record_coverage_evidence.py --base origin/<base> --report <path> --output <manifest.json> -- <test-coverage-command>`, then pass `--coverage-evidence <manifest.json>` to `scripts/check_proof.py` (or `--evidence <manifest.json> --require-evidence` to `scripts/check_diff_coverage.py`). Merge proof (`verified_head`) on executable diffs requires a verified manifest matching the clean `HEAD` commit and report SHA-256 fingerprints.

## Capability evidence

Configuration proves that a capability exists; it does not prove that it is the active deployment path. Require supporting repository instructions, existing workflow behaviour, or provider linkage before treating a capability as CD.

Operational commands are eligible only when all are true:

1. The requested lifecycle phase authorises the mutation.
2. Changed files affect that capability.
3. Repository documentation identifies the canonical command or wrapper.
4. Required authentication is already available.
5. The command's target environment is resolved and reported.

For Windmill, prefer a repository wrapper such as `windmill/sync.sh`. Never run raw `wmill sync` merely because `wmill.yaml` exists.

## Ambiguity

When signals disagree, prefer explicit instructions over inferred scripts. If a safe command cannot be established, report a validation gap. Do not invent a command or substitute a production operation for local proof.
