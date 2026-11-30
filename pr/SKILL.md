---
name: pr
description: "Run the complete pull-request lifecycle: inspect the active repository, preflight commits, simplify once inline, run one whole-branch adversarial review in parallel with repository-aware validation, automatically fix accepted findings, squash-merge on the exact reviewed head, delete the branch, and verify established delivery. Use when the user says /pr, asks to create, publish, land, merge, or complete a pull request, or requests the full PR workflow."
---

# PR

Own the full lifecycle and auto-merge when every gate passes. Use `$code-review`
as the only review child; it invokes `$code-simplify` inline when warranted. Do
not wait for or depend on Gemini, Claude, Codex, CodeRabbit, or GitHub Actions
review bots.

Child skills may be hidden from the agent's skill list. Load them by path:
`$code-review` is [`../code-review/SKILL.md`](../code-review/SKILL.md) and
`$code-simplify` is [`../code-simplify/SKILL.md`](../code-simplify/SKILL.md).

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
   here** (the whole branch is reviewed in Step 2).
3. Commit with a clear, intentional message.

Fetch the PR base once (`git fetch origin <base>`). If the branch is behind the
base, rebase now so simplification, review, and proof run against the current
base once.

## 2. Review the whole branch and prove it in parallel

Invoke `$code-review` in `branch` mode against `origin/<base>`:

1. Run repository discovery once on `origin/<base>...HEAD` and apply the single
   inline `$code-simplify` pass when warranted. If simplification changes files,
   commit with `lightweight` (`staged`) preflight.
2. Run **fast safe checks** first (<20–30s: lint, typecheck, schema/dry-run
   validate, targeted tests for changed areas).
3. **Conditional early draft PR:**
   - If discovery reports `has_pr_ci: true` **or** an open PR already exists for
     this branch: push now and create/update the draft PR so remote CI runs in
     parallel with local review. If an existing PR is open, fetch human reviews,
     inline comments, issue comments, and unresolved threads now so credible
     human findings are fixed in the same batch.
   - If `has_pr_ci: false` and no PR exists yet: skip creating a draft PR now
     and open a ready PR once local review and proof pass in Step 3.
4. **Overlap review and slow proof:** Launch the single tiered, read-only
   adversarial branch reviewer (pre-bundled diff, P0–P2 severity floor) **in
   parallel** with slower repository proof:
   - full verification suites and relevant `safe_expensive` checks;
   - headless verification of changed user-visible behaviour where feasible;
   - desktop and mobile evidence for **material** UI/layout/flow changes (skip
     screenshot ceremony for trivial copy or minor non-layout tweaks);
   - any missing test-plan items synthesized from the diff.

Fix every verified `in-scope` finding (from the adversarial reviewer, failing
tests, or human PR comments) in **one batch**:

- Commit the fix batch using `lightweight` (`staged`) preflight — do **not**
  run a full staged adversarial review on fix commits.
- Rerun affected validation (and full checks only if the fix could invalidate
  them), then run `$code-review` `delta` verification when warranted (skipping a
  Round 2 subagent for mechanical `< 15` non-test LOC fixes verified by tests).
- Push and reply briefly to any addressed human review threads, resolving them
  only after the fix is pushed and validated.

Never hide or waive a failing check merely to merge.

## 3. Open or finalize the PR

- If no PR exists yet (`has_pr_ci: false` path): push once and create a **ready
  (non-draft) PR** directly with:
  - concise title and summary;
  - important implementation decisions;
  - test plan with commands and behaviours verified;
  - screenshots for material UI changes when practical.
- If a draft PR was opened early: push any fix commits, update the PR body if
  materially changed, mark it ready with `gh pr ready`, and confirm it is not
  draft.

Do **not** re-run validation commands that already passed on this exact `HEAD`
SHA.

## 4. Exact-head merge gate

Immediately before merging:

1. Record the locally reviewed and tested `HEAD` SHA and confirm the PR head
   matches it.
2. Confirm no unresolved human-requested change remains.
3. Confirm every required local proof passed on this exact head.
4. Inspect any existing deterministic GitHub checks. Diagnose failures, but do
   not require AI review bots. Do not let a known GitHub billing failure
   invalidate equivalent successful local proof unless repository rules require
   that check.
5. **Smart rebase check if `origin/<base>` moved during review:**
   - If GitHub reports the PR is cleanly mergeable AND new base commits touched
     no overlapping files or shared contracts, **merge directly without
     rebasing** (avoids invalidating the reviewed SHA and re-running full suites).
   - Rebase and re-verify only when there is a merge conflict, strict
     up-to-date branch protection, or overlapping/contract-coupled base changes.

Resolve the repository's allowed merge methods and any explicit instructions.
Prefer squash when allowed; otherwise use the documented allowed method. Bind
the merge to the exact reviewed SHA and delete the remote branch:

```bash
gh pr merge <number> <strategy-flag> --delete-branch --match-head-commit <reviewed-sha>
```

This is active auto-merge by the skill, not GitHub's `--auto` queue. If any gate
is uncertain, do not merge.

## 5. Delivery and verification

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

## 6. Closeout

Report the PR and merge URLs, reviewed/tested commit SHA, automatic fixes,
validation proof, deployment result, and any true follow-up. Do not post review
chatter when a compact audit summary is sufficient.
