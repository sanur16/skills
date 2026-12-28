#!/usr/bin/env python3
"""Unit tests for check_skill_frontmatter.py and live repo SKILL.md compliance."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_skill_frontmatter as checker


class SkillFrontmatterTests(unittest.TestCase):
    def test_repo_skills_pass_frontmatter_budget(self) -> None:
        errors = checker.check_repo_skills(REPO_ROOT)
        self.assertEqual(errors, [], msg="\n".join(errors))

    def test_rejects_description_over_160_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "code-simplify"
            skill.mkdir()
            long_desc = "x" * 161
            (skill / "SKILL.md").write_text(
                f'---\nname: code-simplify\ndescription: "{long_desc}"\n---\n\n# Body\n',
                encoding="utf-8",
            )
            errors = checker.check_repo_skills(root)
            self.assertEqual(len(errors), 1)
            self.assertIn("code-simplify/SKILL.md", errors[0])
            self.assertIn("161 chars", errors[0])
            self.assertIn("<= 160", errors[0])

    def test_accepts_folded_multiline_description_within_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "sample-skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\n"
                "name: sample-skill\n"
                "description: >-\n"
                "  Run a concise multi-line folded description\n"
                "  that stays well under the budget.\n"
                "---\n\n# Body\n",
                encoding="utf-8",
            )
            self.assertEqual(checker.check_repo_skills(root), [])

    def test_rejects_name_mismatch_and_missing_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wrong = root / "alpha"
            wrong.mkdir()
            (wrong / "SKILL.md").write_text(
                '---\nname: beta\ndescription: "Short valid description."\n---\n',
                encoding="utf-8",
            )
            missing = root / "gamma"
            missing.mkdir()
            (missing / "SKILL.md").write_text("# No frontmatter\n", encoding="utf-8")

            errors = checker.check_repo_skills(root)
            self.assertEqual(len(errors), 2)
            self.assertTrue(any("must match directory `alpha`" in e for e in errors))
            self.assertTrue(any("gamma/SKILL.md: missing YAML frontmatter" in e for e in errors))

    def test_cli_exits_nonzero_on_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "oversized"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                f'---\nname: oversized\ndescription: "{"a" * 208}"\n---\n',
                encoding="utf-8",
            )
            res = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "check_skill_frontmatter.py"), "--root", str(root)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("208 chars", res.stderr)


if __name__ == "__main__":
    unittest.main()
