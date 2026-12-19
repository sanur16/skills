# skills

A public collection of [Claude Code](https://claude.com/claude-code) skills I use.

Each subdirectory is a self-contained skill with a `SKILL.md` at its root.

## Installing a skill

Clone the repo and symlink (or copy) the skill into your user-level skills directory:

```bash
git clone https://github.com/sanur16/skills.git
ln -s "$(pwd)/skills/self-improve" ~/.claude/skills/self-improve
```

Skills are auto-discovered the next time Claude Code starts.

## Skills in this repo

| Skill | What it does |
|---|---|
| [self-improve](./self-improve/) | Audits your recent Claude Code work, finds repeated workflows, and packages the high-confidence ones as skills, subagents, hooks, or scheduled jobs. |
| [pr](./pr/) | Runs a repository-aware PR lifecycle: preflight, production observability, risk-tiered proof (100% coverage on high-risk logic, direct proof on light changes), cross-provider review, exact-head merge (or pause on `full stop`), and post-deploy verification. |
| [code-review](./code-review/) | Runs fast mechanical preflight for commits, simplifies changed code inline, enforces risk-tiered coverage, and runs a cross-provider adversarial review before merge. |
| [code-simplify](./code-simplify/) | Performs behaviour-preserving simplification as the internal child of code-review. |
| [viral-tweets](./viral-tweets/) | Writes high-engagement tweets and X/Twitter threads using proven hook, format, and thread frameworks in the user's own voice. |

## Contributing

These are my personal skills — feel free to fork and adapt. If something here is useful or broken, open an issue.
