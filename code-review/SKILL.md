---
name: code-review
description: "Run a repo-aware adversarial review across staged, local, commit, branch, or delta changes with preflight, simplification, and cross-provider review."
---

# Code Review

Review the exact change about to be committed or merged. Do not commit, push, open a PR, deploy, or merge; the caller owns those actions.

Load `$code-simplify` by path when needed: [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md).

## 1. Choose mode and run discovery

- `lightweight` (default for `staged` checkpoint commits and `$pr` fix commits): fast mechanical preflight only — **no `$code-simplify`, no reviewer subagent, no full suite**.
- `local`: in-scope staged, unstaged, and untracked edits.
- `commit`: one existing commit.
- `branch`: merge-base through `HEAD` against the actual PR base (primary gate for `$pr`).
- `delta`: Round 2+ post-fix verification — checks only the fix diff and confirms Round 1 findings are closed.

Run from the repo root:

```bash
# Lightweight preflight:
python3 <skill-dir>/scripts/discover_repo.py --mode staged --preflight --pretty

# Full discovery (branch / local / commit):
python3 <skill-dir>/scripts/discover_repo.py --mode <mode> [--base <ref>] [--commit <ref>] --pretty
```

- **Secrets stop-gate:** If `secret_findings` is non-empty, stop immediately and report only file, line, and credential type (never print suspected secrets).
- **Diff hygiene:** Fix conflict markers or `diff_check` issues before proceeding.
- **Mixed-file boundary (`staged`):** If `mixed_staged_files` is non-empty, never auto-edit or whole-file stage; stop or run read-only.

In `lightweight` mode, verify `preflight_ok` and exact `changed_files`, run an optional ultra-fast check if helpful, and return immediately.

## 2. Full-review context and inline simplification

In `branch`, `local`, or `commit` mode, read applicable instruction files from `evidence_source`, changed files, and immediate callers. Record the original request, `changed_files`, `diff_stats.non_test_loc`, and target SHA/tree as the baseline. Keep generated semantic files (lockfiles, migrations, schemas, policies, manifests, deploy configs) in scope.

Run [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md) inline only when `simplify_candidate: true` (skip generated-only changes, fix commits, and `delta` reviews). Review any edits and refresh discovery if files changed.

## 3. Fast checks and risk-tiered coverage

Use discovery output as evidence, not blind authority (see [`references/repository-discovery.md`](references/repository-discovery.md)). Never auto-run `contextual` or `mutation` commands, never run frozen-target commands over a divergent worktree without isolating a snapshot, and don't install dependencies unless missing and non-destructive.

1. Run fast safe static checks first (lint, typecheck, schema/dry-run) and fix compile/type/lint failures before spending reviewer turns.
2. **Diff coverage and mode proof:** When `diff_stats.has_executable_changes` is true and the change is **`high_risk`**, touches core runtime/data/auth/billing/observability paths, or the caller requested strict coverage, record fresh branch-coverage evidence on the clean reviewed commit and verify the mode's proof contract (see `check_proof.py --help` and `discover_repo.py --describe`; `verified_head` and `--coverage-evidence` apply to `branch` merge proof):
   ```bash
   python3 <skill-dir>/scripts/record_coverage_evidence.py --base <ref> --report <path> --output <manifest.json> -- <test-coverage-command>
   python3 <skill-dir>/scripts/check_proof.py --mode <mode> --require-coverage --coverage-evidence <manifest.json> --require-tests --junit <path> --pretty
   ```
   For `trivial` or `standard` UI/glue changes, verify with direct live proof and existing suites at 100% pass.
3. Launch the read-only reviewer **in parallel** with slower full suites or headless browser checks. Key all passed results to the exact SHA/tree so callers don't duplicate work.

## 4. Run a cross-provider adversarial review

Skip launching a reviewer subagent only when `risk_tier == trivial` and `diff_stats.docs_only` or `diff_stats.lockfile_only` is true (inspect directly).

**Reviewer selection:**
- In T3 Code, call `orchestrator_capabilities` once and launch a read-only delegate (`delegate_task`, `role: "review"`) on a **different frontier model family/provider** from the author model when available (e.g., Gemini author → Codex/GPT Astra or Claude Opus reviewer; Codex author → Gemini Neon or Claude Opus reviewer).
- Outside T3 Code or when only one provider is available, use a read-only native subagent.
- For `high_risk` boundaries (auth/security, billing, migrations, deploy/infra), use high reasoning effort; add a second reviewer only when requested or crossing a critical boundary.

**Pre-bundle the review packet** so the reviewer finishes in minimal turns:
- original request, repo rules, frozen SHA/diff range (inline `git diff` verbatim if under ~600 lines), observability list/note, and already-passed checks/coverage (tell it **not** to re-run tests or helper scripts, and to batch file reads).

**Reviewer instructions (strictly read-only, P0–P2 floor):**
- Report only credible issues introduced by the change: bugs, broken callers, security/data-loss risks, reliability/performance regressions, public contract breaks, or missing observability on silent-failure runtime paths (or secrets/raw PII sent to telemetry).
- Flag unneeded code, redundant guards, or low-value mock-heavy tests (say whether to delete, trim, or fold). Do **not** demand permanent tests for rare edge cases, UI polish, or nits unless naming a realistic regression existing checks miss.
- Skip style preferences, naming nits, pre-existing issues, and broad rewrites.

## 5. Verify, batch-fix, and delta-verify

Treat reviewer output as advisory — verify every finding against real code, types, and runtime contracts. Classify accepted findings as `in-scope` (fix automatically), `follow-up` (report without expanding scope), or `decision` (stop and escalate).

Apply verified `in-scope` fixes in **one batch** (adding tests where required by the risk tier), re-run affected validation/coverage on the new `HEAD`, and check the **scope-creep brake**:
- Stop and check with the user if fixes meaningfully expand the PR (new files or >2× baseline non-test LOC), or after two repair cycles without convergence.

**Post-fix verification (`delta` mode):**
- Skip a Round 2 subagent for mechanical `< 15` non-test LOC fixes in already-reviewed files verified by passing checks.
- Otherwise run one lighter read-only `delta` reviewer given **only** the Round 1 findings and fix diff to confirm closure without re-auditing unchanged code. Escalate to full review only if fixes expanded into new files or >50% of the baseline diff.

## 6. Return compact proof

Report mode, `risk_tier`, reviewer model, exact commit/tree, scope, simplifications, validation/coverage results (or direct proof), findings accepted/rejected/escalated, and the final verdict or blocker.
