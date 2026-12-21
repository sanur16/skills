#!/usr/bin/env python3
"""Verify PR merge-readiness proof: exact reviewed HEAD, clean worktree, tests, and coverage gate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

CODE_REVIEW_SCRIPTS = Path(__file__).resolve().parents[2] / "code-review" / "scripts"
if str(CODE_REVIEW_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CODE_REVIEW_SCRIPTS))

from check_proof import check_proof  # noqa: E402


def check_pr_proof(
    start: Path,
    *,
    expected_head: str | None,
    base: str | None = None,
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
    allowed_skips: int = 0,
) -> dict[str, Any]:
    return check_proof(
        start,
        mode="branch",
        pr=True,
        base=base,
        expected_head=expected_head,
        discovery_path=discovery_path,
        coverage_json_path=coverage_json_path,
        coverage_evidence_path=coverage_evidence_path,
        coverage_reports=coverage_reports,
        require_coverage=require_coverage,
        junit_paths=junit_paths,
        test_json_paths=test_json_paths,
        tests_passed=tests_passed,
        tests_failed=tests_failed,
        tests_skipped=tests_skipped,
        require_tests=True,
        allowed_skips=allowed_skips,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Path inside the Git repository")
    parser.add_argument("--base", help="Explicit PR base ref (default: auto-detected origin/HEAD or main)")
    parser.add_argument("--expected-head", help="Reviewed commit SHA that must match current HEAD")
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
    parser.add_argument("--allowed-skips", type=int, default=0, help="Maximum permitted skipped tests (default: 0)")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = check_pr_proof(
            Path(args.root),
            expected_head=args.expected_head,
            base=args.base,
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
            allowed_skips=args.allowed_skips,
        )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(result, indent=2 if args.pretty else None, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
