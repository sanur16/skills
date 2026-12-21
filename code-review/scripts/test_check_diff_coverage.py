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
            self.assertFalse(res["evidence_verified"])
            self.assertIsNone(res["verified_head"])
            self.assertEqual(res["evidence_errors"], [])
            required_missing = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[passing], require_evidence=True,
            )
            self.assertFalse(required_missing["passed"])
            self.assertFalse(required_missing["evidence_verified"])
            self.assertIsNone(required_missing["verified_head"])
            self.assertTrue(required_missing["evidence_errors"])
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
            self.assertEqual(res_fail["files"][0]["uncovered_branches"], [{"line": 2, "branch": "2:0:1"}])
            self.assertEqual(len(res_fail["failure_reasons"]), 2)

            # Empty LCOV record for changed executable file must fail as unreported
            empty_rec = Path(report_dir) / "empty-rec.lcov"
            empty_rec.write_text("SF:src/math.ts\nLF:0\nLH:0\nend_of_record\n", encoding="utf-8")
            res_empty = check_diff_coverage(self.root, mode="branch", base="main", reports=[empty_rec])
            self.assertFalse(res_empty["passed"])
            self.assertEqual(res_empty["unreported_files"], ["src/math.ts"])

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

            # Empty coverage.py entry must fail as unreported
            rep_empty = Path(report_dir) / "empty.json"
            rep_empty.write_text(json.dumps({
                "files": {"app.py": {"executed_lines": [], "missing_lines": []}},
            }), encoding="utf-8")
            res_empty = check_diff_coverage(self.root, mode="branch", base="main", reports=[rep_empty])
            self.assertFalse(res_empty["passed"])
            self.assertEqual(res_empty["unreported_files"], ["app.py"])

    def test_istanbul_json_arm_lines_sparse_entries_and_empty_records(self) -> None:
        self.write(
            "src/util.js",
            "export function handle(kind) {\n"
            "  switch (kind) {\n"
            "    case 'a':\n"
            "      return 1;\n"
            "    default:\n"
            "      return 0;\n"
            "  }\n"
            "}\n",
        )
        self.commit("base")
        self.git("switch", "-c", "feature")
        # Add a new case arm on lines 5-6 without touching the switch header on line 2
        self.write(
            "src/util.js",
            "export function handle(kind) {\n"
            "  switch (kind) {\n"
            "    case 'a':\n"
            "      return 1;\n"
            "    case 'b':\n"
            "      return 2;\n"
            "    default:\n"
            "      return 0;\n"
            "  }\n"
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
                        "0": {"start": {"line": 6}},
                        "1": {"start": {"line": 12}},
                    },
                    "s": {"0": 1, "1": 1},
                    "fnMap": {
                        "0": {"decl": {"start": {"line": 1}}},
                        "1": {"loc": {"start": {"line": 11}}},
                        "2": {"decl": {}},
                    },
                    "f": {"0": 1, "1": 0, "2": 0},
                    "branchMap": {
                        # owner line 2 is unchanged, new case arm on line 5 has 0 hits -> must fail!
                        "0": {
                            "line": 2,
                            "locations": [
                                {"start": {"line": 3}},
                                {"start": {"line": 5}},
                                {},  # sparse implicit arm
                            ],
                        },
                        # loc without top-level line, plus non-dict/missing-line arms
                        "1": {
                            "loc": {"start": {"line": 6}},
                            "locations": [None, {"start": None}, {"start": {"line": None}}],
                        },
                        # empty anchors arm -> skipped cleanly
                        "2": {"locations": [{}]},
                    },
                    "b": {"0": [1, 0, 1], "1": [1, 1, 1], "2": [0]},
                },
            }), encoding="utf-8")
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[report])
            self.assertFalse(res["passed"])
            self.assertEqual(res["reports"][0]["format"], "istanbul_json")
            self.assertEqual(res["files"][0]["uncovered_lines"], [11])
            self.assertEqual(res["files"][0]["uncovered_branches"], [{"line": 5, "branch": "0:1"}])

            # Passing Istanbul JSON (fn already in statementMap with hits > 0)
            report_ok = Path(report_dir) / "ok.json"
            report_ok.write_text(json.dumps({
                "src/util.js": {
                    "statementMap": {
                        "0": {"start": {"line": 6}},
                        "1": {"start": {"line": 11}},
                        "2": {"start": {"line": 12}},
                    },
                    "s": {"0": 1, "1": 1, "2": 1},
                    "fnMap": {"0": {"decl": {"start": {"line": 11}}}},
                    "f": {"0": 1},
                    "branchMap": {
                        "0": {"line": 2, "locations": [{"start": {"line": 3}}, {"start": {"line": 5}}]},
                    },
                    "b": {"0": [1, 1]},
                },
            }), encoding="utf-8")
            res_ok = check_diff_coverage(self.root, mode="branch", base="main", reports=[report_ok])
            self.assertTrue(res_ok["passed"])

            # Empty Istanbul JSON and empty per-file Istanbul entry must both fail as unreported
            empty_istanbul = Path(report_dir) / "empty.json"
            empty_istanbul.write_text("{}", encoding="utf-8")
            res_empty = check_diff_coverage(self.root, mode="branch", base="main", reports=[empty_istanbul])
            self.assertFalse(res_empty["passed"])
            self.assertEqual(res_empty["unreported_files"], ["src/util.js"])

            empty_entry = Path(report_dir) / "empty-entry.json"
            empty_entry.write_text(json.dumps({"src/util.js": {"statementMap": {}, "s": {}}}), encoding="utf-8")
            res_empty_entry = check_diff_coverage(self.root, mode="branch", base="main", reports=[empty_entry])
            self.assertFalse(res_empty_entry["passed"])
            self.assertEqual(res_empty_entry["unreported_files"], ["src/util.js"])

            # Branch-only changed line (no statementMap entry on changed line 5) must still set applicable=True
            branch_only_uncovered = Path(report_dir) / "branch-only-uncovered.json"
            branch_only_uncovered.write_text(json.dumps({
                "src/util.js": {
                    "statementMap": {"0": {"start": {"line": 4}}},
                    "s": {"0": 1},
                    "branchMap": {
                        "0": {"line": 2, "locations": [{"start": {"line": 3}}, {"start": {"line": 5}}]},
                    },
                    "b": {"0": [1, 0]},
                },
            }), encoding="utf-8")
            res_br_only = check_diff_coverage(self.root, mode="branch", base="main", reports=[branch_only_uncovered])
            self.assertTrue(res_br_only["applicable"])
            self.assertFalse(res_br_only["passed"])
            self.assertEqual(res_br_only["summary"]["changed_executable_lines_total"], 0)
            self.assertEqual(res_br_only["summary"]["changed_branches_total"], 1)

    def test_cobertura_xml_plain_and_namespaced_with_sources_and_conditions(self) -> None:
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
            src_root = (self.root / "apps/api").resolve()
            for name, ns_attr in (
                ("cobertura.xml", ""),
                ("cobertura-ns.xml", ' xmlns="http://cobertura.sourceforge.net/xml/coverage-04.dtd"'),
            ):
                xml_path = Path(report_dir) / name
                xml_path.write_text(
                    f"""<?xml version="1.0" ?>
                    <coverage{ns_attr}>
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
                with self.subTest(name=name):
                    res = check_diff_coverage(self.root, mode="branch", base="main", reports=[xml_path])
                    self.assertTrue(res["passed"])
                    self.assertEqual(res["reports"][0]["format"], "cobertura_xml")
                    self.assertEqual(res["summary"]["branch_coverage_pct"], 100.0)

    def test_go_coverprofile_indented_else_brace_and_nested_modules(self) -> None:
        self.write("go.mod", "module example.com/root\n")
        self.write("invalid/go.mod", "// no module directive\n")
        self.write("sub/go.mod", "module example.com/root/sub\n")
        self.write(
            "pkg/calc.go",
            "package pkg\n"
            "func Abs(x int) int {\n"
            "\tif x < 0 {\n"
            "\t\treturn -x\n"
            "\t} else {\n"
            "\t\treturn x\n"
            "\t}\n"
            "}\n",
        )
        self.write("sub/work.go", "package sub\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        # Modify ONLY the covered else body (line 6) and a new multi-line statement in sub/work.go
        self.write(
            "pkg/calc.go",
            "package pkg\n"
            "func Abs(x int) int {\n"
            "\tif x < 0 {\n"
            "\t\treturn -x\n"
            "\t} else {\n"
            "\t\treturn x + 0\n"
            "\t}\n"
            "}\n",
        )
        self.write(
            "sub/work.go",
            "package sub\n"
            "func One() int {\n"
            "\treturn 1 +\n"
            "\t\t0\n"
            "}\n",
        )
        self.commit("else-only")

        with tempfile.TemporaryDirectory() as report_dir:
            # Realistic gofmt tab-indented columns: "\t} else {" has end_col=3;
            # uncovered if-branch (3.12,5.3) must NOT bleed onto line 5 or fail covered line 6!
            cov = Path(report_dir) / "coverage.out"
            cov.write_text(
                "\n".join([
                    "mode: set",
                    "",
                    "example.com/root/pkg/calc.go:2.21,3.12 1 1",
                    "example.com/root/pkg/calc.go:3.12,5.3 1 0",
                    "example.com/root/pkg/calc.go:5.9,7.3 1 1",
                    "example.com/root/sub/work.go:2.16,4.4 1 1",
                    "example.com/root/nonexistent/gone.go:1.1,2.2 1 1",
                    "example.com/root/nonexistent/gone2.go:1.1,2.9 1 1",
                    "example.com/root/nonexistent/one.go:1.1,1.9 1 1",
                    "/outside/repo/external.go:1.1,2.2 1 1",
                ]),
                encoding="utf-8",
            )
            res_else = check_diff_coverage(self.root, mode="branch", base="main", reports=[cov])
            self.assertTrue(res_else["passed"])
            self.assertEqual(res_else["reports"][0]["format"], "go_coverprofile")
            self.assertIsNone(res_else["summary"]["branch_coverage_pct"])

            # Now also modify line 4 inside the uncovered if-branch -> must fail on line 4
            self.write(
                "pkg/calc.go",
                "package pkg\n"
                "func Abs(x int) int {\n"
                "\tif x < 0 {\n"
                "\t\treturn -x - 0\n"
                "\t} else {\n"
                "\t\treturn x + 0\n"
                "\t}\n"
                "}\n",
            )
            self.commit("if-changed")
            res_if = check_diff_coverage(self.root, mode="branch", base="main", reports=[cov])
            self.assertFalse(res_if["passed"])
            by_file = {item["file"]: item for item in res_if["files"]}
            self.assertEqual(by_file["pkg/calc.go"]["uncovered_lines"], [4])

    def test_monorepo_path_resolution_prevents_cross_package_hijacking(self) -> None:
        self.write("apps/web/src/index.ts", "export const web = 1;\n")
        self.write("apps/api/src/index.ts", "export const api = 1;\n")
        self.write("apps/web/src/a.ts", "export const a = 1;\n")
        self.write("packages/core/lib/uniq.ts", "export const u = 1;\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        # Modify apps/api/src/index.ts (untested!), apps/web/src/a.ts, and packages/core/lib/uniq.ts;
        # leave apps/web/src/index.ts UNCHANGED.
        self.write("apps/api/src/index.ts", "export const api = 2;\n")
        self.write("apps/web/src/a.ts", "export const a = 2;\n")
        self.write("packages/core/lib/uniq.ts", "export const u = 2;\n")
        self.commit("feat")

        # 1) Report inside apps/web/coverage/lcov.info with SF:src/index.ts resolves to unchanged
        #    apps/web/src/index.ts and must NOT credit apps/api/src/index.ts!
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
        self.assertEqual(res["unreported_files"], ["apps/api/src/index.ts"])
        # Untracked report file on disk must NOT trigger worktree_divergence failure
        self.assertEqual(res["worktree_divergence"], [])

        # 2) Report in /tmp with ambiguous SF:src/index.ts must fail closed even when only one
        #    package's src/index.ts was changed!
        with tempfile.TemporaryDirectory() as report_dir:
            tmp_report = Path(report_dir) / "lcov.info"
            tmp_report.write_text(
                "\n".join([
                    "SF:apps/web/src/a.ts",
                    "DA:1,1",
                    "end_of_record",
                    "SF:lib/uniq.ts",
                    "DA:1,1",
                    "end_of_record",
                    "SF:src/index.ts",
                    "DA:1,1",
                    "end_of_record",
                ]),
                encoding="utf-8",
            )
            res_tmp = check_diff_coverage(self.root, mode="branch", base="main", reports=[tmp_report])
            self.assertFalse(res_tmp["passed"])
            self.assertEqual(res_tmp["unreported_files"], ["apps/api/src/index.ts"])

    def test_worktree_divergence_fails_closed_for_dirty_target_file(self) -> None:
        self.write("src/app.py", "X = 1\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("src/app.py", "X = 2\n")
        self.commit("feat")
        # Dirty src/app.py on disk after committing
        self.write("src/app.py", "X = 3\n")
        with tempfile.TemporaryDirectory() as report_dir:
            rep = Path(report_dir) / "cov.json"
            rep.write_text(json.dumps({
                "files": {"src/app.py": {"executed_lines": [1], "missing_lines": []}},
            }), encoding="utf-8")
            res = check_diff_coverage(self.root, mode="branch", base="main", reports=[rep])
            self.assertFalse(res["passed"])
            self.assertEqual(res["worktree_divergence"], ["src/app.py"])
            self.assertIn("differ between working tree and frozen branch target", res["failure_reasons"][0])

    def test_unreported_non_executable_files_ts_edge_cases_and_syntax_error(self) -> None:
        self.write("src/types.ts", "// base\n")
        self.write("src/doc.py", '"""base"""\ndef helper():\n    """old"""\n    return 1\n')
        self.write("src/broken.py", "x = 1\n")
        self.write("src/plain.js", "const a = 1;\n")
        self.write("src/script.rb", "x = 1\n")
        self.commit("base")
        self.git("switch", "-c", "feature")

        # Pure TS types (multi-line union, multi-line interface extends, arrow fn type, escaped quote)
        # + Python docstrings + JS/Ruby comments only -> applicable=False, passed=True!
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
            "export type Fn = (x: string) => number;\n"
            'export type Escaped = "a\\\\\\"{";\n'
            "export type Status =\n"
            '  | "pending"\n'
            '  | "active";\n'
            "export interface Admin\n"
            "  extends User {\n"
            "  role: string;\n"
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
        self.assertFalse(res["applicable"])
        self.assertTrue(res["passed"])
        self.assertEqual(res["unreported_files"], [])

        # String literal containing "{" in TS type must NOT hide subsequent untested function;
        # no-semicolon union followed by function must ALSO fail closed!
        self.write(
            "src/types.ts",
            'export type OpenBrace = "{";\n'
            "export type NoSemi =\n"
            '  | "a"\n'
            "export function untested() { return 1; }\n",
        )
        self.write(
            "src/plain.js",
            'const a = "a/*b\\"";\n'
            "export const b = 2;\n",
        )
        self.write("src/broken.py", "def broken(:\n")
        self.commit("exec-added")
        res_fail = check_diff_coverage(self.root, mode="branch", base="main", reports=[])
        self.assertTrue(res_fail["applicable"])
        self.assertFalse(res_fail["passed"])
        self.assertEqual(res_fail["unreported_files"], ["src/broken.py", "src/plain.js", "src/types.ts"])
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

        # Unrecognized/corrupt report errors (all must raise ValueError cleanly)
        with tempfile.TemporaryDirectory() as report_dir:
            cases = [
                ("empty.lcov", ""),
                ("bad_lcov_da.lcov", "SF:a.py\nDA:1\nend_of_record\n"),
                ("bad_lcov_brda.lcov", "SF:a.py\nBRDA:1,0\nend_of_record\n"),
                ("bad_json.json", '{"unexpected": 1}'),
                ("bad_covpy.json", '{"files": {"a.py": "not-a-dict"}}'),
                ("bad_covpy_arc.json", '{"files": {"a.py": {"executed_branches": [[1]]}}}'),
                ("bad_istanbul_stmt.json", '{"a.js": {"statementMap": {"0": {}}, "s": {"0": 1}}}'),
                ("bad_istanbul_null.json", '{"a.js": {"statementMap": null, "s": {}}}'),
                ("bad_istanbul_path.json", '{"a.js": {"path": 123, "statementMap": {}, "s": {}}}'),
                ("bad_xml.xml", "<coverage><broken"),
                ("bad_cobertura_line.xml", '<coverage><packages><package><classes><class filename="a.py"><lines><line hits="1"/></lines></class></classes></package></packages></coverage>'),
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
