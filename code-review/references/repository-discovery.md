# Repository discovery rules

Use the helper to discover evidence. Do not turn detection into authorisation.
Its `evidence_source` identifies the exact tree used for manifests,
instructions, workflows, and capabilities. Do not replace indexed or committed
evidence with a different working-tree version.

`worktree_divergence` lists disk paths that differ from that source. The helper
disables automatic commands when the list is non-empty because a package runner
would otherwise execute different code or scripts. Isolate the frozen target or
inspect the divergence before choosing a command manually.

## Preflight and risk signals

Run `--preflight` for fast mechanical commit gates (`staged` or `local` mode).
It skips full manifest and capability walks and exits `1` when `diff_check.ok`
is false or `secret_findings` is non-empty, while still printing structured
JSON. `secret_findings` reports only `file`, `line`, and `type` — never raw
credential values.

Both full discovery and `--preflight` return `diff_stats` (including
`coverage_target_files` and `has_executable_changes`), `mixed_staged_files`,
`risk_tier` (`trivial`, `standard`, or `high_risk`), and `risk_reasons`. Full
discovery also returns `has_pr_ci` (`true` when any workflow has category
`pr_validation`) and discovers package `coverage` scripts (`test:coverage`,
`test:cov`, `coverage`) through the same safety classifier. Treat `risk_tier`
as evidence and a default effort guide, not a blind ceiling — escalate upward
when a small diff touches subtle concurrency, security, or financial logic.

## Observability evidence

Full discovery returns `observability`: one entry per error-tracking,
analytics, or telemetry tool declared in a dependency manifest anywhere in the
repository (for example
`{"tool": "sentry", "evidence": ["apps/web/package.json"]}`). For
`package.json` only dependency names count. Other manifests are matched as
text. An entry shows the SDK is installed, not that it is initialised in the
runtime a change runs in, so confirm initialisation before relying on it. An
empty list means only that no supported SDK appears in a manifest: a project
may still call a tool over HTTP or load it with a script tag, so search source
and config before reporting a gap. It is never permission to add a tool.

## Diff-coverage verification

Run `scripts/check_diff_coverage.py --mode branch --base origin/<base> --report <path> --pretty`
(strictly read-only; `--report` is repeatable for monorepos or split suites) to
verify 100% diff-scoped coverage on changed executable production files.

- Auto-detects LCOV, Cobertura XML, `coverage.py` JSON, Istanbul/V8
  `coverage-final.json`, and Go `coverprofile` reports, and merges multiple
  reports cleanly.
- Fails (exit `1`, `passed: false`) when changed executable lines or reported
  changed branches are below `100%`, when any changed executable source file is
  absent from the coverage report or has an empty report entry
  (`unreported_files`), when a coverage-target file differs between disk and
  the frozen `branch`/`commit`/`staged` tree (`worktree_divergence`), or when
  newly added coverage-ignore pragmas (`# pragma: no cover`, `istanbul ignore`,
  `v8 ignore`, `c8 ignore`, `node:coverage disable`, `LCOV_EXCL_*`,
  `#[coverage(off)]`) or excluded changed lines appear in the diff.
- Returns `applicable: false, passed: true` (exit `0`) when no executable
  production code changed (for example docs-only, lockfile-only, test-only, or
  pure comment/TypeScript type-only edits).
- Exits `2` on invalid git refs, missing files, or corrupt/unrecognized reports.

## Command classes

- `safe`: read-only or ordinary local validation.
- `safe_expensive`: local validation that may build images, start disposable
  services, or run browser suites.
- `contextual`: may use live services, authentication, or production-like data;
  inspect documentation and obtain the caller's existing authority before use.
- `mutation`: deploys, publishes, migrates, seeds, syncs, commits, pushes, or
  changes an external system. Never run during code review.
- `unavailable`: placeholder or explicitly missing validation.

Unknown validators fail closed as `contextual`. Shell control, substitution,
redirection, write flags, and destructive tool subcommands are never selected
automatically even when the command begins with a familiar linter or test tool.

Package lifecycle scripts count. A harmless-looking `build` is not safe when
`prebuild` runs `npm audit fix`, a migration, a deployment, or another mutation.

## Capability evidence

Configuration proves that a capability exists; it does not prove that it is the
active deployment path. Require supporting repository instructions, existing
workflow behaviour, or provider linkage before treating a capability as CD.

Operational commands are eligible only when all are true:

1. The requested lifecycle phase authorises the mutation.
2. Changed files affect that capability.
3. Repository documentation identifies the canonical command or wrapper.
4. Required authentication is already available.
5. The command's target environment is resolved and reported.

For Windmill, prefer a repository wrapper such as `windmill/sync.sh`. Never run
raw `wmill sync` merely because `wmill.yaml` exists.

## Ambiguity

When signals disagree, prefer explicit instructions over inferred scripts. If a
safe command cannot be established, report a validation gap. Do not invent a
command or substitute a production operation for local proof.
