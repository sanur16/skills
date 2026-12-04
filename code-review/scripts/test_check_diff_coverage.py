#!/usr/bin/env python3

from __future__ import annotations

import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_diff_coverage import (
    _coverage_pct,
    _has_executable_changed_lines,
    _parse_unified_diff_added_lines,
    check_diff_coverage,
    main,
    parse_report,
)
from discover_repo import RepoView


class DiffCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, path: str, content: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def commit(self, message: str = "fixture") -> None:
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", message], check=True)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, text=True,
            stdout=subprocess.PIPE,
        ).stdout

    def test_lcov_100_percent_and_missing_line_and_branch_failures(self) -> None:
        self.write("src/math.ts", "export function f(x: number) {\n  return x;\n}\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "src/math.ts",
            "export function f(x: number) {\n"
            "  if (x > 0) {\n"
            "    return x;\n"
            "  }\n"
            "  return -x;\n"
            "}\n",
        )
        self.commit("feat")

        with tempfile.TemporaryDirectory() as report_dir:
            passing = Path(report_dir) / "pass.lcov"
            passing.write_text(
                "\n".join([
                    "TN:",
                    "",
                    "DA:99,1",
                    f"SF:{(self.root / 'src/math.ts').resolve()}",
                    "FN:1,f",
                    "DA:1,1",
                    "DA:2,2",
                    "DA:2,1",
                    "DA:3,1",
                    "DA:5,1",
                    "BRDA:2,0,0,1",
                    "BRDA:2,0,0,0",
                    "BRDA:2,0,1,1",
                    "LF:4",
                    "LH:4",
                    "end_of_record",
                    "",
                ]),
                encoding="utf-8",
            )
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[passing])
            self.assertTrue(res["passed"])
            self.assertEqual(res["summary"]["line_coverage_pct"], 100.0)
            self.assertEqual(res["summary"]["branch_coverage_pct"], 100.0)
            self.assertEqual(res["reports"][0]["format"], "lcov")

            failing = Path(report_dir) / "fail.lcov"
            failing.write_text(
                "\n".join([
                    "SF:./src/math.ts",
                    "DA:2,1",
                    "DA:3,1",
                    "DA:5,0",
                    "BRDA:2,0,0,1",
                    "BRDA:2,0,1,-",
                    "end_of_record",
                ]),
                encoding="utf-8",
            )
            res_fail = check_diff_coverage(self.root, mode="branch", base="main", reports=[failing])
            self.assertFalse(res_fail["passed"])
            self.assertEqual(res_fail["files"][0]["uncovered_lines"], [5])
            self.assertEqual(res_fail["files"][0]["uncovered_branches"], [{"line": 2, "branch": "0:1"}])
            self.assertEqual(len(res_fail["failure_reasons"]), 2)

    def test_coverage_py_json_merging_and_excluded_lines(self) -> None:
        self.write("app.py", "def f(x):\n    return x\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "app.py",
            "def f(x):\n"
            "    if x > 0:\n"
            "        return x\n"
            "    return 0\n",
        )
        self.commit("feat")

        with tempfile.TemporaryDirectory() as report_dir:
            rep_a = Path(report_dir) / "a.json"
            rep_b = Path(report_dir) / "b.json"
            rep_a.write_text(json.dumps({
                "files": {
                    "app.py": {
                        "executed_lines": [1, 2, 3],
                        "missing_lines": [4],
                        "excluded_lines": [],
                        "executed_branches": [[2, 3]],
                        "missing_branches": [[2, 4]],
                    },
                },
            }), encoding="utf-8")
            rep_b.write_text(json.dumps({
                "files": {
                    "app.py": {
                        "executed_lines": [1, 2, 4],
                        "missing_lines": [3],
                        "excluded_lines": [],
                        "executed_branches": [[2, 4]],
                        "missing_branches": [[2, 3]],
                    },
                },
            }), encoding="utf-8")
            merged = check_diff_coverage(self.root, mode="branch", base="main", reports=[rep_a, rep_b])
            self.assertTrue(merged["passed"])
            self.assertEqual(merged["summary"]["line_coverage_pct"], 100.0)
            self.assertEqual(merged["summary"]["branch_coverage_pct"], 100.0)

            rep_excl = Path(report_dir) / "excl.json"
            rep_excl.write_text(json.dumps({
                "files": {
                    "app.py": {
                        "executed_lines": [1, 2, 3],
                        "missing_lines": [],
                        "excluded_lines": [4],
                        "executed_branches": [[2, 3]],
                        "missing_branches": [],
                    },
                },
            }), encoding="utf-8")
            blocked = check_diff_coverage(self.root, mode="branch", base="main", reports=[rep_excl])
            self.assertFalse(blocked["passed"])
            self.assertEqual(blocked["summary"]["excluded_changed_lines_count"], 1)
            allowed = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[rep_excl], allow_exclusions=True,
            )
            self.assertTrue(allowed["passed"])

    def test_istanbul_json_statements_functions_and_branches(self) -> None:
        self.write("src/util.js", "export const v = 1;\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "src/util.js",
            "export function run(flag) {\n"
            "  return flag ? 1 : 2;\n"
            "}\n"
            "export function unused() {\n"
            "  return 3;\n"
            "}\n",
        )
        self.commit("feat")

        with tempfile.TemporaryDirectory() as report_dir:
            report = Path(report_dir) / "coverage-final.json"
            report.write_text(json.dumps({
                "meta": "ignored-non-dict",
                "src/util.js": {
                    "path": "src/util.js",
                    "statementMap": {
                        "0": {"start": {"line": 2}, "end": {"line": 2}},
                        "1": {"start": {"line": 5}, "end": {"line": 5}},
                    },
                    "s": {"0": 1, "1": 1},
                    "fnMap": {
                        "0": {"decl": {"start": {"line": 1}}},
                        "1": {"loc": {"start": {"line": 4}}},
                    },
                    "f": {"0": 1, "1": 0},
                    "branchMap": {
                        "0": {"line": 2, "locations": [{"start": {"line": 2}}, {"start": {"line": 2}}]},
                        "1": {"locations": [{"start": {"line": 2}}]},
                    },
                    "b": {"0": [1, 0], "1": [1]},
                },
            }), encoding="utf-8")
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[report])
            self.assertFalse(res["passed"])
            self.assertEqual(res["reports"][0]["format"], "istanbul_json")
            self.assertEqual(res["files"][0]["uncovered_lines"], [4])
            self.assertEqual(res["files"][0]["uncovered_branches"], [{"line": 2, "branch": "0:1"}])

            # Cover fn already in statementMap with hits > 0 and empty istanbul JSON
            report_ok = Path(report_dir) / "ok.json"
            report_ok.write_text(json.dumps({
                "src/util.js": {
                    "statementMap": {
                        "0": {"start": {"line": 1}},
                        "1": {"start": {"line": 2}},
                        "2": {"start": {"line": 4}},
                        "3": {"start": {"line": 5}},
                    },
                    "s": {"0": 1, "1": 1, "2": 1, "3": 1},
                    "fnMap": {
                        "0": {"decl": {"start": {"line": 1}}},
                        "1": {"decl": {"start": {"line": 4}}},
                    },
                    "f": {"0": 1, "1": 1},
                    "branchMap": {
                        "0": {"line": 2, "locations": [{"start": {"line": 2}}, {"start": {"line": 2}}]},
                    },
                    "b": {"0": [1, 1]},
                },
            }), encoding="utf-8")
            res_ok = check_diff_coverage(self.root, mode="branch", base="main", reports=[report_ok])
            self.assertTrue(res_ok["passed"])

            empty_istanbul = Path(report_dir) / "empty.json"
            empty_istanbul.write_text("{}", encoding="utf-8")
            res_empty = check_diff_coverage(self.root, mode="branch", base="main", reports=[empty_istanbul])
            self.assertFalse(res_empty["passed"])
            self.assertEqual(res_empty["unreported_files"], ["src/util.js"])

    def test_cobertura_xml_with_sources_and_condition_coverage(self) -> None:
        self.write("apps/api/src/svc.ts", "export const a = 1;\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "apps/api/src/svc.ts",
            "export function check(x: number) {\n"
            "  return x > 0 ? 1 : 0;\n"
            "}\n",
        )
        self.commit("feat")

        with tempfile.TemporaryDirectory() as report_dir:
            xml_path = Path(report_dir) / "cobertura.xml"
            src_root = (self.root / "apps/api").resolve()
            xml_path.write_text(
                f"""<?xml version="1.0" ?>
                <coverage>
                  <sources>
                    <source>{src_root}</source>
                  </sources>
                  <packages>
                    <package name="api">
                      <classes>
                        <class name="nofile" />
                        <class filename="src/svc.ts">
                          <lines>
                            <line number="1" hits="1" branch="false"/>
                            <line number="2" hits="1" branch="true" condition-coverage="50% (1/2)"/>
                            <line number="2" hits="2" branch="true" condition-coverage="100% (2/2)"/>
                          </lines>
                        </class>
                        <class filename="src/other.ts">
                          <lines>
                            <line number="1" hits="1" branch="true" condition-coverage="malformed"/>
                          </lines>
                        </class>
                      </classes>
                    </package>
                  </packages>
                </coverage>
                """,
                encoding="utf-8",
            )
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[xml_path])
            self.assertTrue(res["passed"])
            self.assertEqual(res["reports"][0]["format"], "cobertura_xml")
            self.assertEqual(res["summary"]["branch_coverage_pct"], 100.0)

    def test_go_coverprofile_root_and_nested_modules_and_else_brace(self) -> None:
        self.write("go.mod", "module example.com/root\n")
        self.write("invalid/go.mod", "// no module directive\n")
        self.write("sub/go.mod", "module example.com/root/sub\n")
        self.write("pkg/calc.go", "package pkg\n")
        self.write("sub/work.go", "package sub\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "pkg/calc.go",
            "package pkg\n"
            "func Abs(x int) int {\n"
            "    if x < 0 {\n"
            "        return -x\n"
            "    } else {\n"
            "        return x\n"
            "    }\n"
            "}\n",
        )
        self.write(
            "sub/work.go",
            "package sub\n"
            "func One() int {\n"
            "    return 1\n"
            "}\n",
        )
        self.commit("feat")

        with tempfile.TemporaryDirectory() as report_dir:
            cov = Path(report_dir) / "coverage.out"
            cov.write_text(
                "\n".join([
                    "mode: set",
                    "",
                    "example.com/root/pkg/calc.go:2.21,3.14 1 1",
                    "example.com/root/pkg/calc.go:3.14,5.2 1 0",
                    "example.com/root/pkg/calc.go:5.8,7.2 1 1",
                    "example.com/root/sub/work.go:2.16,4.2 1 1",
                ]),
                encoding="utf-8",
            )
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[cov])
            self.assertFalse(res["passed"])
            self.assertEqual(res["reports"][0]["format"], "go_coverprofile")
            by_file = {item["file"]: item for item in res["files"]}
            self.assertEqual(by_file["pkg/calc.go"]["uncovered_lines"], [3, 4])
            self.assertEqual(by_file["sub/work.go"]["uncovered_lines"], [])
            self.assertIsNone(res["summary"]["branch_coverage_pct"])

    def test_monorepo_report_ancestor_unique_and_ambiguous_suffix_resolution(self) -> None:
        self.write("apps/web/src/a.ts", "export const a = 1;\n")
        self.write("apps/api/src/index.ts", "export const x = 1;\n")
        self.write("apps/admin/src/index.ts", "export const y = 1;\n")
        self.write("packages/core/lib/uniq.ts", "export const u = 1;\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("apps/web/src/a.ts", "export const a = 2;\n")
        self.write("apps/api/src/index.ts", "export const x = 2;\n")
        self.write("apps/admin/src/index.ts", "export const y = 2;\n")
        self.write("packages/core/lib/uniq.ts", "export const u = 2;\n")
        self.commit("feat")

        # Report placed inside apps/web/coverage/lcov.info resolves src/a.ts via ancestor dir;
        # lib/uniq.ts resolves via unique suffix; src/index.ts is ambiguous so stays unreported.
        in_repo_report = self.write(
            "apps/web/coverage/lcov.info",
            "\n".join([
                "SF:src/a.ts",
                "DA:1,1",
                "end_of_record",
                "SF:lib/uniq.ts",
                "DA:1,1",
                "end_of_record",
                "SF:src/index.ts",
                "DA:1,1",
                "end_of_record",
            ]),
        )
        res = check_diff_coverage(self.root, mode="branch", base="main", reports=[in_repo_report])
        self.assertFalse(res["passed"])
        self.assertEqual(res["unreported_files"], ["apps/admin/src/index.ts", "apps/api/src/index.ts"])

    def test_unreported_non_executable_files_vs_executable_and_syntax_error(self) -> None:
        self.write("src/types.ts", "// base\n")
        self.write("src/doc.py", '"""base"""\ndef helper():\n    """old"""\n    return 1\n')
        self.write("src/broken.py", "x = 1\n")
        self.write("src/plain.js", "const a = 1;\n")
        self.write("src/script.rb", "x = 1\n")
        self.commit("base")
        self.git("switch", "-c", "feature")

        # Pure TypeScript types, comments, and multi-line interfaces + Python docstrings only
        self.write(
            "src/types.ts",
            "// header comment\n"
            "/* block\n"
            "   comment */\n"
            "import type Single from './single';\n"
            "import type {\n"
            "  Foo,\n"
            "} from './foo';\n"
            "export type Alias = string;\n"
            "export interface User {\n"
            "  id: string;\n"
            "  nested: {\n"
            "    name: string;\n"
            "  };\n"
            "}\n",
        )
        self.write("src/doc.py", '"""updated docstring only"""\ndef helper():\n    """new doc"""\n    return 1\n# comment\n')
        self.write(
            "src/plain.js",
            "const a = 1;\n"
            "// just a comment\n"
            "/* inline block */ // trailing\n",
        )
        self.write("src/script.rb", "x = 1\n# ruby comment\n")
        self.commit("non-exec-only")

        res = check_diff_coverage(self.root, mode="branch", base="main", reports=[])
        self.assertTrue(res["passed"])
        self.assertEqual(res["unreported_files"], [])

        # String literal containing /* must not swallow following executable line; broken python fails closed
        self.write(
            "src/plain.js",
            'const a = "a/*b\\"";\n'
            "export const b = 2;\n",
        )
        self.write("src/broken.py", "def broken(:\n")
        self.commit("exec-added")
        res_fail = check_diff_coverage(self.root, mode="branch", base="main", reports=[])
        self.assertFalse(res_fail["passed"])
        self.assertEqual(res_fail["unreported_files"], ["src/broken.py", "src/plain.js"])
        self.assertIn("no coverage report provided", res_fail["failure_reasons"][0])

        # Missing file in view fails closed
        view = RepoView.create(self.root, "branch", "HEAD")
        self.assertTrue(_has_executable_changed_lines(view, "does/not/exist.py", {1}))

    def test_coverage_ignore_pragmas_exclude_globs_and_non_applicable_diffs(self) -> None:
        self.write("README.md", "# Docs\n")
        self.write("src/app.py", "def f():\n    return 1\n")
        self.write("gen/client.ts", "export const g = 1;\n")
        self.commit("base")
        self.git("switch", "-c", "feature")

        # Docs-only diff: applicable=False, passed=True with no reports
        self.write("README.md", "# Updated Docs\n")
        self.commit("docs")
        docs_res = check_diff_coverage(self.root, mode="branch", base="main")
        self.assertFalse(docs_res["applicable"])
        self.assertTrue(docs_res["passed"])

        # Add ignore pragma + generated file excluded via --exclude
        self.write(
            "src/app.py",
            "def f():\n"
            "    return 2  # pragma: no cover\n",
        )
        self.write("gen/client.ts", "export const g = 2;\n")
        self.commit("pragma")
        with tempfile.TemporaryDirectory() as report_dir:
            rep = Path(report_dir) / "cov.json"
            rep.write_text(json.dumps({
                "files": {"src/app.py": {"executed_lines": [1, 2], "missing_lines": []}},
            }), encoding="utf-8")
            blocked = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[rep], exclude_globs=["gen/*"],
            )
            self.assertFalse(blocked["passed"])
            self.assertEqual(blocked["excluded_by_arg"], ["gen/client.ts"])
            self.assertEqual(
                blocked["coverage_exclusions"],
                [{"file": "src/app.py", "line": 2, "pragma": "pragma-no-cover"}],
            )
            allowed = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[rep],
                exclude_globs=["gen/*"], allow_exclusions=True,
            )
            self.assertTrue(allowed["passed"])

    def test_modes_staged_local_unborn_commit_and_root_commit(self) -> None:
        # Unborn HEAD local mode (staged + unstaged + untracked)
        self.write("a.py", "A = 1\n")
        self.git("add", "a.py")
        self.write("a.py", "A = 1\nB = 2\n")
        self.write("untracked.py", "U = 1\n")
        self.write("untracked_no_nl.py", "V = 2")
        with tempfile.TemporaryDirectory() as report_dir:
            rep = Path(report_dir) / "cov.json"
            rep.write_text(json.dumps({
                "files": {
                    "a.py": {"executed_lines": [1, 2], "missing_lines": []},
                    "untracked.py": {"executed_lines": [1], "missing_lines": []},
                    "untracked_no_nl.py": {"executed_lines": [1], "missing_lines": []},
                },
            }), encoding="utf-8")
            unborn_local = check_diff_coverage(self.root, mode="local", reports=[rep])
            self.assertTrue(unborn_local["passed"])

            # Root commit mode
            self.commit("root")
            root_commit = check_diff_coverage(self.root, mode="commit", commit="HEAD", reports=[rep])
            self.assertTrue(root_commit["passed"])

            # Local mode with HEAD + staged mode + non-root commit mode + default_base auto
            self.git("switch", "-c", "feature")
            self.write("a.py", "A = 1\nB = 2\nC = 3\n")
            rep2 = Path(report_dir) / "cov2.json"
            rep2.write_text(json.dumps({
                "files": {"a.py": {"executed_lines": [1, 2, 3], "missing_lines": []}},
            }), encoding="utf-8")
            self.assertTrue(check_diff_coverage(self.root, mode="local", reports=[rep2])["passed"])
            self.git("add", "a.py")
            self.assertTrue(check_diff_coverage(self.root, mode="staged", reports=[rep2])["passed"])
            self.commit("second")
            self.assertTrue(check_diff_coverage(self.root, mode="commit", commit="HEAD", reports=[rep2])["passed"])
            self.assertTrue(check_diff_coverage(self.root, mode="branch", reports=[rep2])["passed"])

    def test_rounding_guard_unified_diff_edge_cases_and_errors(self) -> None:
        exact, display = _coverage_pct(29999, 30000)
        self.assertLess(exact, 100.0)
        self.assertEqual(display, 99.99)
        self.assertEqual(_coverage_pct(0, 0), (100.0, 100.0))

        # Unified diff helper edge cases: deleted file, stray hunk without header, mid-hunk no-newline, no-prefix
        parsed: dict[str, dict[int, str]] = {}
        patch_text = "\n".join([
            "@@ -0,0 +1,1 @@",
            "+ignored_without_file",
            "diff --git a/del.py b/del.py",
            "--- a/del.py",
            "+++ /dev/null",
            "@@ -1,1 +0,0 @@",
            "-gone",
            "diff --git a/x.py b/x.py",
            "--- a/x.py",
            "+++ x.py",
            "@@ -1,2 +1,2 @@",
            " ctx",
            "-old",
            "\\ No newline at end of file",
            "+new",
        ])
        _parse_unified_diff_added_lines(patch_text, parsed)
        self.assertEqual(parsed, {"x.py": {2: "new"}})

        with self.assertRaisesRegex(ValueError, "Unsupported mode"):
            check_diff_coverage(self.root, mode="bogus")

        # Unrecognized/corrupt report errors
        with tempfile.TemporaryDirectory() as report_dir:
            cases = [
                ("empty.lcov", ""),
                ("bad_json.json", '{"unexpected": 1}'),
                ("bad_covpy.json", '{"files": {"a.py": "not-a-dict"}}'),
                ("bad_xml.xml", "<coverage><broken"),
                ("wrong_xml.xml", "<junit/>"),
                ("bad_go.out", "mode: set\nnot-a-valid-go-line\n"),
                ("unknown.txt", "just some random text\n"),
            ]
            for name, content in cases:
                p = Path(report_dir) / name
                p.write_text(content, encoding="utf-8")
                with self.subTest(name=name):
                    with self.assertRaises(ValueError):
                        parse_report(p)

        # Missing base error in branch mode
        with patch("check_diff_coverage.default_base", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Unable to determine branch base"):
                check_diff_coverage(self.root, mode="branch")

    def test_cli_main_exit_codes_and_entrypoint(self) -> None:
        self.write("README.md", "# Docs\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("README.md", "# Updated\n")
        self.commit("docs")

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--root", str(self.root), "--mode", "branch", "--base", "main", "--pretty"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(buf.getvalue())["passed"])

        # Exit 1 on missing report for executable file
        self.write("src/new.py", "X = 1\n")
        self.commit("exec")
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            code1 = main(["--root", str(self.root), "--mode", "branch", "--base", "main"])
        self.assertEqual(code1, 1)
        self.assertFalse(json.loads(buf1.getvalue())["passed"])

        # Exit 2 on missing report file error
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            code2 = main([
                "--root", str(self.root), "--mode", "branch", "--base", "main",
                "--report", str(self.root / "missing.lcov"),
            ])
        self.assertEqual(code2, 2)
        self.assertIn("error", json.loads(buf2.getvalue()))

        # Exercise __main__ entrypoint directly
        script = Path(__file__).resolve().parent / "check_diff_coverage.py"
        with patch.object(sys, "argv", [str(script), "--root", str(self.root), "--mode", "branch", "--base", "main"]):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    runpy.run_path(str(script), run_name="__main__")
        self.assertEqual(cm.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
