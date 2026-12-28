#!/usr/bin/env python3
"""Validate YAML frontmatter in every top-level <skill>/SKILL.md file.

Checks that each skill directory contains valid frontmatter with:
- `name` matching the skill directory name
- non-empty `description` within the 160-character context budget

Exit codes:
  0 - All skill frontmatter checks passed
  1 - One or more violations found
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MAX_DESCRIPTION_CHARS = 160


def parse_frontmatter(skill_md: Path) -> tuple[bool, str, str]:
    """Return (has_frontmatter, name, description) from a SKILL.md file."""
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    match = re.match(r"^---\s*\n(.*?)\n---(?:\s*\n|$)", text, re.S)
    if not match:
        return False, "", ""

    fm = match.group(1)
    name_match = re.search(r"^name:\s*(.+)$", fm, re.M)
    name = name_match.group(1).strip().strip('"').strip("'") if name_match else ""

    desc = ""
    lines = fm.splitlines()
    i = 0
    while i < len(lines):
        if re.match(r"^description:\s*", lines[i]):
            val = re.sub(r"^description:\s*", "", lines[i]).strip()
            if val in (">", ">-", "|", "|-", ""):
                parts: list[str] = []
                i += 1
                while i < len(lines) and (
                    lines[i].startswith(" ")
                    or lines[i].startswith("\t")
                    or lines[i].strip() == ""
                ):
                    if lines[i].strip():
                        parts.append(lines[i].strip())
                    i += 1
                desc = " ".join(parts)
            else:
                parts = [val.strip('"').strip("'")]
                i += 1
                while i < len(lines) and (
                    lines[i].startswith(" ") or lines[i].startswith("\t")
                ):
                    parts.append(lines[i].strip())
                    i += 1
                desc = " ".join(parts).strip('"').strip("'")
            break
        i += 1

    return True, name, desc


def check_repo_skills(
    root: Path, max_chars: int = MAX_DESCRIPTION_CHARS
) -> list[str]:
    """Return a list of human-readable violation messages for all */SKILL.md files."""
    skill_files = sorted(root.glob("*/SKILL.md"))
    if not skill_files:
        return [f"No */SKILL.md files found under {root}"]

    errors: list[str] = []
    for skill_md in skill_files:
        skill_dir = skill_md.parent.name
        rel = skill_md.relative_to(root)
        has_fm, name, desc = parse_frontmatter(skill_md)
        if not has_fm:
            errors.append(
                f"{rel}: missing YAML frontmatter block (`--- ... ---`)."
            )
            continue
        if not name:
            errors.append(
                f"{rel}: missing `name` in frontmatter (expected `{skill_dir}`)."
            )
        elif name != skill_dir:
            errors.append(
                f"{rel}: frontmatter `name: {name}` must match directory `{skill_dir}`."
            )
        if not desc:
            errors.append(f"{rel}: missing `description` in frontmatter.")
        elif len(desc) > max_chars:
            errors.append(
                f"{rel}: frontmatter `description` is {len(desc)} chars "
                f"(limit <= {max_chars}). Trim `description` in {rel}."
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root containing <skill>/SKILL.md folders.",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=MAX_DESCRIPTION_CHARS,
        help=f"Maximum allowed frontmatter description length (default: {MAX_DESCRIPTION_CHARS}).",
    )
    args = parser.parse_args(argv)

    errors = check_repo_skills(args.root, max_chars=args.max_chars)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    skill_count = len(list(args.root.glob("*/SKILL.md")))
    print(
        f"OK: {skill_count} skill frontmatter file(s) match directory names "
        f"and fit within <= {args.max_chars} description chars."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
