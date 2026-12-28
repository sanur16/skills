---
name: pr
description: "Run the PR lifecycle: preflight, observability, risk-tiered proof, cross-provider review, merge (or pause on 'full stop'), and prod delivery. Use for /pr."
---

# PR

Own the full PR lifecycle with risk-tiered proof, production observability, cross-provider review, exact-head squash-merge, and post-merge delivery checks. Use `$code-review` as the single review child (it runs `$code-simplify` inline when warranted).

Child skills may be hidden from the skill list — load by path: `$code-review` is [`../code-review/SKILL.md`](../code-review/SKILL.md) and `$code-simplify` is [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md). Bundled helpers live in `../code-review/scripts/` (`discover_repo.py`, `record_coverage_evidence.py`, `check_diff_coverage.py`) and `scripts/check_pr_proof.py`.

## Modes

- **Default (`/pr`):** Complete every gate, squash-merge on the exact reviewed SHA, and finish production delivery and post-deploy checks.
- **Pause before merge (`full stop` / "stop before merge"):** Complete everything through a green, mergeable PR (and preview link for UI changes) with auto-merge off, then stop and hand off. **Never merge**, enable auto-merge, or push to the default branch. If the user pushes back on an open PR, immediately convert it to draft (`gh pr ready --undo`), prefix the title with `WIP:`, and keep it draft until resolved, re-verified, and marked ready (`gh pr ready`).
- **Multi-PR handoff:** When pausing or handing off several open PRs, group them into Low, Medium, and High risk with a concrete safe-merge check for each Medium or High PR.

## 1. Resolve scope, branch, and uncommitted work

Inspect status, branch, remotes, actual PR base branch (never assume `main`), existing open PR, and the original request. Preserve unrelated edits.

- If on the default branch, create a short-lived feature branch first. Never commit directly to the default branch.
- For uncommitted in-scope work: stage only intended files (stop on a mixed-file boundary), run `$code-review` in `lightweight` (`staged`) mode (`discover_repo.py --mode staged --preflight`) to check scope, `diff_check`, secrets, and mixed files, then commit cleanly.
- Fetch `origin/<base>` once and rebase now if behind so simplification, proof, and review run against the current base once.

## 2. Discover, simplify, and make shipped behaviour observable

Run `discover_repo.py --mode branch --base origin/<base> --pretty` once and apply inline `$code-simplify` when `simplify_candidate: true`.

Then ensure that if meaningful runtime behaviour fails in production, we find out:

1. **Decide whether instrumentation is needed:**
   - **Required** for changes that can fail silently in production: API routes/endpoints/webhooks, background/scheduled jobs, external service calls (payments, email/SMS, auth, LLMs, APIs), data writes/imports/syncs/migrations, or key user flows whose success matters.
   - **Not required** for light UI/copy/layout tweaks, docs, tests-only, dependency bumps, or behaviour-preserving refactors — record `Observability: N/A (<reason>)`, while preserving all existing instrumentation.
2. **Use the repo's existing stack:** Start from discovery's `observability` list and search config/source (`sentry`, `posthog`, `DSN`, `POSTHOG_`, `wrangler.*`, `.env.example`). Use existing wrappers/loggers, confirm initialisation in the runtime touched (web, server, worker, cron), and never add a new vendor/SDK/DSN without approval (fall back to structured logging and note the gap).
3. **Cover failure and key signals:** Capture new failure paths with context (no swallowed `catch`/rejections), add heartbeat/cron check-ins for scheduled jobs when supported, emit key flow outcomes (`started`/`succeeded`/`failed`) for new user flows, and **never** send secrets or raw PII to telemetry unless explicitly permitted.
4. **Check alertability & prove it:** Verify an existing alert route when Sentry/PostHog access exists (otherwise note the gap; don't mutate unmanaged prod alert rules). Assert new captures/events/logs in failure-path tests.
5. Record a brief **Observability** note for the PR body. If simplification or instrumentation changed files, commit with `lightweight` preflight and refresh discovery.

## 3. Risk-tiered proof

Run fast safe static checks first (lint, typecheck, schema/dry-run) and fix obvious issues before review. Run performance benchmarks and load checks against local or mocked targets by default to preserve monthly hosted quotas (Netlify, Cloudflare, Railway). Then prove the committed `HEAD` based on risk:

- **High-risk or core runtime changes** (`risk_tier == high_risk`, observability instrumentation, billing/payments, auth/permissions, data writes/migrations/syncs, APIs/webhooks, background jobs, or when the user asks for strict coverage):
  1. Write or extend meaningful automated tests asserting real contracts, state transitions, and failure modes.
  2. Commit with `lightweight` preflight, record fresh coverage evidence on the clean committed `HEAD`, then run `$code-review` Section 3's coverage gate via `scripts/check_pr_proof.py`:
     ```bash
     python3 <code-review-dir>/scripts/record_coverage_evidence.py --base origin/<base> --report <path> --output <manifest.json> -- <test-coverage-command>
     python3 <skill-dir>/scripts/check_pr_proof.py --base origin/<base> --expected-head <reviewed-sha> --require-coverage --coverage-evidence <manifest.json> --junit <path> --pretty
     ```
     Fix uncovered paths or report any tooling gap directly.
- **Standard or light changes** (UI polish, layout/copy tweaks, narrow bug fixes, light glue code):
  1. Prove every change directly (before/after repro, app/browser check) and verify passing tests via `scripts/check_pr_proof.py --expected-head <reviewed-sha>` (`--help` lists supported report formats).
  2. Keep a permanent automated test **only** when it guards against a realistic regression that existing checks miss — delete throwaway repro scripts/tests and record `Tests kept: none` alongside the direct proof.
- **Non-executable changes** (docs, lockfiles, static assets, declarative config): run applicable validations at 100% pass and record `Diff coverage: N/A`.

## 4. Cross-provider review and parallel slow proof

Invoke `$code-review` in `branch` mode against `origin/<base>` on the frozen `HEAD`:

- If `has_pr_ci: true` or an open PR already exists, push now (open a draft PR if needed) so remote CI runs in parallel, and fetch any existing human comments.
- Run the read-only adversarial reviewer (preferring a **different model family/provider** in T3 Code) in parallel with any remaining slow suites or headless UI checks (must pass at 100%).
- Fix verified `in-scope` findings in **one batch**, commit with `lightweight` preflight, re-verify proof on the new `HEAD`, and run `$code-review` `delta` verification when warranted.
- **Scope-creep brake:** If review fixes start meaningfully expanding the PR (new files or ~2× baseline non-test LOC), stop and check with the user instead of ballooning the diff.
- Push and reply briefly to addressed human review threads before resolving them.

## 5. Open or finalize a human-first PR

Push and open a ready (non-draft) PR (or update and run `gh pr ready` on an early draft). Do not re-run checks that already passed on this exact `HEAD`.

- **Title:** Concise and human-readable — explain *why* the change matters, matching repo conventions.
- **Description:** Open with a plain-English explanation of the problem and the fix — **never** lead with a robotic inventory of files/functions changed. Include:
  - **Verification:** direct proof, exact pass counts, and diff-coverage proof (or `Tests kept: none` + proof);
  - **Observability:** signals added, where to look, alert route/gaps (or `N/A`);
  - screenshots for material UI changes when practical.
- Check title, body, and attachments for secrets or private details before submitting.
- **Watching CI:** If remote checks are still running in T3 Code, call `watch_pull_request` and end your turn (never `sleep`/poll). Call `unwatch_pull_request` before handing off, blocking, or asking a question. Treat AI review bots (CodeRabbit, etc.) as advisory: fix real bugs they find, never block merge on them.

## 6. Exact-head merge gate

If in **`full stop`** mode: confirm on live GitHub that the PR is open, up to date, mergeable, non-draft, auto-merge off, and required checks/reviews are green; unwatch and hand off (with preview links if UI changed).

Otherwise, immediately before merging confirm on exact `HEAD`:

1. PR head matches locally verified `HEAD` and no unresolved human change requests remain.
2. `scripts/check_pr_proof.py --expected-head <reviewed-sha>` passes (add `--require-coverage` when Step 3 required it) and the observability decision holds on `HEAD`.
3. Required deterministic GitHub checks pass (do not require AI bots; do not let a known GitHub billing error invalidate equivalent local proof unless branch protection requires it).
4. **Smart base-branch check:** If `origin/<base>` moved and GitHub reports cleanly mergeable with no overlapping files or shared contracts, merge directly. Rebase and re-verify only on conflicts, strict up-to-date branch protection, or coupled base changes.

Merge using the repo's allowed method (prefer squash; never `--admin`), bound to the exact reviewed SHA:

```bash
gh pr merge <number> <strategy-flag> --delete-branch --match-head-commit <reviewed-sha>
```

If any gate is uncertain or failing, do not merge.

## 7. Delivery, production signals, and closeout

1. Fast-forward local default branch to `origin/<base>` and delete the local feature branch when safe.
2. Follow the repo's established delivery contract when present (provider Git deploy, documented migrations/syncs/rollout scripts — for Windmill, use only the documented wrapper and only when Windmill files changed). Never invent unverified production mutations.
3. Verify the deployed version or health endpoint when discoverable.
4. **Post-deploy signal check:** When Step 2 required instrumentation or the change is `high_risk`, check Sentry/PostHog (when accessible) for new/regressed errors and confirm new events/check-ins arrive. Treat new errors caused by this change as failed delivery → fix via a reviewed hotfix PR. If no access, include direct links/queries.
5. **Closeout:** Lead in plain English with the outcome, PR/merge links, reviewed SHA, proof summary, observability/deploy result, and any real follow-ups.
