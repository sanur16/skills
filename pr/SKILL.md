---
name: pr
description: "Run the complete pull-request lifecycle: inspect the active repository, preflight commits, simplify once inline, make meaningful runtime changes observable in production with the repository's existing error-tracking, analytics, and logging tools, achieve 100% test coverage and 100% passing tests across the new feature first, run one whole-branch adversarial review in parallel with full repository validation, automatically fix accepted findings while maintaining 100% coverage and pass rate, squash-merge on the exact reviewed head, delete the branch, and verify established delivery and production signals. Use when the user says /pr, asks to create, publish, land, merge, or complete a pull request, or requests the full PR workflow."
---

# PR

Own the full lifecycle and auto-merge only when every gate passes — including
**100% test coverage across the new/changed feature**, **100% passing tests**,
and **production observability for meaningful runtime changes** on the exact
reviewed `HEAD` before merge. Use `$code-review` as the only review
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
   here** (the whole branch is reviewed in Step 4).
3. Commit with a clear, intentional message.

Fetch the PR base once (`git fetch origin <base>`). If the branch is behind the
base, rebase now so simplification, coverage, review, and proof run against the
current base once.

## 2. Discover, simplify, and make shipped behaviour observable

Run repository discovery once on `origin/<base>...HEAD` (`discover_repo.py
--mode branch --base origin/<base> --pretty`) and apply the single inline
`$code-simplify` pass when warranted so redundant or dead code is removed
before instrumenting and measuring coverage.

Then make sure that if this change breaks in production, we find out. Do this
before writing tests so the instrumentation is covered by the Step 3 gate.

1. **Decide whether instrumentation is needed, and record why.** It is
   **required** when the change adds or changes behaviour that can fail without
   anyone noticing, for example:
   - server endpoints, API routes, server actions, RPC handlers, or webhooks;
   - background jobs, cron or scheduled tasks, queue consumers, or workers;
   - calls to external services (payments, email/SMS, auth providers, LLMs,
     third-party APIs) and data writes, imports, syncs, or migrations;
   - a new or reworked user flow whose success matters (signup, onboarding,
     checkout, booking, sharing), or a feature whose adoption we will want to
     measure.

   It is **not required** for light changes: copy, styling, layout, static
   content, docs, tests only, dependency bumps, or refactors with no behaviour
   change. Record `Observability: N/A (<reason>)` and skip items 2–5. Light
   changes must still **keep** existing instrumentation: a refactor that drops
   a `captureException`, analytics event, or log call is a regression.
2. **Use the repository's existing stack.** Start from discovery's
   `observability` list (SDKs found in dependency manifests). An empty list
   does not mean there is no tool: some projects call a service over HTTP or
   load it with a script tag, so also search source and config (`sentry`,
   `posthog`, `DSN`, `POSTHOG_`, `wrangler.*`, `.env.example`) before treating
   the project as having none. Then find the existing setup and conventions: initialisation files (`instrumentation.ts`,
   `sentry.*.config.*`, SDK `init` calls), wrappers (`captureError`,
   `lib/analytics`, a logger), event-name style, and PII rules. Call the wrappers
   rather than the SDK directly. Confirm the SDK is initialised in the runtime
   the change runs in (browser, server, edge, worker, cron); an SDK set up only
   in the web app does not cover a new worker.
   - Never add a new vendor, SDK, account, DSN, or secret without approval; that
     is a `decision`. If the project has no suitable tool, use its existing
     structured logging so failures at least reach the host's logs, and report
     the gap in the PR and closeout.
3. **Instrument what failure looks like.** Cover each item that applies:
   - **Errors:** every new failure path either propagates to a handler that
     already reports to the error tracker, or is captured explicitly with
     context (a feature or area tag plus the relevant IDs). No silent `catch`
     that returns a fallback, no swallowed promise rejection, and no
     `console.log` as the only signal in a runtime whose logs nobody reads.
   - **Background and scheduled work:** capture job failures, and use the
     tracker's cron or heartbeat monitoring (for example Sentry Crons
     check-ins) when the stack supports it, so a job that silently stops
     running is noticed, not only one that throws.
   - **Product signals:** for a new user-facing flow or feature, capture its key
     outcomes as analytics events (for example PostHog): started, succeeded,
     and failed with a reason. Follow the existing naming convention, and send
     server-decided outcomes from the server.
   - **Logs:** structured logs at key state changes and failures, with
     correlation IDs. No per-iteration noise.
   - **Privacy:** never send secrets, tokens, passwords, payment data, or raw
     PII (emails, names, addresses, free text) as tags, event properties, or log
     fields, unless the project already does so under a documented policy.
4. **Make it alertable.** A signal nobody sees does not count. Confirm that an
   existing route surfaces it: an error-tracker alert rule for the project, a
   cron monitor alert, or an analytics alert or dashboard for critical failure
   events. Check with the available Sentry/PostHog MCP tools, CLI, or API and
   existing credentials; when there is no access, say so. Do not create or
   change production alert rules unless repository instructions or
   infrastructure-as-code already manage them; otherwise list the exact rule
   to add as a follow-up.
5. **Prove it in tests.** Instrumentation is executable code under the Step 3
   100% gate. Failure-path tests must assert the capture, event, or log call
   with its tag or event name (mock the SDK or the wrapper), so the tests show
   we would find out, not only that the line ran.

Write an **Observability** note for the PR body: the tools used, signals added
(errors, events, cron monitors, logs), where to look (for example Sentry
`feature:<name>` or the PostHog event names), the alert route, and any gap. For
light changes, use `N/A (<reason>)`.

If simplification or instrumentation edited files, commit them with
`lightweight` (`staged`) preflight and refresh discovery once.

## 3. Achieve 100% feature test coverage and 100% passing tests first

Before opening a ready PR or launching the adversarial reviewer, establish 100%
test coverage and 100% passing tests on the feature being merged:

1. Run **fast safe static checks** first (<20–30s: lint, typecheck,
   schema/dry-run validate) and fix obvious compile/type/lint failures.
2. Inspect `diff_stats.coverage_target_files` and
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

## 4. Review the whole branch and prove it in parallel

Invoke `$code-review` in `branch` mode against `origin/<base>` on the frozen
100%-covered `HEAD`:

1. **Conditional early draft PR:**
   - If discovery reports `has_pr_ci: true` **or** an open PR already exists for
     this branch: push now and create/update the draft PR so remote CI runs in
     parallel with local review. If an existing PR is open, fetch human reviews,
     inline comments, issue comments, and unresolved threads now so credible
     human findings are fixed in the same batch.
   - If `has_pr_ci: false` and no PR exists yet: skip creating a draft PR now
     and open a ready PR once local review and proof pass in Step 5.
2. **Overlap review and slow proof:** Launch the single tiered, read-only
   adversarial branch reviewer (pre-bundled diff + Step 3 diff-coverage & pass
   proof + Step 2 observability note, P0–P2 severity floor, checking test
   quality, edge-case completeness, skipped tests, anti-gaming pragmas, silent
   failure paths, and secrets or PII sent to telemetry) **in parallel** with
   slower repository proof:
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

## 5. Open or finalize the PR

- If no PR exists yet (`has_pr_ci: false` path): push once and create a **ready
  (non-draft) PR** directly with:
  - concise title and summary;
  - important implementation decisions;
  - test plan with exact commands run, **100% pass counts** (`X/X passed, 0
    failed, 0 skipped`), and **100% diff-coverage proof** (`check_diff_coverage.py`
    changed lines/branches covered, or `N/A — no executable code changed`);
  - the **Observability** note from Step 2;
  - screenshots for material UI changes when practical.
- If a draft PR was opened early: push any fix commits, update the PR body if
  materially changed, mark it ready with `gh pr ready`, and confirm it is not
  draft.

Do **not** re-run validation commands that already passed on this exact `HEAD`
SHA.

## 6. Exact-head merge gate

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
5. **Confirm the Step 2 observability decision holds on this exact `HEAD`
   SHA:** either `N/A` with a reason, or the required instrumentation is present
   and asserted by passing tests, with any gap (no tool, no alert route)
   reported in the PR body.
6. Inspect any existing deterministic GitHub checks. All required checks must
   pass at 100%. Diagnose failures, but do not require AI review bots. Do not
   let a known GitHub billing failure invalidate equivalent successful local
   proof unless repository rules require that check.
7. **Smart rebase check if `origin/<base>` moved during review:**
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

## 7. Delivery and verification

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

**Post-deploy signal check.** When Step 2 required instrumentation or the
change is `high_risk`, check production signals once the deploy and smoke
checks pass. Use the available error-tracker and analytics access (MCP tools,
CLI, or API with existing credentials):

- look for new or regressed errors in the deployed release or environment since
  the deploy, including anything tagged with the new feature;
- confirm the new events or cron check-ins arrive when the smoke check
  exercised them.

Treat a new error caused by this change as a failed delivery: diagnose it and
fix it through a reviewed hotfix PR. If there is no access, put direct links or
queries in the closeout rather than blocking.

## 8. Closeout

Report the PR and merge URLs, reviewed/tested commit SHA, **100% diff-coverage
proof** (lines/branches covered on the merged diff), **100% test pass proof**
(pass/total counts), the observability summary (signals added, where to look,
post-deploy check result, and gaps, or the `N/A` reason), automatic fixes,
deployment result, and any true follow-up.
Do not post review chatter when a compact audit summary is sufficient.
