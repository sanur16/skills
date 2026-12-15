#!/usr/bin/env python3
"""Verify 100% diff-scoped line and branch coverage against coverage reports without mutation."""

from __future__ import annotations

import argparse
import ast
import dis
import fnmatch
import json
import posixpath
import re
import types
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from discover_repo import (
    RepoView,
    _commit_parent,
    _deleted_paths,
    _head_exists,
    _iter_untracked_text_files,
    default_base,
    git,
    git_bytes,
    git_root,
    is_coverage_target_path,
    walk_files,
    worktree_divergence,
)

HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
GO_COVER_LINE_RE = re.compile(r"^(.+):(\d+)\.(\d+),(\d+)\.(\d+)\s+\d+\s+(\d+)$")
GO_MODULE_RE = re.compile(r"^\s*module\s+([^\s]+)", re.M)
COBERTURA_COND_RE = re.compile(r"\((\d+)/(\d+)\)")
TS_EXTENSIONS = frozenset({".ts", ".tsx", ".mts", ".cts"})
HASH_COMMENT_EXTENSIONS = frozenset({".py", ".rb", ".php"})
TS_TYPE_START_RE = re.compile(
    r"^(?:export\s+)?(?:declare\s+)?(?:interface|type)\s+[A-Za-z_$][\w$]*\b"
)
TS_TYPE_IMPORT_EXPORT_RE = re.compile(
    r"^(?:import\s+type(?:\s+|\{)|export\s+type\s*(?:\{|\*))"
)
TS_CONTINUES_AFTER_RE = re.compile(r"(?:[=|&,:(<{]|\bextends)$")
TS_CONTINUES_BEFORE_RE = re.compile(r"^(?:[|&?:}>)]|\bextends\b)")
COVERAGE_PRAGMA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pragma-no-cover", re.compile(r"#\s*pragma:\s*no\s+(?:cover|branch)\b", re.I)),
    ("istanbul-ignore", re.compile(r"(?://|/\*)\s*istanbul\s+ignore\b", re.I)),
    ("v8-ignore", re.compile(r"(?://|/\*)\s*v8\s+ignore\b", re.I)),
    ("c8-ignore", re.compile(r"(?://|/\*)\s*c8\s+ignore\b", re.I)),
    ("node-coverage-ignore", re.compile(r"(?://|/\*)\s*node:coverage\s+(?:disable|ignore)\b", re.I)),
    ("lcov-excl", re.compile(r"(?://|/\*|#)\s*(?:LCOV|GCOVR)_EXCL_(?:LINE|START|BR_LINE|BR_START)\b")),
    ("rust-coverage-off", re.compile(r"#\[[^\]]*(?:coverage\(off\)|tarpaulin::skip)")),
)


@dataclass
class FileCoverage:
    lines: dict[int, int] = field(default_factory=dict)
    excluded_lines: set[int] = field(default_factory=set)
    branches: dict[str, tuple[frozenset[int], int]] = field(default_factory=dict)
    go_blocks: list[tuple[int, int, int, int]] = field(default_factory=list)


def _set_max(mapping: dict[Any, int], key: Any, value: int) -> None:
    prev = mapping.get(key)
    mapping[key] = value if prev is None else max(prev, value)


def _set_branch_max(
    branches: dict[str, tuple[frozenset[int], int]],
    branch_id: str,
    anchor_lines: frozenset[int],
    hits: int,
) -> None:
    prev = branches.get(branch_id)
    if prev is None:
        branches[branch_id] = (anchor_lines, hits)
    else:
        branches[branch_id] = (prev[0] | anchor_lines, max(prev[1], hits))


def merge_file_coverage(target: FileCoverage, incoming: FileCoverage) -> None:
    for line_no, hits in incoming.lines.items():
        _set_max(target.lines, line_no, hits)
    target.excluded_lines.update(incoming.excluded_lines)
    for branch_id, (anchor_lines, hits) in incoming.branches.items():
        _set_branch_max(target.branches, branch_id, anchor_lines, hits)


def _coverage_pct(covered: int, total: int) -> tuple[float, float]:
    if total == 0:
        return 100.0, 100.0
    exact = (covered / total) * 100.0
    display = round(exact, 2)
    if covered < total and display >= 100.0:
        display = 99.99
    return exact, display


def _parse_unified_diff_added_lines(patch: str, target: dict[str, dict[int, str]]) -> None:
    current_file: str | None = None
    line_no = 0
    remaining_old = 0
    remaining_new = 0
    for raw_line in patch.split("\n"):
        if remaining_old > 0 or remaining_new > 0:
            if raw_line.startswith("+"):
                if current_file is not None:
                    target.setdefault(current_file, {})[line_no] = raw_line[1:]
                line_no += 1
                remaining_new = max(0, remaining_new - 1)
            elif raw_line.startswith("-"):
                remaining_old = max(0, remaining_old - 1)
            elif raw_line.startswith(" "):
                line_no += 1
                remaining_old = max(0, remaining_old - 1)
                remaining_new = max(0, remaining_new - 1)
            continue

        if raw_line.startswith("diff --git "):
            current_file = None
            continue
        if raw_line.startswith("+++ "):
            target_path = raw_line[4:]
            if target_path == "/dev/null":
                current_file = None
            else:
                current_file = target_path[2:] if target_path.startswith("b/") else target_path
            continue
        hunk_match = HUNK_RE.match(raw_line)
        if hunk_match:
            remaining_old = int(hunk_match.group(1)) if hunk_match.group(1) is not None else 1
            line_no = int(hunk_match.group(2))
            remaining_new = int(hunk_match.group(3)) if hunk_match.group(3) is not None else 1


def collect_changed_lines(
    root: Path, mode: str, base: str | None, commit_ref: str | None, commit_parent: str | None,
) -> dict[str, dict[int, str]]:
    diff_common = (
        "-c", "core.quotepath=false",
        "-c", "diff.mnemonicPrefix=false",
        "-c", "diff.noprefix=false",
        "diff", "-U0", "--no-renames", "--no-ext-diff", "--no-textconv",
    )

    def raw_git_text(*args: str) -> str:
        return git_bytes(root, *args).decode("utf-8", errors="surrogateescape")

    added: dict[str, dict[int, str]] = {}
    if mode == "staged":
        _parse_unified_diff_added_lines(raw_git_text(*diff_common, "--cached"), added)
    elif mode == "local":
        if _head_exists(root):
            _parse_unified_diff_added_lines(raw_git_text(*diff_common, "HEAD"), added)
        else:
            _parse_unified_diff_added_lines(raw_git_text(*diff_common, "--cached"), added)
            _parse_unified_diff_added_lines(raw_git_text(*diff_common), added)
        for rel_path, raw in _iter_untracked_text_files(root):
            text_lines = raw.decode("utf-8", errors="replace").split("\n")
            if text_lines and text_lines[-1] == "":
                text_lines = text_lines[:-1]
            added[rel_path] = {idx: line for idx, line in enumerate(text_lines, start=1)}
    elif mode == "branch":
        _parse_unified_diff_added_lines(raw_git_text(*diff_common, f"{base}...HEAD"), added)
    elif mode == "commit":
        assert commit_ref is not None
        if commit_parent:
            patch = raw_git_text(*diff_common, commit_parent, commit_ref)
        else:
            patch = raw_git_text(
                "-c", "core.quotepath=false",
                "-c", "diff.mnemonicPrefix=false", "-c", "diff.noprefix=false",
                "diff-tree", "--root", "--no-commit-id", "-p", "-U0", "-r", "--no-renames",
                "--no-ext-diff", "--no-textconv", commit_ref,
            )
        _parse_unified_diff_added_lines(patch, added)
    else:
        raise ValueError(f"Unsupported mode: {mode}")
    return added


def _parse_lcov(text: str) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    current_path: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("SF:"):
            current_path = line[3:].strip()
            files.setdefault(current_path, FileCoverage())
        elif line == "end_of_record":
            current_path = None
        elif current_path is None:
            continue
        elif line.startswith("DA:"):
            parts = line[3:].split(",")
            _set_max(files[current_path].lines, int(parts[0]), int(parts[1]))
        elif line.startswith("BRDA:"):
            parts = line[5:].split(",")
            line_no = int(parts[0])
            taken = 0 if parts[3] == "-" else int(parts[3])
            _set_branch_max(
                files[current_path].branches,
                f"{line_no}:{parts[1]}:{parts[2]}",
                frozenset({line_no}),
                taken,
            )
    return files


def _parse_coverage_py_json(data: dict[str, Any]) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    for file_path, entry in data["files"].items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid coverage.py entry for {file_path}")
        fc = FileCoverage()
        for line_no in entry.get("executed_lines", []):
            fc.lines[int(line_no)] = 1
        for line_no in entry.get("missing_lines", []):
            fc.lines[int(line_no)] = 0
        for line_no in entry.get("excluded_lines", []):
            fc.excluded_lines.add(int(line_no))
        for arc in entry.get("executed_branches", []):
            src, dst = int(arc[0]), int(arc[1])
            _set_branch_max(fc.branches, f"{src}->{dst}", frozenset({src}), 1)
        for arc in entry.get("missing_branches", []):
            src, dst = int(arc[0]), int(arc[1])
            _set_branch_max(fc.branches, f"{src}->{dst}", frozenset({src}), 0)
        files[file_path] = fc
    return files


def _extract_istanbul_line(loc: Any) -> int | None:
    if not isinstance(loc, dict):
        return None
    start = loc.get("start")
    if not isinstance(start, dict):
        return None
    line_no = start.get("line")
    return line_no if isinstance(line_no, int) else None


def _parse_istanbul_json(data: dict[str, Any]) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    for raw_path, entry in data.items():
        if not isinstance(entry, dict):
            continue
        file_path = entry.get("path") or raw_path
        if not isinstance(file_path, str):
            raise ValueError(f"Invalid Istanbul path for {raw_path}")
        fc = FileCoverage()
        stmt_hits: dict[int, list[int]] = {}
        stmt_map = entry.get("statementMap", {})
        s_counts = entry.get("s", {})
        for sid, loc in stmt_map.items():
            start_line = _extract_istanbul_line(loc)
            if start_line is None:
                raise ValueError(f"Invalid Istanbul statementMap location for {file_path}#{sid}")
            stmt_hits.setdefault(start_line, []).append(int(s_counts.get(sid, 0)))
        for line_no, counts in stmt_hits.items():
            fc.lines[line_no] = 0 if any(c == 0 for c in counts) else min(counts)

        fn_map = entry.get("fnMap", {})
        f_counts = entry.get("f", {})
        for fid, fn_info in fn_map.items():
            fn_line = _extract_istanbul_line(fn_info.get("decl")) or _extract_istanbul_line(fn_info.get("loc"))
            if fn_line is None:
                continue
            hits = int(f_counts.get(fid, 0))
            if hits == 0:
                fc.lines[fn_line] = 0
            elif fn_line not in fc.lines:
                fc.lines[fn_line] = hits

        branch_map = entry.get("branchMap", {})
        b_counts = entry.get("b", {})
        for bid, br_info in branch_map.items():
            counts = b_counts.get(bid, [])
            locs = br_info.get("locations", [])
            raw_owner = br_info.get("line")
            owner_line = raw_owner if isinstance(raw_owner, int) else _extract_istanbul_line(br_info.get("loc"))
            for idx, hits in enumerate(counts):
                arm_line = _extract_istanbul_line(locs[idx]) if idx < len(locs) else None
                anchors = frozenset(ln for ln in (owner_line, arm_line) if ln is not None)
                if anchors:
                    _set_branch_max(fc.branches, f"{bid}:{idx}", anchors, int(hits))
        files[file_path] = fc
    return files


def _parse_cobertura_xml(root_el: ET.Element) -> tuple[dict[str, FileCoverage], list[str]]:
    ns = root_el.tag[:root_el.tag.index("}") + 1] if root_el.tag.startswith("{") else ""
    sources = [
        el.text.strip()
        for el in root_el.findall(f"./{ns}sources/{ns}source")
        if el.text and el.text.strip()
    ]
    files: dict[str, FileCoverage] = {}
    for cls in root_el.findall(f".//{ns}class"):
        filename = cls.attrib.get("filename")
        if not filename:
            continue
        fc = files.setdefault(filename, FileCoverage())
        for line_el in cls.findall(f"./{ns}lines/{ns}line"):
            line_no = int(line_el.attrib["number"])
            hits = int(line_el.attrib.get("hits", "0"))
            _set_max(fc.lines, line_no, hits)
            if line_el.attrib.get("branch", "").lower() == "true":
                cond = line_el.attrib.get("condition-coverage", "")
                match = COBERTURA_COND_RE.search(cond)
                if match:
                    covered_arms = int(match.group(1))
                    total_arms = int(match.group(2))
                    for idx in range(total_arms):
                        _set_branch_max(
                            fc.branches,
                            f"{line_no}:cond:{idx}",
                            frozenset({line_no}),
                            1 if idx < covered_arms else 0,
                        )
    return files, sources


def _parse_go_coverprofile(text: str) -> dict[str, FileCoverage]:
    files: dict[str, FileCoverage] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("mode:"):
            continue
        match = GO_COVER_LINE_RE.match(line)
        if not match:
            raise ValueError(f"Malformed Go coverprofile line: {line}")
        file_path = match.group(1)
        start_line = int(match.group(2))
        end_line = int(match.group(4))
        end_col = int(match.group(5))
        count = int(match.group(6))
        files.setdefault(file_path, FileCoverage()).go_blocks.append(
            (start_line, end_line, end_col, count)
        )
    return files


def _materialize_go_blocks(fc: FileCoverage, view: RepoView, resolved_path: str) -> None:
    if not fc.go_blocks:
        return
    source_lines = (
        view.read_text(view.root / resolved_path).splitlines()
        if resolved_path in view.files and view.is_file(view.root / resolved_path)
        else None
    )
    line_hits: dict[int, list[int]] = {}
    for start_line, end_line, end_col, count in fc.go_blocks:
        end_inclusive = end_line
        if end_line > start_line:
            if source_lines is not None and 1 <= end_line <= len(source_lines):
                if source_lines[end_line - 1][:max(0, end_col - 1)].strip() in {"", "}"}:
                    end_inclusive = end_line - 1
            elif end_col <= 2:
                end_inclusive = end_line - 1
        for line_no in range(start_line, end_inclusive + 1):
            line_hits.setdefault(line_no, []).append(count)
    for line_no, counts in line_hits.items():
        _set_max(fc.lines, line_no, 0 if any(c == 0 for c in counts) else min(counts))


def parse_report(report_path: Path) -> tuple[str, dict[str, FileCoverage], list[str]]:
    text = report_path.read_text(encoding="utf-8", errors="replace")
    stripped = text.lstrip()
    if not stripped:
        raise ValueError(f"Empty coverage report: {report_path}")
    try:
        if stripped.startswith("{"):
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return "coverage_py_json", _parse_coverage_py_json(data), []
            if isinstance(data, dict) and (
                not data
                or any(
                    isinstance(val, dict) and ("statementMap" in val or "s" in val)
                    for val in data.values()
                )
            ):
                return "istanbul_json", _parse_istanbul_json(data), []
            raise ValueError(f"Unrecognized JSON coverage report format: {report_path}")
        if stripped.startswith("<"):
            try:
                root_el = ET.fromstring(text)
            except ET.ParseError as error:
                raise ValueError(f"Invalid XML coverage report {report_path}: {error}") from error
            if root_el.tag == "coverage" or root_el.tag.endswith("}coverage"):
                files, sources = _parse_cobertura_xml(root_el)
                return "cobertura_xml", files, sources
            raise ValueError(f"Unrecognized XML coverage report root tag <{root_el.tag}>: {report_path}")
        first_line = stripped.splitlines()[0].strip()
        if first_line.startswith("mode: "):
            return "go_coverprofile", _parse_go_coverprofile(text), []
        if any(
            line.startswith(("SF:", "TN:")) or line == "end_of_record"
            for line in (raw.strip() for raw in text.splitlines())
        ):
            return "lcov", _parse_lcov(text), []
        raise ValueError(f"Unrecognized coverage report format: {report_path}")
    except (AttributeError, KeyError, IndexError, TypeError) as error:
        raise ValueError(f"Malformed coverage report {report_path}: {error}") from error


def _discover_go_modules(view: RepoView) -> list[tuple[str, str]]:
    modules: list[tuple[str, str]] = []
    for manifest in walk_files(view, {"go.mod"}):
        match = GO_MODULE_RE.search(view.read_text(manifest))
        if not match:
            continue
        mod_name = match.group(1)
        rel_dir = manifest.parent.relative_to(view.root).as_posix()
        modules.append((mod_name, "" if rel_dir == "." else rel_dir))
    return sorted(modules, key=lambda item: len(item[0]), reverse=True)


def _strip_root_prefix(norm_path: str, root_prefixes: tuple[str, ...]) -> str:
    for prefix in root_prefixes:
        if norm_path.startswith(prefix):
            return norm_path[len(prefix):]
    return norm_path


def _normalize_report_path(
    raw_path: str,
    root_prefixes: tuple[str, ...],
    source_roots: list[str],
    go_modules: list[tuple[str, str]],
    report_rel_dirs: list[str],
    repo_files: frozenset[str],
) -> str:
    norm = raw_path.replace("\\", "/").strip()
    if norm.startswith("./"):
        norm = norm[2:]
    norm = posixpath.normpath(norm)
    stripped = _strip_root_prefix(norm, root_prefixes)
    if stripped in repo_files:
        return stripped

    for src_root in source_roots:
        joined = posixpath.normpath(posixpath.join(src_root.replace("\\", "/"), stripped))
        candidate = _strip_root_prefix(joined, root_prefixes)
        if candidate in repo_files:
            return candidate

    for mod_name, mod_dir in go_modules:
        prefix = f"{mod_name}/"
        if stripped.startswith(prefix):
            suffix = stripped[len(prefix):]
            return f"{mod_dir}/{suffix}" if mod_dir else suffix

    for rel_dir in report_rel_dirs:
        candidate = posixpath.normpath(posixpath.join(rel_dir, stripped))
        if candidate in repo_files:
            return candidate

    suffix_matches = [path for path in repo_files if path.endswith(f"/{stripped}")]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    return stripped


def _report_rel_ancestors(report_path: Path, root: Path) -> list[str]:
    try:
        rel_parent = report_path.resolve().parent.relative_to(root.resolve())
    except ValueError:
        return []
    dirs: list[str] = []
    current = rel_parent
    while current != Path("."):
        dirs.append(current.as_posix())
        current = current.parent
    return dirs


def _collect_python_executable_lines(source: str, path: str) -> set[int] | None:
    try:
        tree = ast.parse(source, filename=path)
        code = compile(tree, path, "exec")
    except SyntaxError:
        return None
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                first = node.body[0]
                end = first.end_lineno or first.lineno
                docstring_lines.update(range(first.lineno, end + 1))
    executable: set[int] = set()
    stack: list[types.CodeType] = [code]
    while stack:
        current = stack.pop()
        for _, line_no in dis.findlinestarts(current):
            executable.add(line_no)
        for const in current.co_consts:
            if isinstance(const, types.CodeType):
                stack.append(const)
    return executable - docstring_lines


def _strip_comments_by_line(source: str, allow_hash: bool) -> dict[int, str]:
    cleaned: dict[int, str] = {}
    in_block = False
    for line_no, raw in enumerate(source.splitlines(), start=1):
        out: list[str] = []
        idx = 0
        length = len(raw)
        in_quote: str | None = None
        while idx < length:
            ch = raw[idx]
            if in_block:
                end = raw.find("*/", idx)
                if end == -1:
                    break
                in_block = False
                idx = end + 2
                continue
            if in_quote is not None:
                out.append(ch)
                if ch == "\\" and idx + 1 < length:
                    out.append(raw[idx + 1])
                    idx += 2
                    continue
                if ch == in_quote:
                    in_quote = None
                idx += 1
                continue
            if ch in ("'", '"', "`"):
                in_quote = ch
                out.append(ch)
                idx += 1
                continue
            two = raw[idx:idx + 2]
            if two == "/*":
                in_block = True
                idx += 2
                continue
            if two == "//":
                break
            if allow_hash and ch == "#":
                break
            out.append(ch)
            idx += 1
        cleaned[line_no] = "".join(out).strip()
    return cleaned


def _strip_quoted_contents(text: str) -> str:
    out: list[str] = []
    idx = 0
    length = len(text)
    in_quote: str | None = None
    while idx < length:
        ch = text[idx]
        if in_quote is not None:
            if ch == "\\" and idx + 1 < length:
                idx += 2
                continue
            if ch == in_quote:
                out.append(ch)
                in_quote = None
            idx += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
        out.append(ch)
        idx += 1
    return "".join(out)


def _ts_delimiter_delta(masked: str) -> int:
    scrubbed = masked.replace("=>", "")
    opens = scrubbed.count("{") + scrubbed.count("(") + scrubbed.count("<")
    closes = scrubbed.count("}") + scrubbed.count(")") + scrubbed.count(">")
    return opens - closes


def _ts_non_executable_lines(cleaned: dict[int, str]) -> set[int]:
    non_exec: set[int] = set()
    depth = 0
    in_type_decl = False
    expect_continuation = False
    for line_no, text in cleaned.items():
        if not text:
            non_exec.add(line_no)
            continue
        masked = _strip_quoted_contents(text)
        starts_type = bool(TS_TYPE_IMPORT_EXPORT_RE.match(masked) or TS_TYPE_START_RE.match(masked))
        if in_type_decl:
            continues = (
                depth > 0
                or expect_continuation
                or bool(TS_CONTINUES_BEFORE_RE.match(masked))
            )
            if not continues:
                in_type_decl = False
            else:
                non_exec.add(line_no)
                depth = max(0, depth + _ts_delimiter_delta(masked))
                if depth == 0 and masked.endswith(";"):
                    in_type_decl = False
                    expect_continuation = False
                else:
                    expect_continuation = bool(TS_CONTINUES_AFTER_RE.search(masked))
                continue
        if starts_type:
            non_exec.add(line_no)
            depth = max(0, _ts_delimiter_delta(masked))
            if depth > 0 or not masked.endswith(";"):
                in_type_decl = True
                expect_continuation = bool(TS_CONTINUES_AFTER_RE.search(masked))
    return non_exec


def _has_executable_changed_lines(view: RepoView, path: str, changed_lines: set[int]) -> bool:
    file_path = view.root / path
    if not view.is_file(file_path):
        return True
    source = view.read_text(file_path)
    suffix = Path(path).suffix.lower()
    if suffix == ".py":
        exec_lines = _collect_python_executable_lines(source, path)
        if exec_lines is None:
            return True
        return bool(changed_lines & exec_lines)
    cleaned = _strip_comments_by_line(source, allow_hash=suffix in HASH_COMMENT_EXTENSIONS)
    if suffix in TS_EXTENSIONS:
        non_exec = _ts_non_executable_lines(cleaned)
        return any(line_no not in non_exec for line_no in changed_lines)
    return any(bool(cleaned.get(line_no, "")) for line_no in changed_lines)


def find_coverage_exclusions(
    changed_lines_by_file: dict[str, dict[int, str]], target_files: list[str],
) -> list[dict[str, Any]]:
    exclusions: list[dict[str, Any]] = []
    for path in target_files:
        for line_no, text in sorted(changed_lines_by_file.get(path, {}).items()):
            for label, pattern in COVERAGE_PRAGMA_PATTERNS:
                if pattern.search(text):
                    exclusions.append({"file": path, "line": line_no, "pragma": label})
    return exclusions


def check_diff_coverage(
    start: Path,
    mode: str = "branch",
    base: str | None = None,
    commit: str = "HEAD",
    reports: list[Path] | None = None,
    min_line: float = 100.0,
    min_branch: float = 100.0,
    exclude_globs: list[str] | None = None,
    allow_exclusions: bool = False,
) -> dict[str, Any]:
    root = git_root(start)
    selected_base = base
    if mode == "branch":
        selected_base = base or default_base(root)
        if not selected_base:
            raise RuntimeError("Unable to determine branch base; pass --base explicitly")
    commit_ref = (
        git(root, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        if mode == "commit"
        else None
    )
    commit_parent = _commit_parent(root, commit_ref) if commit_ref else None
    head = git(root, "rev-parse", "HEAD", allow_failure=True).strip() or None
    deleted = _deleted_paths(root, mode, selected_base, commit_ref, commit_parent)
    changed_lines_by_file = collect_changed_lines(root, mode, selected_base, commit_ref, commit_parent)
    view = RepoView.create(root, mode, commit)

    excluded_by_arg: list[str] = []
    target_files: list[str] = []
    globs = exclude_globs or []
    for path in sorted(changed_lines_by_file):
        if path in deleted or not is_coverage_target_path(path):
            continue
        if any(fnmatch.fnmatch(path, pattern) for pattern in globs):
            excluded_by_arg.append(path)
            continue
        target_files.append(path)

    divergent_targets = sorted(set(worktree_divergence(root, mode, view.ref)) & set(target_files))

    report_paths = reports or []
    report_meta: list[dict[str, Any]] = []
    merged: dict[str, FileCoverage] = {}
    root_prefixes = tuple(dict.fromkeys([
        f"{root.as_posix().rstrip('/')}/",
        f"{root.resolve().as_posix().rstrip('/')}/",
    ]))
    go_modules = _discover_go_modules(view)

    for report_path in report_paths:
        fmt, raw_files, source_roots = parse_report(report_path)
        report_meta.append({
            "path": str(report_path),
            "format": fmt,
            "files_in_report": len(raw_files),
        })
        rel_dirs = _report_rel_ancestors(report_path, root)
        for raw_file, fc in raw_files.items():
            resolved = _normalize_report_path(
                raw_file, root_prefixes, source_roots, go_modules, rel_dirs, view.files,
            )
            _materialize_go_blocks(fc, view, resolved)
            merge_file_coverage(merged.setdefault(resolved, FileCoverage()), fc)

    coverage_exclusions = find_coverage_exclusions(changed_lines_by_file, target_files)
    failure_reasons: list[str] = []
    file_results: list[dict[str, Any]] = []
    unreported_files: list[str] = []

    total_changed_lines = 0
    total_exec_lines = 0
    covered_exec_lines = 0
    total_branches = 0
    covered_branches = 0
    total_excluded_lines = 0
    any_branch_data = any(bool(fc.branches) for fc in merged.values())

    for path in target_files:
        changed_set = set(changed_lines_by_file.get(path, {}))
        total_changed_lines += len(changed_set)
        fc = merged.get(path)
        if fc is None or (not fc.lines and not fc.excluded_lines and not fc.branches):
            if _has_executable_changed_lines(view, path, changed_set):
                unreported_files.append(path)
                file_results.append({
                    "file": path,
                    "in_report": False,
                    "changed_executable_lines": 0,
                    "covered_lines": 0,
                    "uncovered_lines": sorted(changed_set),
                    "excluded_lines": [],
                    "changed_branches": 0,
                    "covered_branches": 0,
                    "uncovered_branches": [],
                })
            continue

        exec_in_diff = sorted(ln for ln in changed_set if ln in fc.lines)
        uncovered = [ln for ln in exec_in_diff if fc.lines[ln] == 0]
        covered = len(exec_in_diff) - len(uncovered)
        excluded_in_diff = sorted(ln for ln in changed_set if ln in fc.excluded_lines)

        branches_in_diff: list[tuple[int, str, int]] = []
        for branch_id, (anchor_lines, hits) in fc.branches.items():
            matched_lines = anchor_lines & changed_set
            if matched_lines:
                branches_in_diff.append((min(matched_lines), branch_id, hits))
        branches_in_diff.sort()
        uncovered_br = [
            {"line": ln, "branch": bid}
            for ln, bid, hits in branches_in_diff
            if hits == 0
        ]
        covered_br = len(branches_in_diff) - len(uncovered_br)

        total_exec_lines += len(exec_in_diff)
        covered_exec_lines += covered
        total_branches += len(branches_in_diff)
        covered_branches += covered_br
        total_excluded_lines += len(excluded_in_diff)

        file_results.append({
            "file": path,
            "in_report": True,
            "changed_executable_lines": len(exec_in_diff),
            "covered_lines": covered,
            "uncovered_lines": uncovered,
            "excluded_lines": excluded_in_diff,
            "changed_branches": len(branches_in_diff),
            "covered_branches": covered_br,
            "uncovered_branches": uncovered_br,
        })

    applicable = bool(
        unreported_files
        or total_exec_lines > 0
        or total_branches > 0
        or total_excluded_lines > 0
        or coverage_exclusions
        or divergent_targets
    )

    if divergent_targets:
        failure_reasons.append(
            f"{len(divergent_targets)} coverage-target file(s) differ between working tree and frozen {mode} target"
        )

    if not report_paths and unreported_files:
        failure_reasons.append(
            f"no coverage report provided for {len(unreported_files)} changed executable file(s)"
        )
    elif unreported_files:
        failure_reasons.append(
            f"{len(unreported_files)} changed executable file(s) missing from coverage report"
        )

    line_exact, line_pct = _coverage_pct(covered_exec_lines, total_exec_lines)
    if total_exec_lines > 0 and line_exact < min_line:
        failure_reasons.append(
            f"diff line coverage {line_pct:.2f}% ({covered_exec_lines}/{total_exec_lines}) is below {min_line:.2f}%"
        )

    branch_pct: float | None
    if total_branches > 0:
        branch_exact, branch_pct = _coverage_pct(covered_branches, total_branches)
        if branch_exact < min_branch:
            failure_reasons.append(
                f"diff branch coverage {branch_pct:.2f}% ({covered_branches}/{total_branches}) is below {min_branch:.2f}%"
            )
    else:
        branch_pct = 100.0 if any_branch_data else None

    if not allow_exclusions and coverage_exclusions:
        failure_reasons.append(
            f"{len(coverage_exclusions)} newly added coverage-ignore pragma(s) detected in diff"
        )
    if not allow_exclusions and total_excluded_lines > 0:
        failure_reasons.append(
            f"{total_excluded_lines} changed line(s) marked excluded in coverage report"
        )

    passed = not failure_reasons
    # Diagnostic runs with relaxed options or a moving checkout are not PR proof.
    verified_head = (
        head if passed and mode == "branch" and head and not globs and not allow_exclusions
        and min_line == min_branch == 100.0
        and git(root, "rev-parse", "HEAD", allow_failure=True).strip() == head else None
    )
    return {
        "schema_version": 1,
        "root": str(root),
        "mode": mode,
        "base": selected_base,
        "commit": commit_ref,
        "head": head,
        "applicable": applicable,
        "passed": passed,
        "verified_head": verified_head,
        "thresholds": {"min_line": min_line, "min_branch": min_branch},
        "reports": report_meta,
        "summary": {
            "target_files": len(target_files),
            "changed_lines_total": total_changed_lines,
            "changed_executable_lines_total": total_exec_lines,
            "changed_executable_lines_covered": covered_exec_lines,
            "line_coverage_pct": line_pct,
            "branch_data_available": any_branch_data,
            "changed_branches_total": total_branches,
            "changed_branches_covered": covered_branches,
            "branch_coverage_pct": branch_pct,
            "unreported_files_count": len(unreported_files),
            "excluded_changed_lines_count": total_excluded_lines,
            "coverage_exclusions_count": len(coverage_exclusions),
            "worktree_divergence_count": len(divergent_targets),
        },
        "files": file_results,
        "unreported_files": unreported_files,
        "worktree_divergence": divergent_targets,
        "coverage_exclusions": coverage_exclusions,
        "excluded_by_arg": excluded_by_arg,
        "failure_reasons": failure_reasons,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Path inside the Git repository")
    parser.add_argument("--mode", choices=("branch", "staged", "local", "commit"), default="branch")
    parser.add_argument("--base", help="Explicit branch/PR base ref")
    parser.add_argument("--commit", default="HEAD", help="Commit to inspect in commit mode")
    parser.add_argument(
        "--report", action="append", default=[],
        help="Path to coverage report (LCOV, Cobertura XML, coverage.py JSON, Istanbul JSON, Go coverprofile). Repeatable.",
    )
    parser.add_argument("--min-line", type=float, default=100.0, help="Minimum diff line coverage %% (default: 100)")
    parser.add_argument("--min-branch", type=float, default=100.0, help="Minimum diff branch coverage %% (default: 100)")
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="Glob pattern (repo-relative posix path) to exclude explicitly from diff coverage",
    )
    parser.add_argument(
        "--allow-exclusions", action="store_true",
        help="Allow coverage-ignore pragmas or excluded lines without failing",
    )
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = check_diff_coverage(
            Path(args.root),
            mode=args.mode,
            base=args.base,
            commit=args.commit,
            reports=[Path(item) for item in args.report],
            min_line=args.min_line,
            min_branch=args.min_branch,
            exclude_globs=args.exclude,
            allow_exclusions=args.allow_exclusions,
        )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(result, indent=2 if args.pretty else None, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
