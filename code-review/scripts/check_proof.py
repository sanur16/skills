#!/usr/bin/env python3
"""Verify mode-specific review and PR proof (target identity, coverage gate, and test pass/skip results)."""

from __future__ import annotations

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from check_diff_coverage import check_diff_coverage
from discover_repo import (
    changed_files,
    default_base,
    git,
    git_bytes,
    git_root,
    mixed_staged_files,
    worktree_divergence,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_junit_xml(path: Path) -> dict[str, int]:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise ValueError(f"Invalid JUnit XML {path}: {error}") from error

    tag = _strip_ns(root.tag)
    if tag == "testsuite":
        suites = [root]
    elif tag == "testsuites":
        suites = [el for el in root if _strip_ns(el.tag) == "testsuite"]
    else:
        raise ValueError(f"Unrecognized JUnit XML root tag <{root.tag}> in {path}")

    total = failed = errors = skipped = 0
    for suite in suites:
        cases = [el for el in suite.iter() if _strip_ns(el.tag) == "testcase"]
        if cases:
            for case in cases:
                total += 1
                child_tags = {_strip_ns(child.tag) for child in case}
                if "failure" in child_tags:
                    failed += 1
                elif "error" in child_tags:
                    errors += 1
                elif "skipped" in child_tags:
                    skipped += 1
        else:
            total += int(suite.attrib.get("tests", "0"))
            failed += int(suite.attrib.get("failures", "0"))
            errors += int(suite.attrib.get("errors", "0"))
            skipped += int(suite.attrib.get("skipped", "0"))

    passed = max(0, total - failed - errors - skipped)
    return {"total": total, "passed": passed, "failed": failed, "errors": errors, "skipped": skipped}


def _nonneg_int(data: dict[str, Any], key: str, default: int = 0) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"Expected non-negative integer for {key!r}")
    return value


def _parse_test_json(path: Path) -> dict[str, int]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError(f"Test JSON must be an object: {path}")

    # Vitest / Jest JSON output
    if "numTotalTests" in data:
        total = _nonneg_int(data, "numTotalTests")
        passed = _nonneg_int(data, "numPassedTests")
        failed = _nonneg_int(data, "numFailedTests")
        skipped = _nonneg_int(data, "numPendingTests") + _nonneg_int(data, "numTodoTests")
        errors = _nonneg_int(data, "numRuntimeErrorTestSuites")
        return {"total": total, "passed": passed, "failed": failed, "errors": errors, "skipped": skipped}

    # pytest-json-report
    if isinstance(data.get("summary"), dict) and any(
        key in data["summary"] for key in ("total", "passed", "failed", "collected")
    ):
        summary = data["summary"]
        passed = _nonneg_int(summary, "passed")
        failed = _nonneg_int(summary, "failed")
        errors = _nonneg_int(summary, "error") + _nonneg_int(summary, "errors")
        skipped = _nonneg_int(summary, "skipped") + _nonneg_int(summary, "xfailed")
        total = _nonneg_int(summary, "total", passed + failed + errors + skipped)
        return {"total": total, "passed": passed, "failed": failed, "errors": errors, "skipped": skipped}

    # Generic summary object
    if any(key in data for key in ("passed", "failed", "errors", "skipped", "total")):
        passed = _nonneg_int(data, "passed")
        failed = _nonneg_int(data, "failed")
        errors = _nonneg_int(data, "errors")
        skipped = _nonneg_int(data, "skipped")
        total = _nonneg_int(data, "total", passed + failed + errors + skipped)
        return {"total": total, "passed": passed, "failed": failed, "errors": errors, "skipped": skipped}

    raise ValueError(f"Unrecognized test summary JSON format: {path}")


def _aggregate_tests(
    junit_paths: list[Path],
    test_json_paths: list[Path],
    tests_passed: int | None,
    tests_failed: int | None,
    tests_skipped: int | None,
) -> tuple[bool, dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    totals = {"total": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}

    for path in junit_paths:
        counts = _parse_junit_xml(path)
        sources.append({"source": str(path), "format": "junit_xml", **counts})
        for key in totals:
            totals[key] += counts[key]

    for path in test_json_paths:
        counts = _parse_test_json(path)
        sources.append({"source": str(path), "format": "test_json", **counts})
        for key in totals:
            totals[key] += counts[key]

    if tests_passed is not None or tests_failed is not None or tests_skipped is not None:
        for name, value in (
            ("tests_passed", tests_passed),
            ("tests_failed", tests_failed),
            ("tests_skipped", tests_skipped),
        ):
            if value is not None and value < 0:
                raise ValueError(f"{name} must be non-negative")
        passed = tests_passed or 0
        failed = tests_failed or 0
        skipped = tests_skipped or 0
        counts = {
            "total": passed + failed + skipped,
            "passed": passed,
            "failed": failed,
            "errors": 0,
            "skipped": skipped,
        }
        sources.append({"source": "cli_counts", "format": "counts", **counts})
        for key in totals:
            totals[key] += counts[key]

    return bool(sources), {**totals, "sources": sources}


def check_proof(
    start: Path,
    mode: str = "branch",
    *,
    pr: bool = False,
    base: str | None = None,
    commit: str = "HEAD",
    expected_head: str | None = None,
    expected_commit: str | None = None,
    expected_index_fingerprint: str | None = None,
    discovery_path: Path | None = None,
    coverage_json_path: Path | None = None,
    coverage_evidence_path: Path | None = None,
    coverage_reports: list[Path] | None = None,
    require_coverage: bool = False,
    junit_paths: list[Path] | None = None,
    test_json_paths: list[Path] | None = None,
    tests_passed: int | None = None,
    tests_failed: int | None = None,
    tests_skipped: int | None = None,
    require_tests: bool = False,
    allowed_skips: int = 0,
) -> dict[str, Any]:
    if mode not in ("branch", "commit", "staged", "local"):
        raise ValueError(f"Unsupported mode: {mode}")
    if allowed_skips < 0:
        raise ValueError("allowed_skips must be non-negative")
    if coverage_json_path and (coverage_reports or coverage_evidence_path):
        raise ValueError("Pass either --coverage-json or --coverage-evidence/--coverage-report, not both")

    root = git_root(start)
    failure_reasons: list[str] = []
    head = git(root, "rev-parse", "HEAD", allow_failure=True).strip() or None
    selected_base: str | None = base
    resolved_commit: str | None = None
    index_fingerprint: str | None = None
    live_divergence: list[str] = []
    live_mixed: list[str] = []

    if pr and mode != "branch":
        failure_reasons.append(f"PR proof requires --mode branch (got {mode})")

    # 1. Mode-specific git target and freshness checks
    if mode == "branch":
        if not head:
            failure_reasons.append("branch mode requires a valid HEAD commit")
        selected_base = base or default_base(root)
        if not selected_base:
            failure_reasons.append("branch mode requires a base ref (pass --base)")
        if pr and not expected_head:
            failure_reasons.append(
                "PR proof requires --expected-head <reviewed-sha> to bind proof to the reviewed commit"
            )
        if expected_head and head != expected_head:
            failure_reasons.append(
                f"current HEAD ({head}) does not match expected reviewed commit ({expected_head})"
            )
        if head:
            live_divergence = worktree_divergence(root, "branch", head)
            if live_divergence:
                failure_reasons.append(
                    f"working tree diverges from HEAD in {len(live_divergence)} file(s)"
                )
    elif mode == "commit":
        resolved_commit = git(root, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        if expected_commit and resolved_commit != expected_commit:
            failure_reasons.append(
                f"target commit ({resolved_commit}) does not match expected commit ({expected_commit})"
            )
        live_divergence = worktree_divergence(root, "commit", resolved_commit)
        if live_divergence:
            failure_reasons.append(
                f"working tree diverges from target commit {resolved_commit} in {len(live_divergence)} file(s)"
            )
    elif mode == "staged":
        index_fingerprint = hashlib.sha256(git_bytes(root, "ls-files", "--stage", "-z")).hexdigest()
        staged_paths, _ = changed_files(root, "staged", base, commit)
        live_mixed = mixed_staged_files(root, "staged", staged_paths)
        if live_mixed:
            failure_reasons.append(
                f"mixed staged and unstaged changes in {len(live_mixed)} file(s)"
            )
        if expected_index_fingerprint and index_fingerprint != expected_index_fingerprint:
            failure_reasons.append(
                f"staged index fingerprint ({index_fingerprint}) does not match expected ({expected_index_fingerprint})"
            )

    # 2. Optional discovery JSON verification
    discovery_summary: dict[str, Any] | None = None
    if discovery_path is not None:
        discovery = json.loads(discovery_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(discovery, dict):
            raise ValueError(f"Discovery JSON must be an object: {discovery_path}")
        discovery_summary = {
            "mode": discovery.get("mode"),
            "evidence_source": discovery.get("evidence_source"),
            "preflight_ok": discovery.get("preflight_ok"),
        }
        if discovery.get("mode") != mode:
            failure_reasons.append(
                f"discovery mode ({discovery.get('mode')}) does not match requested mode ({mode})"
            )
        if discovery.get("preflight_ok") is not True:
            failure_reasons.append("discovery preflight_ok is not true")
        if discovery.get("secret_findings"):
            failure_reasons.append("discovery reported secret_findings")
        if not isinstance(discovery.get("diff_check"), dict) or discovery["diff_check"].get("ok") is not True:
            failure_reasons.append("discovery diff_check is not ok")
        if mode == "branch":
            if not discovery.get("head") or discovery.get("head") != head:
                failure_reasons.append(
                    f"discovery head ({discovery.get('head')}) does not match current HEAD ({head})"
                )
            if discovery.get("worktree_divergence"):
                failure_reasons.append("discovery reported worktree_divergence in branch mode")
        elif mode == "commit":
            if not discovery.get("commit") or discovery.get("commit") != resolved_commit:
                failure_reasons.append(
                    f"discovery commit ({discovery.get('commit')}) does not match target commit ({resolved_commit})"
                )
            if discovery.get("worktree_divergence"):
                failure_reasons.append("discovery reported worktree_divergence in commit mode")
        elif mode == "staged":
            if not discovery.get("index_fingerprint") or discovery.get("index_fingerprint") != index_fingerprint:
                failure_reasons.append(
                    "discovery index_fingerprint does not match current staged index"
                )
            if discovery.get("mixed_staged_files"):
                failure_reasons.append("discovery reported mixed_staged_files in staged mode")
        elif mode == "local":
            if discovery.get("evidence_source") != "working-tree":
                failure_reasons.append(
                    f"local mode discovery must use evidence_source 'working-tree' (got {discovery.get('evidence_source')})"
                )

    # 3. Coverage gate verification (mode-specific identity)
    cov_result: dict[str, Any] | None = None
    if coverage_evidence_path is not None or coverage_reports:
        cov_result = check_diff_coverage(
            root,
            mode=mode,
            base=selected_base if mode == "branch" else base,
            commit=commit,
            reports=coverage_reports or [],
            evidence=coverage_evidence_path,
            require_evidence=coverage_evidence_path is not None,
        )
    elif coverage_json_path is not None:
        loaded = json.loads(coverage_json_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Coverage JSON must be an object: {coverage_json_path}")
        cov_result = loaded
    elif require_coverage:
        failure_reasons.append(
            "coverage proof is required but none of --coverage-evidence, --coverage-json, or --coverage-report was provided"
        )

    coverage_summary: dict[str, Any] | None = None
    if cov_result is not None:
        thresholds = cov_result.get("thresholds") if isinstance(cov_result.get("thresholds"), dict) else {}
        coverage_summary = {
            "mode": cov_result.get("mode"),
            "passed": cov_result.get("passed"),
            "applicable": cov_result.get("applicable"),
            "evidence_verified": cov_result.get("evidence_verified"),
            "verified_head": cov_result.get("verified_head"),
            "commit": cov_result.get("commit"),
            "thresholds": thresholds,
        }
        if cov_result.get("mode") != mode:
            failure_reasons.append(
                f"coverage mode ({cov_result.get('mode')}) does not match requested mode ({mode})"
            )
        if cov_result.get("passed") is not True:
            reasons = cov_result.get("failure_reasons")
            if isinstance(reasons, list) and reasons:
                failure_reasons.extend(f"coverage: {item}" for item in reasons)
            else:
                failure_reasons.append("diff coverage gate did not pass")
        if thresholds.get("min_line") != 100.0 or thresholds.get("min_branch") != 100.0:
            failure_reasons.append(
                f"coverage thresholds were relaxed below 100% ({thresholds})"
            )
        if cov_result.get("excluded_by_arg"):
            failure_reasons.append("coverage proof used --exclude globs")
        if cov_result.get("coverage_exclusions"):
            failure_reasons.append("coverage proof contains coverage-ignore pragmas")
        if cov_result.get("worktree_divergence"):
            failure_reasons.append("coverage proof reported worktree_divergence")

        # Mode-specific coverage proof identity (verified_head is branch-mode only)
        if mode == "branch":
            if cov_result.get("applicable") is not False and cov_result.get("evidence_verified") is not True:
                failure_reasons.append(
                    "branch mode coverage proof requires a verified evidence manifest (--coverage-evidence from record_coverage_evidence.py)"
                )
            verified_head = cov_result.get("verified_head")
            if not verified_head:
                failure_reasons.append(
                    "branch mode coverage proof is missing verified_head (diagnostic, unverified, or relaxed run)"
                )
            elif verified_head != head:
                failure_reasons.append(
                    f"coverage verified_head ({verified_head}) does not match current HEAD ({head})"
                )
            elif expected_head and verified_head != expected_head:
                failure_reasons.append(
                    f"coverage verified_head ({verified_head}) does not match expected commit ({expected_head})"
                )
        elif mode == "commit":
            cov_commit = cov_result.get("commit")
            if not cov_commit or cov_commit != resolved_commit:
                failure_reasons.append(
                    f"commit mode coverage commit ({cov_commit}) does not match target commit ({resolved_commit})"
                )

    # 4. Test pass/skip verification
    has_tests, test_summary = _aggregate_tests(
        junit_paths or [],
        test_json_paths or [],
        tests_passed,
        tests_failed,
        tests_skipped,
    )
    if not has_tests:
        if require_tests or pr:
            failure_reasons.append(
                "test proof is required but no test results were provided (--junit, --test-json, or --tests-passed)"
            )
    else:
        if test_summary["total"] <= 0:
            failure_reasons.append("test suite reported zero executed tests")
        if test_summary["failed"] > 0:
            failure_reasons.append(f"{test_summary['failed']} failed test(s) reported")
        if test_summary["errors"] > 0:
            failure_reasons.append(f"{test_summary['errors']} test error(s) reported")
        if test_summary["skipped"] > allowed_skips:
            failure_reasons.append(
                f"{test_summary['skipped']} unexpected skipped test(s) exceed allowed limit ({allowed_skips})"
            )

    return {
        "schema_version": 1,
        "root": str(root),
        "mode": mode,
        "pr": pr,
        "passed": not failure_reasons,
        "head": head,
        "base": selected_base if mode == "branch" else base,
        "expected_head": expected_head,
        "commit": resolved_commit,
        "expected_commit": expected_commit,
        "index_fingerprint": index_fingerprint,
        "expected_index_fingerprint": expected_index_fingerprint,
        "worktree_divergence": live_divergence,
        "mixed_staged_files": live_mixed,
        "discovery": discovery_summary,
        "coverage": coverage_summary,
        "tests": test_summary if has_tests else None,
        "failure_reasons": failure_reasons,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Path inside the Git repository")
    parser.add_argument("--mode", choices=("branch", "commit", "staged", "local"), default="branch")
    parser.add_argument(
        "--pr", action="store_true",
        help="Enforce PR merge-readiness proof (branch mode, --expected-head, clean worktree, tests)",
    )
    parser.add_argument("--base", help="Explicit branch/PR base ref")
    parser.add_argument("--commit", default="HEAD", help="Commit to inspect in commit mode")
    parser.add_argument("--expected-head", help="Expected reviewed HEAD SHA (branch/PR mode)")
    parser.add_argument("--expected-commit", help="Expected commit SHA (commit mode)")
    parser.add_argument("--expected-index-fingerprint", help="Expected staged index SHA-256 (staged mode)")
    parser.add_argument("--discovery", type=Path, help="Path to JSON output from discover_repo.py")
    parser.add_argument("--coverage-json", type=Path, help="Path to JSON output from check_diff_coverage.py")
    parser.add_argument(
        "--coverage-evidence", type=Path,
        help="Path to coverage evidence manifest JSON from record_coverage_evidence.py",
    )
    parser.add_argument(
        "--coverage-report", action="append", default=[], type=Path,
        help="Coverage report path to verify live via check_diff_coverage.py (repeatable)",
    )
    parser.add_argument("--require-coverage", action="store_true", help="Fail if no coverage proof is provided")
    parser.add_argument("--junit", action="append", default=[], type=Path, help="JUnit XML test report (repeatable)")
    parser.add_argument("--test-json", action="append", default=[], type=Path, help="JSON test summary (repeatable)")
    parser.add_argument("--tests-passed", type=int, help="Explicit passing test count")
    parser.add_argument("--tests-failed", type=int, help="Explicit failing test count")
    parser.add_argument("--tests-skipped", type=int, help="Explicit skipped test count")
    parser.add_argument("--require-tests", action="store_true", help="Fail if no test results are provided")
    parser.add_argument("--allowed-skips", type=int, default=0, help="Maximum permitted skipped tests (default: 0)")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = check_proof(
            Path(args.root),
            mode=args.mode,
            pr=args.pr,
            base=args.base,
            commit=args.commit,
            expected_head=args.expected_head,
            expected_commit=args.expected_commit,
            expected_index_fingerprint=args.expected_index_fingerprint,
            discovery_path=args.discovery,
            coverage_json_path=args.coverage_json,
            coverage_evidence_path=args.coverage_evidence,
            coverage_reports=args.coverage_report or None,
            require_coverage=args.require_coverage,
            junit_paths=args.junit or None,
            test_json_paths=args.test_json or None,
            tests_passed=args.tests_passed,
            tests_failed=args.tests_failed,
            tests_skipped=args.tests_skipped,
            require_tests=args.require_tests,
            allowed_skips=args.allowed_skips,
        )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(result, indent=2 if args.pretty else None, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
