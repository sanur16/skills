# Skills repository rules

## Rule enforcement

| Rule | Enforced by |
|---|---|
| Bind diff-coverage merge proof (`verified_head`) to fresh test runs on the exact clean `HEAD` commit with SHA-256 report fingerprints | `code-review/scripts/record_coverage_evidence.py`, `code-review/scripts/check_diff_coverage.py` (`--evidence`, `--require-evidence`), `code-review/scripts/check_proof.py` / `pr/scripts/check_pr_proof.py` (`--coverage-evidence`), and `test_record_coverage_evidence.py` / `test_check_proof.py` / `test_check_pr_proof.py` |
| Keep every `<skill>/SKILL.md` YAML frontmatter `name` matching its directory and `description` at `<= 160` characters | `scripts/check_skill_frontmatter.py` and `scripts/test_skill_frontmatter.py` |
