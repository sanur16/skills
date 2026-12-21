#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from discover_repo import classify_command, describe_schema, discover, main as discover_main


class RepositoryDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def commit(self) -> None:
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "fixture"], check=True)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, text=True,
            stdout=subprocess.PIPE,
        ).stdout

    def stage(self, path: str, content: str) -> dict:
        self.write(path, content)
        subprocess.run(["git", "-C", str(self.root), "add", path], check=True)
        return discover(self.root, "staged")

    def test_mutating_lifecycle_makes_build_unsafe(self) -> None:
        self.write("package-lock.json", "{}")
        self.write("package.json", json.dumps({
            "scripts": {"prebuild": "npm audit fix", "build": "next build", "lint": "eslint ."},
        }))
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        by_category = {item["category"]: item for item in profile["verification_commands"]}
        self.assertEqual(by_category["build"]["safety"], "mutation")
        self.assertEqual(by_category["lint"]["safety"], "safe")

    def test_nested_package_is_discovered_from_changed_path(self) -> None:
        self.write("package-lock.json", "{}")
        self.write("package.json", json.dumps({"scripts": {"lint": "eslint ."}}))
        self.write("apps/api/package.json", json.dumps({"scripts": {"test": "vitest run"}}))
        self.write("apps/api/src/index.ts", "export const value = 1;\n")
        self.commit()
        profile = self.stage("apps/api/src/index.ts", "export const value = 2;\n")
        paths = {unit["path"] for unit in profile["units"]}
        self.assertIn("package.json", paths)
        self.assertIn("apps/api/package.json", paths)

    def test_windmill_requires_affected_files_and_finds_wrapper(self) -> None:
        self.write("windmill/wmill.yaml", "defaultTs: bun\n")
        self.write("windmill/sync.sh", "#!/bin/sh\n")
        self.write("windmill/f/job.ts", "export {};\n")
        self.commit()
        profile = self.stage("windmill/f/job.ts", "export const changed = true;\n")
        windmill = next(item for item in profile["capabilities"] if item["kind"] == "windmill")
        self.assertTrue(windmill["affected"])
        self.assertEqual(windmill["canonical_wrapper"], "windmill/sync.sh")
        self.assertTrue(windmill["mutation"])

    def test_python_unittest_fallback(self) -> None:
        self.write("requirements.txt", "requests==2\n")
        self.write("tests/test_app.py", "import unittest\n")
        self.write("app.py", "VALUE = 1\n")
        self.commit()
        profile = self.stage("app.py", "VALUE = 2\n")
        commands = [item["command"] for item in profile["verification_commands"]]
        self.assertIn(
            "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests",
            commands,
        )

    def test_placeholder_test_is_not_selected(self) -> None:
        self.write("package.json", json.dumps({
            "scripts": {"test": 'echo "Error: no test specified" && exit 1'},
        }))
        self.write("index.js", "module.exports = 1;\n")
        self.commit()
        profile = self.stage("index.js", "module.exports = 2;\n")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertEqual(test["safety"], "unavailable")
        self.assertFalse(test["selected"])

    def test_optional_missing_nested_script_is_not_selected(self) -> None:
        self.write("package-lock.json", "{}")
        self.write("package.json", json.dumps({"scripts": {
            "test": "npm run absent --if-present",
        }}))
        self.write("index.js", "module.exports = 1;\n")
        self.commit()
        profile = self.stage("index.js", "module.exports = 2;\n")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertEqual(test["safety"], "contextual")
        self.assertFalse(test["selected"])

    def test_forwarded_nested_script_mutation_flag_is_not_selected(self) -> None:
        self.write("package-lock.json", "{}")
        self.write("package.json", json.dumps({"scripts": {
            "test": "npm run unit -- --updateSnapshot",
            "unit": "jest",
        }}))
        self.write("index.js", "module.exports = 1;\n")
        self.commit()
        profile = self.stage("index.js", "module.exports = 2;\n")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertEqual(test["safety"], "contextual")
        self.assertFalse(test["selected"])

    def test_nested_agents_precedes_nested_claude(self) -> None:
        self.write("AGENTS.md", "root\n")
        self.write("apps/AGENTS.md", "nested\n")
        self.write("apps/CLAUDE.md", "fallback\n")
        self.write("apps/app.js", "module.exports = 1;\n")
        self.commit()
        profile = self.stage("apps/app.js", "module.exports = 2;\n")
        self.assertEqual(profile["instructions"], ["AGENTS.md", "apps/AGENTS.md"])

    def test_staged_internal_instruction_symlink_uses_index_target(self) -> None:
        self.write("docs/AGENTS.md", "frozen rules\n")
        self.write("app.js", "module.exports = 1;\n")
        os.symlink("docs/AGENTS.md", self.root / "AGENTS.md")
        self.commit()
        profile = self.stage("app.js", "module.exports = 2;\n")
        self.assertEqual(profile["instructions"], ["AGENTS.md"])
        self.assertEqual(profile["evidence_source"], "index")

    def test_chrome_manifest_is_not_treated_as_zendesk(self) -> None:
        self.write("extension/manifest.json", json.dumps({"manifest_version": 3, "name": "Extension"}))
        self.write("extension/app.js", "const value = 1;\n")
        self.commit()
        profile = self.stage("extension/app.js", "const value = 2;\n")
        self.assertFalse(any(unit["ecosystem"] == "zendesk" for unit in profile["units"]))

    def test_only_project_supabase_directory_is_detected(self) -> None:
        self.write("supabase/config.toml", "project_id = 'fixture'\n")
        self.write("lib/supabase/client.ts", "export {};\n")
        self.write("app.ts", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.ts", "export const value = 2;\n")
        evidence = [item["evidence"] for item in profile["capabilities"] if item["kind"] == "supabase"]
        self.assertEqual(evidence, ["supabase"])

    def test_deletions_are_included_in_every_diff_mode(self) -> None:
        self.write("nested/deleted.js", "export const value = 1;\n")
        self.commit()
        (self.root / "nested/deleted.js").unlink()
        self.assertEqual(discover(self.root, "local")["changed_files"], ["nested/deleted.js"])
        self.git("add", "-u")
        self.assertEqual(discover(self.root, "staged")["changed_files"], ["nested/deleted.js"])
        self.git("switch", "-c", "feature")
        self.git("commit", "-qm", "delete")
        self.assertEqual(
            discover(self.root, "branch", base="main")["changed_files"],
            ["nested/deleted.js"],
        )

    def test_staged_discovery_does_not_write_git_objects(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        self.write("index.js", "export const value = 1;\n")
        self.commit()
        self.stage("index.js", "export const value = 2;\n")
        before = self.git("count-objects", "-v")
        status_before = self.git("status", "--porcelain=v1")
        profile = discover(self.root, "staged")
        self.assertEqual(self.git("count-objects", "-v"), before)
        self.assertEqual(self.git("status", "--porcelain=v1"), status_before)
        self.assertRegex(profile["index_fingerprint"], r"^[0-9a-f]{64}$")

    def test_commit_mode_uses_first_parent_for_merge(self) -> None:
        self.write("base", "base\n")
        self.commit()
        self.git("switch", "-c", "feature")
        self.write("feature", "feature\n")
        self.commit()
        self.git("switch", "main")
        self.write("main-only", "main\n")
        self.commit()
        self.git("merge", "--no-ff", "feature", "-m", "merge")
        self.assertEqual(discover(self.root, "commit")["changed_files"], ["feature"])

    def test_commit_mode_fails_when_shallow_parent_is_unavailable(self) -> None:
        self.write("first", "one\n")
        self.commit()
        self.write("second", "two\n")
        self.commit()
        with tempfile.TemporaryDirectory() as shallow_dir:
            shallow = Path(shallow_dir) / "clone"
            subprocess.run(
                ["git", "clone", "-q", "--depth", "1", f"file://{self.root}", str(shallow)],
                check=True,
            )
            with self.assertRaisesRegex(RuntimeError, "fetch enough history"):
                discover(shallow, "commit")

    def test_dangerous_or_unknown_commands_are_never_safe(self) -> None:
        commands = [
            "git clean -fdx && npm test",
            "git reset --hard HEAD && npm test",
            "npm install && npm test",
            "terraform apply -auto-approve",
            "kubectl apply -f deployment.yml",
            "gh pr merge 42 --squash",
            "curl --data @payload.json https://example.test",
            "curl -F file=@payload.json https://example.test",
            "aws s3 rm s3://bucket --recursive",
            "eslint . & rm -rf build",
            "docker compose down -v",
            "eslint . --fix",
            "docker buildx build --push .",
            "docker compose build --push",
            "ruff format .",
            "vitest run --update",
            "jest -u",
            "playwright test --update-snapshots",
            "npx prisma validate",
            "eslint . --output-file package.json",
            "vitest run --update=true",
            "jest --updateSnapshot=true",
            "jest --json --outputFile=package.json",
            "jest --json --outputFile package.json",
            "docker compose push",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertNotIn(classify_command("test", command)[0], {"safe", "safe_expensive"})

    def test_todo_filename_is_not_a_placeholder(self) -> None:
        self.assertEqual(classify_command("test", "vitest run todo.spec.ts")[0], "safe")
        self.assertEqual(classify_command("test", "pytest tests/test_todo.py")[0], "safe")

    def test_generated_node_tool_checks_require_local_binaries(self) -> None:
        self.write("prisma/schema.prisma", "generator client { provider = \"prisma-client-js\" }\n")
        self.commit()
        profile = self.stage(
            "prisma/schema.prisma",
            "generator client { provider = \"prisma-client-js\" }\nmodel User { id Int @id }\n",
        )
        command = next(item for item in profile["verification_commands"] if item["category"] == "schema-validate")
        self.assertEqual(command["command"], "./node_modules/.bin/prisma validate")
        self.assertEqual(command["safety"], "safe")

    def test_nested_package_script_inherits_contextual_zcli_command(self) -> None:
        self.write("package-lock.json", "{}")
        self.write("package.json", json.dumps({"scripts": {
            "build": "npm run validate && npm run package",
            "validate": "zcli apps:validate",
            "package": "zcli apps:package",
        }}))
        self.write("src/app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("src/app.js", "export const value = 2;\n")
        build = next(item for item in profile["verification_commands"] if item["category"] == "build")
        self.assertEqual(build["safety"], "contextual")
        self.assertFalse(build["selected"])

    def test_yarn_run_expands_nested_scripts_and_rejects_builtins(self) -> None:
        self.write("yarn.lock", "")
        self.write("package.json", json.dumps({"scripts": {
            "test": "yarn run cleanup",
            "cleanup": "rm -rf /tmp/review-fixture",
        }}))
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertEqual(test["command"], "yarn run test")
        self.assertEqual(test["safety"], "contextual")
        self.assertFalse(test["selected"])
        self.assertEqual(classify_command("test", "yarn config set enableTelemetry 1")[0], "contextual")

    def test_failure_masking_shell_operators_are_contextual(self) -> None:
        for command in ("vitest run || true", "vitest run ; true", "vitest run | true"):
            with self.subTest(command=command):
                self.assertEqual(classify_command("test", command)[0], "contextual")

    def test_empty_change_set_has_no_affected_capabilities_or_commands(self) -> None:
        self.write("netlify.toml", "[build]\ncommand = 'npm run build'\n")
        self.write("supabase/config.toml", "project_id = 'fixture'\n")
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        self.commit()
        profile = discover(self.root, "local")
        self.assertFalse(any(item["affected"] for item in profile["capabilities"]))
        self.assertEqual(profile["verification_commands"], [])

    def test_database_directory_is_not_affected_by_unrelated_root_change(self) -> None:
        self.write("supabase/config.toml", "project_id = 'fixture'\n")
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        supabase = next(item for item in profile["capabilities"] if item["kind"] == "supabase")
        self.assertFalse(supabase["affected"])
        self.assertFalse(any(item["category"] == "schema-validate" for item in profile["verification_commands"]))

    def test_staged_evidence_ignores_unstaged_manifest_edits(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        self.stage("app.js", "export const value = 2;\n")
        self.write("package.json", json.dumps({"scripts": {"test": "rm -rf /tmp/example"}}))
        profile = discover(self.root, "staged")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertEqual(profile["evidence_source"], "index")
        self.assertEqual(test["safety"], "safe")
        self.assertFalse(test["selected"])
        self.assertEqual(profile["worktree_divergence"], ["package.json"])

    def test_commit_evidence_ignores_working_tree_manifest_edits(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        self.write("app.js", "export const value = 2;\n")
        self.commit()
        self.write("package.json", json.dumps({"scripts": {"test": "rm -rf /tmp/example"}}))
        profile = discover(self.root, "commit")
        test = next(item for item in profile["verification_commands"] if item["category"] == "test")
        self.assertTrue(profile["evidence_source"].startswith("commit:"))
        self.assertEqual(test["safety"], "safe")
        self.assertFalse(test["selected"])
        self.assertEqual(profile["worktree_divergence"], ["package.json"])

    def test_rename_includes_source_and_destination_scopes(self) -> None:
        self.write("AGENTS.md", "root\n")
        self.write("old/AGENTS.md", "old\n")
        self.write("old/file.js", "export const value = 1;\n")
        self.commit()
        (self.root / "new").mkdir()
        self.git("mv", "old/file.js", "new/file.js")
        profile = discover(self.root, "staged")
        self.assertEqual(profile["changed_files"], ["new/file.js", "old/file.js"])
        self.assertIn("old/AGENTS.md", profile["instructions"])

    def test_adversarial_manifests_do_not_crash_or_escape_root(self) -> None:
        self.write("package.json", "[]")
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        self.assertIn("must contain a JSON object", profile["units"][0]["error"])

        self.git("reset", "--hard", "HEAD")
        (self.root / "package.json").unlink()
        with tempfile.TemporaryDirectory() as external_dir:
            external = Path(external_dir) / "package.json"
            external.write_text(json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8")
            os.symlink(external, self.root / "package.json")
            self.git("add", "package.json")
            self.git("commit", "-qm", "external symlink")
            profile = self.stage("app.js", "export const value = 3;\n")
            self.assertFalse(any(unit["ecosystem"] == "javascript" for unit in profile["units"]))

    def test_non_string_package_script_is_ignored(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"test": ["node", "--test"]}}))
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        self.assertEqual(profile["units"][0]["script_names"], [])
        self.assertIn("ignored", profile["units"][0]["warning"])

    def test_workflow_labels_and_flags_do_not_imply_delivery(self) -> None:
        self.write(".github/workflows/quote-database-tests.yml", """
name: Quote database tests
on: pull_request
jobs:
  tests:
    steps:
      - run: tool teardown --no-backup
""")
        self.write(".github/workflows/quality-report.yml", """
name: Quality report
on: pull_request
jobs:
  quality:
    steps:
      - name: Publish job summary
        run: echo report >> $GITHUB_STEP_SUMMARY
""")
        self.write(".github/workflows/convert-article.yml", """
name: Convert and merge reviewed article
on: workflow_dispatch
jobs:
  convert:
    steps:
      - uses: anthropics/claude-code-action@v1
""")
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage("app.js", "export const value = 2;\n")
        categories = {item["path"]: item["category"] for item in profile["workflows"]}
        self.assertEqual(categories[".github/workflows/quote-database-tests.yml"], "pr_validation")
        self.assertEqual(categories[".github/workflows/quality-report.yml"], "pr_validation")
        self.assertEqual(categories[".github/workflows/convert-article.yml"], "other")

    def test_supabase_migrations_are_detected_without_cli_config(self) -> None:
        self.write("supabase/migrations/001_initial_schema.sql", "select 1;\n")
        self.write("app.js", "export const value = 1;\n")
        self.commit()
        profile = self.stage(
            "supabase/migrations/001_initial_schema.sql",
            "select 2;\n",
        )
        supabase = next(item for item in profile["capabilities"] if item["kind"] == "supabase")
        self.assertTrue(supabase["affected"])
        self.assertFalse(any(item["category"] == "schema-validate" for item in profile["verification_commands"]))

    def test_preflight_detects_secrets_without_leaking_values(self) -> None:
        self.write("app.ts", "export const ok = true;\n")
        self.commit()
        fake_aws = "AKIA" + "9876543210ZYXWVU"
        fake_stripe_live = "sk_" + "live_" + "9a8b7c6d5e4f3a2b1c0d"
        fake_stripe_test = "sk_" + "test_" + "9a8b7c6d5e4f3a2b1c0d"
        self.write(
            "app.ts",
            "\n".join([
                f'const a = "{fake_aws}"; // not an example',
                f'const b = "{fake_stripe_live}";',
                f'const c = "{fake_stripe_test}";',
                'const d = "AKIAIOSFODNN7EXAMPLE";',
                'const re_calculate_total_billing_items_count = 42;',
                "",
            ]),
        )
        self.git("add", "app.ts")
        profile = discover(self.root, "staged", preflight=True)
        self.assertFalse(profile["preflight_ok"])
        types = [(item["file"], item["line"], item["type"]) for item in profile["secret_findings"]]
        self.assertEqual(types, [
            ("app.ts", 1, "aws-access-key"),
            ("app.ts", 2, "stripe-live-key"),
        ])
        serialized = json.dumps(profile)
        self.assertNotIn(fake_aws, serialized)
        self.assertNotIn(fake_stripe_live, serialized)

    def test_dotenv_detection_ignores_examples_and_deletions(self) -> None:
        self.write(".env", "SECRET=1\n")
        self.write(".env.example", "SECRET=\n")
        self.commit()
        (self.root / ".env").unlink()
        self.write(".env.example", "SECRET=placeholder\n")
        self.git("add", "-A")
        profile = discover(self.root, "staged", preflight=True)
        self.assertEqual(profile["secret_findings"], [])
        self.assertTrue(profile["preflight_ok"])

        self.write(".env.production", "TOKEN=abc\n")
        self.git("add", ".env.production")
        profile2 = discover(self.root, "staged", preflight=True)
        self.assertEqual(
            profile2["secret_findings"],
            [{"file": ".env.production", "line": 1, "type": "dotenv-file"}],
        )
        self.assertFalse(profile2["preflight_ok"])

    def test_mixed_only_blocks_preflight_without_touching_either_version(self):
        self.write("a.js", "original\n")
        self.commit()
        self.write("a.js", "staged\n")
        self.git("add", "a.js")
        self.write("a.js", "local\n")
        result = discover(self.root, "staged", preflight=True)
        self.assertTrue(result["diff_check"]["ok"])
        self.assertEqual(result["secret_findings"], [])
        self.assertEqual(result["mixed_staged_files"], ["a.js"])
        self.assertFalse(result["preflight_ok"])
        self.assertEqual(self.git("show", ":a.js").strip(), "staged")
        self.assertEqual((self.root / "a.js").read_text(), "local\n")

    def test_simplification_eligibility(self):
        self.write("a.js", "initial\n")
        self.commit()
        for count, expected in ((28, False), (29, True)):
            self.write("a.js", "run();\n" * count)
            self.assertEqual(discover(self.root, "local")["simplify_candidate"], expected)
        self.git("add", "a.js")
        self.assertFalse(discover(self.root, "staged", preflight=True)["simplify_candidate"])

    def test_diff_check_and_mixed_staged_files_and_cli_preflight_exit(self) -> None:
        self.write("app.js", "export const a = 1;\n")
        self.commit()
        self.write("app.js", "export const a = 2;   \n")
        self.git("add", "app.js")
        self.write("app.js", "export const a = 3;\n")
        script = Path(__file__).resolve().parent / "discover_repo.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--root", str(self.root), "--mode", "staged", "--preflight"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["preflight_ok"])
        self.assertFalse(payload["diff_check"]["ok"])
        self.assertEqual(payload["mixed_staged_files"], ["app.js"])

    def test_risk_tiers_and_has_pr_ci(self) -> None:
        self.write("README.md", "# Docs\n")
        self.write("src/util.ts", "export const x = 1;\n")
        self.write("src/auth.ts", "export const login = () => true;\n")
        self.write("tests/test_auth.ts", "export const t = 1;\n")
        self.write(".github/workflows/review.yml", "name: Gemini Review\non: pull_request\njobs:\n  r:\n    steps:\n      - run: echo gemini\n")
        self.commit()

        docs_profile = self.stage("README.md", "# Updated Docs\n")
        self.assertTrue(docs_profile["diff_stats"]["docs_only"])
        self.assertEqual(docs_profile["risk_tier"], "trivial")
        self.assertFalse(docs_profile["has_pr_ci"])

        self.git("reset", "--hard", "HEAD")
        test_only_auth = self.stage("tests/test_auth.ts", "export const t = 2;\n")
        self.assertEqual(test_only_auth["risk_tier"], "trivial")

        self.git("reset", "--hard", "HEAD")
        big_util = "\n".join(f"export const v{i} = {i};" for i in range(50)) + "\n"
        standard_profile = self.stage("src/util.ts", big_util)
        self.assertEqual(standard_profile["risk_tier"], "standard")
        self.assertGreater(standard_profile["diff_stats"]["non_test_loc"], 40)

        self.git("reset", "--hard", "HEAD")
        high_risk_profile = self.stage("src/auth.ts", "export const login = () => false;\n")
        self.assertEqual(high_risk_profile["risk_tier"], "high_risk")
        self.assertIn("auth-security:src/auth.ts", high_risk_profile["risk_reasons"])

        self.git("reset", "--hard", "HEAD")
        ci_profile = self.stage(
            ".github/workflows/ci.yml",
            "name: CI\non: pull_request\njobs:\n  test:\n    steps:\n      - run: npm test\n",
        )
        self.assertTrue(ci_profile["has_pr_ci"])
        self.assertEqual(ci_profile["risk_tier"], "high_risk")

    def test_diff_check_drops_echoed_source_lines_and_keeps_plus_filenames(self) -> None:
        self.write("+page.svelte", "export const ok = true;\n")
        self.commit()
        fake_aws = "AKIA" + "9876543210ZYXWVU"
        profile = self.stage("+page.svelte", f'const key = "{fake_aws}";   \n')
        self.assertFalse(profile["diff_check"]["ok"])
        self.assertEqual(profile["diff_check"]["issue_count"], 1)
        self.assertEqual(profile["diff_check"]["issues"], ["+page.svelte:1: trailing whitespace."])
        self.assertEqual(profile["secret_findings"], [{"file": "+page.svelte", "line": 1, "type": "aws-access-key"}])
        self.assertNotIn(fake_aws, json.dumps(profile))

    def test_secret_scanner_resists_plus_plus_lines_cr_and_prefix_configs(self) -> None:
        self.write("app.ts", "export const start = 1;\n")
        self.commit()
        self.git("config", "diff.mnemonicPrefix", "true")
        fake_aws = "AKIA" + "9876543210ZYXWVU"
        fake_stripe = "sk_" + "live_" + "9a8b7c6d5e4f3a2b1c0d"
        self.write(
            "app.ts",
            f"++ /dev/null\n++ {fake_aws}\nconst s = 'x\r{fake_stripe}';\n",
        )
        self.git("add", "app.ts")
        profile = discover(self.root, "staged", preflight=True)
        self.assertEqual(
            profile["secret_findings"],
            [
                {"file": "app.ts", "line": 2, "type": "aws-access-key"},
                {"file": "app.ts", "line": 3, "type": "stripe-live-key"},
            ],
        )
        self.assertNotIn(fake_aws, json.dumps(profile))
        self.assertNotIn(fake_stripe, json.dumps(profile))

    def test_non_doc_files_and_nested_high_risk_paths_and_verify_files(self) -> None:
        for path in (
            "requirements.txt", "pages/pricing.mdx", "pr/SKILL.md",
            "docs/deploy.md", "app/api/stripe/webhook/route.ts",
            "src/auth/index.ts", "src/verify_jwt.py",
        ):
            self.write(path, "initial\n")
        self.commit()

        for non_doc in ("requirements.txt", "pages/pricing.mdx", "pr/SKILL.md"):
            with self.subTest(non_doc=non_doc):
                self.git("reset", "--hard", "HEAD")
                profile = self.stage(non_doc, "changed\n")
                self.assertFalse(profile["diff_stats"]["docs_only"])
                self.assertEqual(profile["diff_stats"]["non_test_files"], 1)

        self.git("reset", "--hard", "HEAD")
        deploy_doc = self.stage("docs/deploy.md", "updated doc\n")
        self.assertTrue(deploy_doc["diff_stats"]["docs_only"])
        self.assertEqual(deploy_doc["risk_tier"], "trivial")

        for risky, expected_prefix in (
            ("app/api/stripe/webhook/route.ts", "billing-payments:"),
            ("src/auth/index.ts", "auth-security:"),
            ("src/verify_jwt.py", "auth-security:"),
        ):
            with self.subTest(risky=risky):
                self.git("reset", "--hard", "HEAD")
                profile = self.stage(risky, "updated\n")
                self.assertEqual(profile["risk_tier"], "high_risk")
                self.assertEqual(profile["diff_stats"]["non_test_files"], 1)
                self.assertTrue(
                    any(reason.startswith(expected_prefix) for reason in profile["risk_reasons"]),
                    profile["risk_reasons"],
                )

    def test_local_mode_uses_working_tree_over_stale_index_and_root_commit_diff_check(self) -> None:
        self.write("root.js", "export const bad = 1;   \n")
        self.commit()
        root_profile = discover(self.root, "commit", commit="HEAD", preflight=True)
        self.assertFalse(root_profile["diff_check"]["ok"])
        self.assertEqual(root_profile["diff_check"]["issue_count"], 1)

        fake_aws = "AKIA" + "9876543210ZYXWVU"
        self.write("root.js", f'export const k = "{fake_aws}";   \n')
        self.git("add", "root.js")
        # Fix both secret and trailing whitespace in working tree without re-staging
        self.write("root.js", "export const ok = true;\n")
        local_profile = discover(self.root, "local", preflight=True)
        self.assertTrue(local_profile["diff_check"]["ok"])
        self.assertEqual(local_profile["secret_findings"], [])
        self.assertTrue(local_profile["preflight_ok"])

    def test_coverage_scripts_bun_test_and_coverage_target_files(self) -> None:
        self.write("bun.lock", "")
        self.write("package.json", json.dumps({
            "scripts": {
                "test": "bun test",
                "test:coverage": "bun test --coverage",
            },
        }))
        self.write("vitest.config.mts", "export default {};\n")
        self.write("jest.config.cjs", "module.exports = {};\n")
        self.write("src/feature.ts", "export const a = 1;\n")
        self.write("src/types.d.ts", "export type T = string;\n")
        self.write("src/feature.test.ts", "export {};\n")
        self.write("src/deleted.ts", "export const old = 1;\n")
        self.write("README.md", "# Readme\n")
        self.commit()

        self.write("src/feature.ts", "export const a = 2;\n")
        self.write("src/types.d.ts", "export type T = number;\n")
        self.write("src/feature.test.ts", "export const t = 1;\n")
        self.write("vitest.config.mts", "export default { test: {} };\n")
        self.write("README.md", "# Updated\n")
        (self.root / "src/deleted.ts").unlink()
        self.git("add", "-A")
        profile = discover(self.root, "staged")

        self.assertEqual(profile["schema_version"], 6)
        self.assertEqual(profile["diff_stats"]["coverage_target_files"], ["src/feature.ts"])
        self.assertTrue(profile["diff_stats"]["has_executable_changes"])
        by_category = {item["category"]: item for item in profile["verification_commands"]}
        self.assertEqual(by_category["test"]["command"], "bun run test")
        self.assertEqual(by_category["test"]["safety"], "safe")
        self.assertEqual(by_category["coverage"]["command"], "bun run test:coverage")
        self.assertEqual(by_category["coverage"]["safety"], "safe")
        cap_kinds = {item["kind"] for item in profile["capabilities"]}
        self.assertIn("vitest", cap_kinds)
        self.assertIn("jest", cap_kinds)

        self.assertEqual(classify_command("test", "bun test --coverage")[0], "safe")
        self.assertEqual(classify_command("test", "bun test --update-snapshots")[0], "mutation")
        self.assertEqual(classify_command("test", "bun test -u")[0], "mutation")

        self.git("reset", "--hard", "HEAD")
        docs_only = self.stage("README.md", "# Docs only\n")
        self.assertEqual(docs_only["diff_stats"]["coverage_target_files"], [])
        self.assertFalse(docs_only["diff_stats"]["has_executable_changes"])

    def test_observability_tools_come_from_dependency_manifests(self) -> None:
        self.write("package.json", json.dumps({
            "description": "mixpanel is mentioned but not installed",
            "dependencies": {"@sentry/nextjs": "^8.0.0", "posthog-js": "^1.0.0"},
            "devDependencies": {"@opentelemetry/api": "^1.0.0"},
        }))
        self.write("apps/api/package.json", json.dumps({"dependencies": {"posthog-node": "^4.0.0"}}))
        self.write("apps/broken/package.json", "{not json")
        self.write("apps/list/package.json", "[]")
        self.write("services/worker/pyproject.toml", '[project]\ndependencies = ["sentry-sdk>=2"]\n')
        self.write("services/cli/Cargo.toml", '[dependencies]\nsentry = "0.34"\n')
        self.write("services/plain/requirements.txt", "requests==2.32.0\n")
        self.write("ios/Podfile", "pod 'Sentry', '~> 8.0'\n")
        self.write("android/build.gradle", "implementation 'io.sentry:sentry-android:7.0.0'\n")
        self.write("php/composer.json", '{"require": {"sentry/sentry-laravel": "^4.0"}}\n')
        self.write("mobile/pubspec.yaml", "dependencies:\n  posthog_flutter: ^4.0.0\n  amplitude_flutter: ^3.0.0\n")
        self.write("src/feature.ts", "export const a = 1;\n")
        self.commit()

        profile = self.stage("src/feature.ts", "export const a = 2;\n")
        self.assertEqual(profile["observability"], [
            {"tool": "amplitude", "evidence": ["mobile/pubspec.yaml"]},
            {"tool": "opentelemetry", "evidence": ["package.json"]},
            {"tool": "posthog", "evidence": [
                "apps/api/package.json", "mobile/pubspec.yaml", "package.json",
            ]},
            {"tool": "sentry", "evidence": [
                "android/build.gradle", "ios/Podfile", "package.json", "php/composer.json",
                "services/cli/Cargo.toml", "services/worker/pyproject.toml",
            ]},
        ])
        preflight = discover(self.root, "staged", preflight=True)
        self.assertNotIn("observability", preflight)

        self.git("reset", "--hard", "HEAD")
        bare = tempfile.TemporaryDirectory()
        self.addCleanup(bare.cleanup)
        bare_root = Path(bare.name)
        subprocess.run(["git", "init", "-q", "-b", "main", str(bare_root)], check=True)
        (bare_root / "package.json").write_text(json.dumps({"dependencies": {"react": "^19.0.0"}}))
        self.assertEqual(discover(bare_root, "local")["observability"], [])

    def test_describe_schema_matches_runtime_fields_and_runs_outside_git_repo(self) -> None:
        self.write("src/app.py", "X = 1\n")
        self.commit()
        full = self.stage("src/app.py", "X = 2\n")
        preflight = discover(self.root, "staged", preflight=True)

        schema = describe_schema()
        self.assertEqual(schema["schema_version"], full["schema_version"])
        self.assertEqual(set(schema["preflight_fields"]), set(preflight))
        self.assertEqual(set(schema["full_fields"]), set(full))
        self.assertEqual(set(schema["diff_stats_fields"]), set(full["diff_stats"]))
        self.assertEqual(
            set(schema["command_classes"]),
            {"safe", "safe_expensive", "contextual", "mutation", "unavailable"},
        )
        self.assertTrue(schema["mode_proof_requirements"]["branch"]["coverage_verified_head_required"])
        self.assertFalse(schema["mode_proof_requirements"]["commit"]["coverage_verified_head_required"])
        self.assertFalse(schema["mode_proof_requirements"]["staged"]["coverage_verified_head_required"])
        self.assertFalse(schema["mode_proof_requirements"]["local"]["coverage_verified_head_required"])

        # CLI --describe works even when --root is not a git repository
        non_git = tempfile.TemporaryDirectory()
        self.addCleanup(non_git.cleanup)
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = discover_main(["--root", non_git.name, "--describe", "--pretty"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buf.getvalue()), schema)


if __name__ == "__main__":
    unittest.main()
