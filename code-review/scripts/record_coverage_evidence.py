#!/usr/bin/env python3
"""Run a test and coverage command on a fixed commit and record a fingerprinted evidence manifest."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from check_diff_coverage import (
    EVIDENCE_SCHEMA_VERSION,
    _discover_go_modules,
    _normalize_report_path,
    _report_rel_ancestors,
    canonical_report_path,
    file_fingerprint,
    parse_report_text,
)
from discover_repo import (
    RepoView,
    changed_files,
    default_base,
    git,
    git_root,
)

TRANSIENT_ARTIFACT_PARTS = frozenset({"__pycache__"})


def _is_transient_untracked_artifact(rel_path: str) -> bool:
    path = Path(rel_path)
    if any(part in TRANSIENT_ARTIFACT_PARTS for part in path.parts):
        return True
    name = path.name
    return name.endswith(".pyc") or name == ".coverage" or name.startswith(".coverage.")


def _dirty_worktree_paths(
    root: Path,
    ignored_paths: set[Path],
    *,
    ignore_transient_artifacts: bool,
) -> list[str]:
    output = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    tokens = output.split("\0")
    dirty: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        status = entry[:2]
        rel_path = entry[3:]
        # Renamed/copied entries emit an additional NUL-terminated source path.
        if "R" in status or "C" in status:
            idx += 1
        if status == "??":
            resolved = (root / rel_path).resolve()
            if resolved in ignored_paths:
                continue
            if ignore_transient_artifacts and _is_transient_untracked_artifact(rel_path):
                continue
        dirty.append(rel_path)
    return sorted(dict.fromkeys(dirty))


def _snapshot_report_state(report_path: Path) -> tuple[bool, int | None, int | None, int | None, int | None, str | None]:
    if not report_path.is_file():
        return False, None, None, None, None, None
    st = report_path.stat()
    _, digest, size_bytes = file_fingerprint(report_path)
    return True, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, size_bytes, digest


def _atomic_write_json(target: Path, payload: dict[str, Any], pretty: bool = True) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2 if pretty else None, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def record_coverage_evidence(
    start: Path,
    command: list[str],
    reports: list[Path],
    output: Path,
    *,
    cwd: Path | None = None,
    base: str | None = None,
    allow_dirty: bool = False,
    pretty: bool = True,
) -> dict[str, Any]:
    if not command:
        raise ValueError("Provide the test and coverage command after '--'")
    if not reports:
        raise ValueError("Provide at least one --report path to fingerprint")

    unique_reports: list[Path] = []
    seen_reports: set[Path] = set()
    for report_path in reports:
        resolved_rep = report_path.resolve()
        if resolved_rep not in seen_reports:
            seen_reports.add(resolved_rep)
            unique_reports.append(report_path)
    reports = unique_reports

    root = git_root(start)
    run_cwd = (cwd if cwd is not None else root).resolve()
    git_head_before = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    git_tree_before = git(root, "rev-parse", "--verify", "HEAD^{tree}").strip()

    ignored_untracked = {path.resolve() for path in [*reports, output]}
    dirty_before = _dirty_worktree_paths(root, ignored_untracked, ignore_transient_artifacts=False)
    if dirty_before and not allow_dirty:
        sample = ", ".join(dirty_before[:5])
        raise RuntimeError(
            f"Working tree has uncommitted changes ({sample}). "
            "Commit changes before recording merge coverage evidence, or pass --allow-dirty for diagnostics."
        )

    pre_snapshots = {report_path: _snapshot_report_state(report_path) for report_path in reports}

    completed = subprocess.run(
        command,
        cwd=str(run_cwd),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        tail = f": {detail[-1]}" if detail else ""
        raise RuntimeError(
            f"Coverage command exited with status {completed.returncode}{tail}"
        )

    git_head_after = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    git_tree_after = git(root, "rev-parse", "--verify", "HEAD^{tree}").strip()
    if git_head_after != git_head_before or git_tree_after != git_tree_before:
        raise RuntimeError("Repository HEAD changed while the coverage command ran")

    dirty_after = _dirty_worktree_paths(root, ignored_untracked, ignore_transient_artifacts=True)
    dirty_paths = sorted(set(dirty_before) | set(dirty_after))
    if dirty_paths and not allow_dirty:
        sample = ", ".join(dirty_paths[:5])
        raise RuntimeError(
            f"Coverage command left uncommitted working tree changes ({sample}). "
            "Keep tests clean before recording merge coverage evidence."
        )

    view = RepoView.create(root, "commit", git_head_after)
    root_prefixes = tuple(dict.fromkeys([
        f"{root.as_posix().rstrip('/')}/",
        f"{root.resolve().as_posix().rstrip('/')}/",
    ]))
    go_modules = _discover_go_modules(view)

    report_entries: list[dict[str, Any]] = []
    tested_files: set[str] = set()
    for report_path in reports:
        if not report_path.is_file():
            raise RuntimeError(f"Expected coverage report was not created by the command: {report_path}")
        pre_existed, pre_ino, pre_mtime_ns, pre_ctime_ns, pre_size, pre_sha = pre_snapshots[report_path]
        post_st = report_path.stat()
        raw_bytes, post_sha, post_size = file_fingerprint(report_path)
        if (
            pre_existed
            and post_st.st_ino == pre_ino
            and post_st.st_mtime_ns == pre_mtime_ns
            and post_st.st_ctime_ns == pre_ctime_ns
            and post_size == pre_size
            and post_sha == pre_sha
        ):
            raise RuntimeError(
                f"Coverage report already existed and was not updated by the command: {report_path}. "
                "Run a command that writes fresh coverage output."
            )
        fmt, raw_files, source_roots = parse_report_text(
            raw_bytes.decode("utf-8", errors="replace"), report_path,
        )
        rel_dirs = _report_rel_ancestors(report_path, root)
        for raw_file in raw_files:
            resolved = _normalize_report_path(
                raw_file, root_prefixes, source_roots, go_modules, rel_dirs, view.files,
            )
            tested_files.add(resolved)
        report_entries.append({
            "path": canonical_report_path(report_path, root),
            "resolved_path": str(report_path.resolve()),
            "format": fmt,
            "sha256": post_sha,
            "size_bytes": post_size,
        })

    selected_base = base or default_base(root)
    branch_changed: list[str] = []
    if selected_base:
        branch_changed, _ = changed_files(root, "branch", selected_base, "HEAD")

    try:
        rel_cwd = run_cwd.relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_cwd = str(run_cwd)

    manifest: dict[str, Any] = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "root": str(root),
        "git_head": git_head_after,
        "git_tree": git_tree_after,
        "git_dirty": bool(dirty_paths),
        "dirty_paths": dirty_paths,
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cwd": rel_cwd or ".",
        "command": list(command),
        "exit_code": 0,
        "base": selected_base,
        "changed_files": branch_changed,
        "tested_files": sorted(tested_files),
        "reports": report_entries,
    }
    _atomic_write_json(output, manifest, pretty=pretty)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        usage="%(prog)s [--root DIR] [--cwd DIR] [--base REF] --report PATH ... --output PATH [--allow-dirty] [--pretty] -- COMMAND...",
    )
    parser.add_argument("--root", default=".", help="Path inside the Git repository")
    parser.add_argument("--cwd", help="Working directory for running the command (defaults to repo root)")
    parser.add_argument("--base", help="Explicit branch/PR base ref for recording changed_files")
    parser.add_argument(
        "--report", action="append", default=[],
        help="Coverage report path produced by the command. Repeatable.",
    )
    parser.add_argument("--output", required=True, help="Output path for the evidence manifest JSON")
    parser.add_argument(
        "--allow-dirty", action="store_true",
        help="Record diagnostic evidence on a dirty working tree (git_dirty remains true and fails merge verification)",
    )
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute after '--'")
    args = parser.parse_args(argv)

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    try:
        manifest = record_coverage_evidence(
            Path(args.root),
            cmd,
            [Path(item) for item in args.report],
            Path(args.output),
            cwd=Path(args.cwd) if args.cwd else None,
            base=args.base,
            allow_dirty=args.allow_dirty,
            pretty=args.pretty,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"recorded": False, "error": str(error)}))
        return 1

    print(json.dumps(manifest, indent=2 if args.pretty else None, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
