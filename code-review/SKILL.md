---
name: code-review
description: "Run a repository-aware, tiered adversarial review of staged, local, commit, branch, or delta changes; discover safe validation commands, simplify changed code inline when warranted, automatically fix credible in-scope findings, and converge cleanly. Use when explicitly requested for code review, for fast pre-commit preflight, or as the review child of $pr."
---

# Code Review

Review the exact change that is about to be committed or merged. Do not commit,
push, open a PR, deploy, or merge; the caller owns those actions.

`$code-simplify` may be hidden from the agent's skill list. Load it by path:
[`../code-simplify/SKILL.md`](../code-simplify/SKILL.md).

## 1. Choose mode and run discovery

Choose one mode:

- `lightweight` (default for `staged` checkpoint commits and `$pr` fix commits):
  fast deterministic preflight only — **no `$code-simplify`, no reviewer
  subagent, no full test suite**.
- `local`: staged, unstaged, and untracked work explicitly in scope.
- `commit`: one existing commit.
- `branch`: merge-base through `HEAD`, using the actual PR base when available
  (the primary full-review gate for `$pr`).
- `delta`: Round 2+ post-fix verification — checks only the fix diff and
  confirms Round 1 findings are closed without re-auditing unchanged branch code.

Run the bundled discovery helper from the repository root:

```bash
# Fast mechanical gate for lightweight / staged commits:
python3 <skill-dir>/scripts/discover_repo.py --mode staged --preflight --pretty

# Full repository-aware discovery for branch / local / commit review:
python3 <skill-dir>/scripts/discover_repo.py --mode <mode> [--base <ref>] [--commit <ref>] --pretty
```

Read `diff_check`, `secret_findings`, `mixed_staged_files`, `diff_stats`,
`risk_tier`, `worktree_divergence`, and `instructions` from that single output.

- **Secrets stop-gate:** If `secret_findings` is non-empty, stop immediately
  before any commit or reviewer handoff and report only each finding's file,
  line, and credential type. Never reproduce a suspected secret in output.
- **Diff hygiene:** Fix conflict markers or `diff_check` issues before
  proceeding.
- **Mixed-file boundary (staged mode):** If `mixed_staged_files` is non-empty,
  never auto-edit, whole-file stage, or disturb unrelated unstaged hunks; run
  read-only or stop before a required edit.

### Fast path: `lightweight` (`staged`) mode

For checkpoint commits, initial `$pr` staging, and `$pr` fix commits:

1. Confirm `preflight_ok` is true and `changed_files` matches the exact intended
   scope.
2. Run only an optional ultra-fast check if helpful (for example typecheck or
   one changed test file).
3. Return proof immediately. Do **not** invoke `$code-simplify` or launch a
   reviewer subagent.

## 2. Full-review context and inline simplification

In `branch`, `local`, or `commit` mode, read every applicable instruction file
from `evidence_source` (the index for staged mode, the named commit for
commit/branch mode, disk for local mode) plus any changed files and immediate
callers/contracts not already in context. Record the original request, changed
files, `diff_stats.non_test_loc`, and target SHA/tree as the scope baseline.

Do not omit semantic files merely because they are generated: lockfiles,
migrations, schemas, policies, manifests, generated clients, and deployment
configuration remain reviewable.

Run [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md) **inline in the
current agent** (do not spawn a separate subagent for simplification). Skip
simplification when:
- `diff_stats.docs_only` or `diff_stats.lockfile_only` is true, or the change is
  pure generated output;
- `diff_stats.non_test_loc < 30`;
- the change is a fix commit or Round 2+ (`delta`) pass.

If simplification edits files, review the edits, reject unnecessary churn, and
refresh discovery on the updated target before proceeding.

## 3. Fast validation and 100% diff coverage first, slow proof in parallel with review

Use discovery output as evidence, not blind authority (see
[repository-discovery.md](references/repository-discovery.md) for ambiguous
commands):

- Never automatically run `contextual` or `mutation` commands during review.
- When `worktree_divergence` is non-empty, do not execute frozen-target commands
  through the divergent live checkout; isolate a snapshot or report the boundary.
- Do not install dependencies unless missing and non-destructive.

Split safe validation into two phases so review and slow tests overlap:

1. **Fast gate + 100% diff coverage before reviewer** (typically <20–30s for
   static/focused checks):
   - Run cheap `safe` static checks first (lint, typecheck, schema/dry-run
     validate) and fix obvious compile/type/lint failures before spending
     reviewer time.
   - When `diff_stats.has_executable_changes` is true in `branch` (or `$pr`)
     review, run the feature's tests with coverage enabled and verify **100%
     diff coverage** and **100% passing tests** with the bundled read-only
     checker:
     ```bash
     python3 <skill-dir>/scripts/check_diff_coverage.py \
       --mode <mode> [--base <ref>] [--commit <ref>] --report <report-path> --pretty
     ```
     Require `passed: true` (100% changed executable lines, 100% changed
     branches when reported, zero unreported executable files, zero newly added
     coverage-ignore pragmas) and zero failed or skipped feature tests.
2. **Slow proof in parallel with the reviewer**: once the target commit/tree is
   frozen and fast checks + diff coverage pass at 100%, launch the read-only
   adversarial reviewer AND run remaining full/`safe_expensive` checks (full
   suites, builds, headless browser checks — all passing at 100%) concurrently.

Record every passed command and diff-coverage result against the exact `HEAD`
SHA / `index_fingerprint` so callers (such as `$pr`) never re-run identical
checks on an unchanged target.

## 4. Run one tiered, pre-bundled adversarial review

Skip launching a reviewer subagent only when `risk_tier` is `trivial` and
`diff_stats.docs_only` or `diff_stats.lockfile_only` is true (inspect the diff
directly in the parent agent).

Choose reviewer effort from `risk_tier` (escalate upward whenever judgment
warrants, such as subtle concurrency or core financial logic in a small diff):

- `trivial` (`non_test_loc <= 40`, `<= 3` files, no `risk_reasons`): launch one
  fast/lighter read-only reviewer model or medium-effort pass.
- `standard`: launch one strong read-only adversarial reviewer.
- `high_risk` (auth/security, billing/payments, migrations, deploy/infra, or
  explicit panel request): launch one strong read-only adversarial reviewer;
  add a second reviewer only when requested or when the change crosses a
  genuinely high-risk boundary.

**Pre-bundle the review packet** so the reviewer finishes in minimal turns:

- original request and acceptance criteria;
- relevant repository instruction rules (concise excerpts or paths);
- exact frozen commit SHA / diff range, plus the **inline `git diff` verbatim**
  when under ~600 lines (or the exact diff command and changed-file list when
  larger);
- discovery's `observability` list and, from `$pr`, its observability note;
- fast-check and `check_diff_coverage.py` results already run (tell the
  reviewer **not** to re-run tests, `discover_repo.py`, or
  `check_diff_coverage.py`);
- instruction to batch any extra file reads in parallel.

Make the reviewer strictly read-only (no edits, commits, pushes, deploys,
issues, or nested reviewers) and enforce a **P0–P2 blocking severity floor**:

- Report **only** credible issues introduced by the change that materially
  affect correctness, security, data integrity, reliability, performance,
  public contracts, or test integrity — including missing behavioural/edge-case
  tests, assertion-free/tautological tests, skipped/disabled feature tests, or
  unjustified coverage-ignore pragmas (`P0`/`P1`/`P2`), with exact file/line
  evidence and the smallest appropriate fix.
- Treat observability as reliability. When the repository has an
  error-tracking, analytics, or logging stack (discovery `observability`, or
  usage evident in its code or config), report new runtime paths that would fail in production without an error
  report, log, or alertable signal (swallowed errors, uninstrumented jobs,
  webhooks, or external calls), and dropped existing instrumentation. Report
  secrets or raw PII sent to telemetry as a security finding. Do not report
  missing instrumentation on light UI, copy, or docs changes.
- Do **not** report style preferences, minor naming tweaks, speculative edge
  cases, pre-existing problems, or broad rewrites as blocking findings.

## 5. Verify, batch-fix, and delta-verify

Treat reviewer output as advisory. Verify every candidate against real code,
types, documentation, history, and runtime contracts. Reject speculative edge
cases, pre-existing issues, style nits, and scope-expanding rewrites.

Classify accepted findings:

- `in-scope`: introduced by this change and repairable without changing its
  contract. Fix automatically.
- `follow-up`: real but pre-existing or outside scope. Report it; do not expand
  this change or file an issue unless authorised.
- `decision`: requires a new public contract, migration strategy, secret,
  production mutation, or product choice. Stop and escalate.

Apply all verified `in-scope` fixes (plus any failures caught by the parallel
slow test suite) in **one batch**, adding or updating tests for every fixed
line and branch. Then re-run affected validation and `check_diff_coverage.py`
(plus full checks when the fix could invalidate them) to confirm **100% diff
coverage** and **100% passing tests** still hold.

**Post-fix verification (`delta` mode) — avoid full re-review spirals:**

- If the fix batch is mechanical, `< 15` non-test LOC inside already-reviewed
  files, and directly verified by 100%-passing tests and 100% diff coverage,
  verify directly in the parent agent without launching another subagent.
- Otherwise, launch one fast/lighter read-only `delta` reviewer given **only**
  the Round 1 findings list and the fix commit diff. It confirms each Round 1
  finding is resolved and no new bug, uncovered branch, or coverage-ignore
  pragma was introduced; it must not re-audit unchanged branch code or raise
  new style nits.
- Escalate back to a full branch review only if fixes expanded into new files or
  changed more than 50% of the baseline diff.

After two repair cycles without convergence, pause and reclassify remaining
findings. Stop sooner if changed files or non-test LOC exceed twice the baseline
without a clearly necessary in-scope fix.

## 6. Return compact proof

Return:

- mode, `risk_tier`, and exact reviewed commit/tree;
- changed scope;
- simplifications applied or skipped;
- diff-coverage proof (`check_diff_coverage.py` line/branch coverage, or `N/A`)
  and validation commands/pass counts (keyed by exact SHA/tree);
- findings accepted, fixed, rejected, or escalated;
- final clean result or precise blocker.

Do not run an extra review solely for nicer wording. A clean pass on the exact
target is sufficient.
