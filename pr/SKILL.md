---
name: pr
description: "Run the complete pull-request lifecycle: inspect the active repository, preflight commits, simplify once inline, achieve 100% test coverage and 100% passing tests across the new feature first, run one whole-branch adversarial review in parallel with full repository validation, automatically fix accepted findings while maintaining 100% coverage and pass rate, squash-merge on the exact reviewed head, delete the branch, and verify established delivery. Use when the user says /pr, asks to create, publish, land, merge, or complete a pull request, or requests the full PR workflow."
---

# PR

Own the full lifecycle and auto-merge only when every gate passes — including
**100% test coverage across the new/changed feature** and **100% passing tests**
on the exact reviewed `HEAD` before merge. Use `$code-review` as the only review
child; it invokes `$code-simplify` inline when warranted. Do not wait for or
depend on Gemini, Claude, Codex, CodeRabbit, or GitHub Actions review bots.

Child skills may be hidden from the agent's skill list. Load them by path:
`$code-review` is [`../code-review/SKILL.md`](../code-review/SKILL.md) and
`$code-simplify` is [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md).
The bundled helpers live in `../code-review/scripts/` (`discover_repo.py` and
`check_diff_coverage.py`).

## 1. Resolve scope, branch, and uncommitted work

Read applicable repository instructions. Inspect status, current branch,
remotes, actual PR base branch (never assume `main`), existing open PR, and the
original request. Preserve unrelated user changes.

If on the default branch, create a short-lived feature branch before the first
commit. Never commit directly to the default branch.

If uncommitted work is in scope:

1. Stage only the intended files. Never use whole-file staging when a file also
   has unrelated unstaged edits; stop on that mixed-file boundary.
2. Run `$code-review` in **`lightweight` (`staged`) mode** (`discover_repo.py
   --mode staged --preflight`) to verify exact scope, `diff_check`, secrets, and
   `mixed_staged_files` — **no simplification pass and no adversarial subagent
   here** (the whole branch is reviewed in Step 3).
3. Commit with a clear, intentional message.

Fetch the PR base once (`git fetch origin <base>`). If the branch is behind the
base, rebase now so simplification, coverage, review, and proof run against the
current base once.

## 2. Achieve 100% feature test coverage and 100% passing tests first

Before opening a ready PR or launching the adversarial reviewer, establish 100%
test coverage and 100% passing tests on the feature being merged:

1. Run repository discovery once on `origin/<base>...HEAD` (`discover_repo.py
   --mode branch --base origin/<base> --pretty`) and apply the single inline
   `$code-simplify` pass when warranted so redundant or dead code is removed
   before writing/measuring coverage. If simplification edits files, commit with
   `lightweight` (`staged`) preflight and refresh discovery.
2. Run **fast safe static checks** first (<20–30s: lint, typecheck,
   schema/dry-run validate) and fix obvious compile/type/lint failures.
3. Inspect `diff_stats.coverage_target_files` and
   `diff_stats.has_executable_changes`:
   - **When executable production code changed (`has_executable_changes: true`):**
     1. Write or extend meaningful automated tests (unit, integration,
        component, or API as appropriate) covering **100% of every added and
        modified executable line, branch, error path, and user-facing behaviour**
        in `origin/<base>...HEAD`. Tests must assert real contracts, outputs,
        state transitions, and failure modes — never assertion-free smoke calls.
     2. Run tests with coverage enabled (writing temporary reports to `/tmp` or
        a gitignored path so the working tree stays clean). Prefer the
        repository's discovered `coverage` script (`test:coverage`, `test:cov`,
        `coverage`); otherwise use the ecosystem's coverage runner:
        - JS/TS: `vitest run --coverage`, `jest --coverage`,
          `node --test --experimental-test-coverage --test-reporter=lcov`, or
          `bun test --coverage --coverage-reporter=lcov`;
        - Python: `pytest --cov --cov-branch --cov-report=json:/tmp/cov.json` or
          `coverage run --branch` + `coverage json -o /tmp/cov.json` (using
          `uvx --from coverage` when `coverage` is not installed locally);
        - Go: `go test -coverprofile=/tmp/coverage.out ./...`;
        - Rust / Swift: `cargo llvm-cov --lcov --output-path /tmp/lcov.info` or
          `swift test --enable-code-coverage` + `llvm-cov export -format=lcov`.
        While iterating on uncommitted tests or fixes, check progress with
        `check_diff_coverage.py --mode local --report <report-path> --pretty`.
     3. Commit all added/updated tests (and any bugs or dead branches resolved
        while reaching 100%) using `lightweight` (`staged`) preflight **before**
        running the authoritative branch gate so the working tree matches the
        frozen `HEAD` SHA.
     4. Run the authoritative test + coverage command and verify 100% diff
        coverage deterministically on the exact committed `HEAD` SHA
        (`origin/<base>...HEAD`):
        ```bash
        python3 <code-review-dir>/scripts/check_diff_coverage.py \
          --mode branch --base origin/<base> --report <report-path> --pretty
        ```
        Require `passed: true`:
        - **100.0% diff line coverage** (`line_coverage_pct == 100.0`);
        - **100.0% diff branch coverage** (`branch_coverage_pct == 100.0`)
          whenever the runner reports branch data (enable branch coverage flags
          when supported);
        - **`unreported_files: []`** and **`worktree_divergence: []`** (every
          changed executable file is exercised, present in the report, and
          matches the frozen `HEAD`);
        - **`coverage_exclusions: []` and `excluded_changed_lines_count: 0`**
          (never add `istanbul ignore`, `v8 ignore`, `c8 ignore`,
          `# pragma: no cover`, `LCOV_EXCL_*`, or similar pragmas to fake 100%
          — test the branch or remove genuinely dead code; if an unavoidable
          runtime-unreachable guard truly exists, escalate instead of silently
          ignoring it).
     5. Require **100% test pass rate** on that exact committed `HEAD`: zero
        failures, zero errors, and zero skipped/disabled/todo/xfail tests added
        or left in the feature's tests to make the suite green.
     6. **Tooling gap stop-gate:** If the repository has no test harness or
        coverage instrumentation capable of measuring diff coverage and none can
        be run non-destructively, **do not silently waive coverage or merge** —
        stop and report the exact blocker.
   - **When no executable production code changed (`has_executable_changes: false`,
     e.g., docs, lockfiles, static assets, pure test-only, or declarative
     config/schema):**
     - Record `Diff coverage: N/A (no executable production code changed)`.
     - Still run all applicable validations and tests (schema/dry-run validate,
       lint, typecheck, changed tests) and require a **100% pass rate** (zero
       failures, zero skipped changed tests).

## 3. Review the whole branch and prove it in parallel

Invoke `$code-review` in `branch` mode against `origin/<base>` on the frozen
100%-covered `HEAD`:

1. **Conditional early draft PR:**
   - If discovery reports `has_pr_ci: true` **or** an open PR already exists for
     this branch: push now and create/update the draft PR so remote CI runs in
     parallel with local review. If an existing PR is open, fetch human reviews,
     inline comments, issue comments, and unresolved threads now so credible
     human findings are fixed in the same batch.
   - If `has_pr_ci: false` and no PR exists yet: skip creating a draft PR now
     and open a ready PR once local review and proof pass in Step 4.
2. **Overlap review and slow proof:** Launch the single tiered, read-only
   adversarial branch reviewer (pre-bundled diff + Step 2 diff-coverage & pass
   proof, P0–P2 severity floor, checking test quality, edge-case completeness,
   skipped tests, and anti-gaming pragmas) **in parallel** with slower
   repository proof:
   - full repository verification suites and relevant `safe_expensive` checks
     (must pass at **100%**);
   - headless verification of changed user-visible behaviour where feasible
     (must pass at **100%**);
   - desktop and mobile evidence for **material** UI/layout/flow changes (skip
     screenshot ceremony for trivial copy or minor non-layout tweaks);
   - any missing test-plan items synthesized from the diff.

Fix every verified `in-scope` finding (from the adversarial reviewer, failing
tests, or human PR comments) in **one batch**:

- Add or update tests covering 100% of every fixed line and branch.
- Commit the fix batch using `lightweight` (`staged`) preflight — do **not**
  run a full staged adversarial review on fix commits.
- **Re-run tests with coverage + `check_diff_coverage.py` and affected/full
  validation on the new exact `HEAD` SHA** so both **100% diff coverage** and
  **100% test pass rate** are verified after fixes.
- Run `$code-review` `delta` verification when warranted (skipping a Round 2
  subagent for mechanical `< 15` non-test LOC fixes verified by 100%-passing
  tests and 100% diff coverage).
- Push and reply briefly to any addressed human review threads, resolving them
  only after the fix is pushed and validated.

Never hide, skip, or waive a failing test or uncovered branch merely to merge.

## 4. Open or finalize the PR

- If no PR exists yet (`has_pr_ci: false` path): push once and create a **ready
  (non-draft) PR** directly with:
  - concise title and summary;
  - important implementation decisions;
  - test plan with exact commands run, **100% pass counts** (`X/X passed, 0
    failed, 0 skipped`), and **100% diff-coverage proof** (`check_diff_coverage.py`
    changed lines/branches covered, or `N/A — no executable code changed`);
  - screenshots for material UI changes when practical.
- If a draft PR was opened early: push any fix commits, update the PR body if
  materially changed, mark it ready with `gh pr ready`, and confirm it is not
  draft.

Do **not** re-run validation commands that already passed on this exact `HEAD`
SHA.

## 5. Exact-head merge gate

Immediately before merging:

1. Record the locally reviewed and tested `HEAD` SHA and confirm the PR head
   matches it.
2. Confirm no unresolved human-requested change remains.
3. **Confirm 100% diff coverage passed on this exact `HEAD` SHA**
   (`check_diff_coverage.py` exited `0` with `passed: true`, 100% changed
   executable lines, 100% changed branches where reported, 0 unreported
   executable files, and 0 new coverage exclusions — or `applicable: false` when
   no executable code changed).
4. **Confirm 100% test pass rate on this exact `HEAD` SHA** across the feature's
   tests and every required local verification suite (zero failures, zero
   errors, zero skipped/disabled new-feature tests).
5. Inspect any existing deterministic GitHub checks. All required checks must
   pass at 100%. Diagnose failures, but do not require AI review bots. Do not
   let a known GitHub billing failure invalidate equivalent successful local
   proof unless repository rules require that check.
6. **Smart rebase check if `origin/<base>` moved during review:**
   - If GitHub reports the PR is cleanly mergeable AND new base commits touched
     no overlapping files or shared contracts, **merge directly without
     rebasing** (avoids invalidating the reviewed SHA and re-running full suites).
   - Rebase and re-verify (including tests, `check_diff_coverage.py`, and delta
     review on the rebased `HEAD` SHA) only when there is a merge conflict,
     strict up-to-date branch protection, or overlapping/contract-coupled base
     changes.

Resolve the repository's allowed merge methods and any explicit instructions.
Prefer squash when allowed; otherwise use the documented allowed method. Bind
the merge to the exact reviewed SHA and delete the remote branch:

```bash
gh pr merge <number> <strategy-flag> --delete-branch --match-head-commit <reviewed-sha>
```

This is active auto-merge by the skill, not GitHub's `--auto` queue. If any gate
is below 100% or uncertain, do not merge.

## 6. Delivery and verification

Capture the resulting merge commit SHA. Update the local default branch
(fast-forward to `origin/<base>`) and remove the short-lived local feature
branch when safe.

For a squash merge whose changed files match the branch diff already discovered,
reuse the branch discovery profile's `capabilities` and `changed_files` instead
of running a redundant discovery pass. Re-run `discover_repo.py --mode commit`
on the merge SHA only when the merge may have brought in additional files.

Follow an established delivery contract only when repository evidence shows it:

- provider Git integration: observe the deployment and wait for completion;
- documented post-merge wrapper or rollout steps affecting changed files: run
  them when `/pr` authorises that repository's normal CD lifecycle;
- scheduled, release, database, or production operation without a proven
  contract: report it and do not invent a mutation.

For Windmill, use only the documented repository wrapper and only when Windmill
files changed. Never run raw `wmill sync` from an inferred directory.

Verify the deployed version or health endpoint when discoverable. If delivery
fails, diagnose and fix an in-scope code/configuration cause through a new
reviewed hotfix PR. Escalate provider outages, billing, missing credentials, and
ambiguous production decisions.

## 7. Closeout

Report the PR and merge URLs, reviewed/tested commit SHA, **100% diff-coverage
proof** (lines/branches covered on the merged diff), **100% test pass proof**
(pass/total counts), automatic fixes, deployment result, and any true follow-up.
Do not post review chatter when a compact audit summary is sufficient.
