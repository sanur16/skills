#!/usr/bin/env python3
"""Discover repository-specific review and delivery capabilities without mutation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


SKIP_DIRS = {
    ".git", ".next", ".turbo", ".venv", "build", "coverage", "dist",
    "node_modules", "target", "vendor",
}
MUTATION_RE = re.compile(
    r"(?:\bnpm\s+audit\s+fix\b|\b(?:deploy|publish|release|migrate|seed)\b|"
    r"\bsync\s+push\b|\bwmill\b|\bwrangler\s+deploy\b|\brailway\s+up\b|"
    r"\bfly(?:ctl)?\s+deploy\b|\bnetlify\s+deploy\b|\bgit\s+(?:commit|push)\b|"
    r"\bgit\s+(?:clean|reset|restore|checkout|switch|merge|rebase|cherry-pick)\b|"
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:install|add|remove|update|upgrade)\b|"
    r"\b(?:terraform|tofu)\s+(?:apply|destroy|import|state\s+(?:mv|rm))\b|"
    r"\bkubectl\s+(?:apply|create|delete|edit|patch|replace|rollout|scale|set)\b|"
    r"\bgh\s+pr\s+(?:create|close|edit|merge|reopen)\b|"
    r"\bdocker\s+(?:compose\s+(?:down|kill|push|rm|stop)|system\s+prune|(?:container|image|volume)\s+rm)\b|"
    r"\bdocker\s+(?:(?:build|buildx\s+build)|compose\s+build)\b[^\n]*--push\b|"
    r"\b(?:eslint|prettier|ruff)\b[^\n]*(?:--fix|--write|--output-file)\b|\bruff\s+format\b|"
    r"\b(?:vitest|jest|bun\s+test)\b[^\n]*(?:--update(?:-?snapshots?)?|-u)(?:\s|=|$)|"
    r"\b(?:vitest|jest)\b[^\n]*--output(?:-?f|F)ile(?:\s|=)|"
    r"\bplaywright\b[^\n]*--update-snapshots(?:\s|=|$)|\bcargo\s+fix\b|\bgofmt\b[^\n]*\s-w\b|"
    r"\bcurl\b[^\n]*(?:(?:-X|--request)\s*(?:POST|PUT|PATCH|DELETE)\b|"
    r"(?:--data(?:-[a-z]+)?|-d|-F|--form|--upload-file|-T)(?:\s|=)))", re.I,
)
CONTEXT_RE = re.compile(
    r"(?:\b(?:live|production|prod|remote)\b|\b(?:login|auth)\b|"
    r"\bzcli\b|\b(?:invoice-security|performance)\b)", re.I,
)
PLACEHOLDER_RE = re.compile(
    r"^\s*echo\s+['\"]?(?:error:\s*)?no tests? (?:specified|configured)['\"]?\s*"
    r"&&\s*exit\s+1\s*$", re.I,
)
EXPENSIVE_RE = re.compile(
    r"(?:\bplaywright\b|\be2e\b|\bdocker\s+build\b|\bxcodebuild\b|"
    r"\b(?:supabase\s+(?:start|test)|docker\s+compose)\b)", re.I,
)
SAFE_VALIDATOR_SEGMENT_RE = re.compile(
    r"^(?:(?:[A-Za-z_][A-Za-z0-9_]*=[^\s]+|env|cross-env)\s+)*(?:"
    r"(?:npm|pnpm|yarn|bun)\s+run\s+[\w:.-]+|bun\s+test\b|"
    r"(?:eslint|tsc|vitest|jest|mocha|playwright|pyright)\b|"
    r"prettier\b[^\n]*--check\b|next\s+(?:build|lint)\b|"
    r"(?:vite|webpack|rollup|tsup)\s+build\b|"
    r"node\s+--test\b|python3?\s+-m\s+(?:pytest|unittest|ruff|mypy)\b|"
    r"(?:pytest|ruff|mypy)\b|go\s+(?:test|build|vet)\b|"
    r"cargo\s+(?:test|check|clippy|build)\b|swift\s+(?:test|build)\b|"
    r"\./node_modules/\.bin/prisma\s+validate\b|"
    r"\./node_modules/\.bin/supabase\s+db\s+lint\b|"
    r"\./node_modules/\.bin/wrangler\s+deploy\b[^\n]*--dry-run(?:\s|$)|"
    r"docker\s+(?:build|compose)\b|cd\s+[^\s]+|true\b)", re.I,
)
LOCKFILE_NAMES = frozenset({
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb",
    "Cargo.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock",
    "composer.lock", "go.sum", "Package.resolved",
})
DOC_EXTENSIONS = frozenset({".md", ".rst"})
DOC_BASENAMES = frozenset({
    "LICENSE", "COPYING", "CHANGELOG", "NOTICE",
    "README.txt", "LICENSE.txt", "COPYING.txt", "CHANGELOG.txt", "NOTICE.txt",
})
AGENT_INSTRUCTION_NAMES = frozenset({"skill.md", "agents.md", "claude.md", "gemini.md"})
DOTENV_SAFE_SUFFIXES = (".example", ".sample", ".template", ".test", ".dist", ".schema")
TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:__tests__|tests?|specs?|e2e)/|"
    r"(?:^|/)[^/]+[._-](?:test|spec)\.[^/]+$|"
    r"(?:^|/)test[-_][^/]+\.[^/]+$",
    re.I,
)
EXECUTABLE_CODE_EXTENSIONS = frozenset({
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".svelte", ".vue", ".go", ".rs", ".swift", ".rb", ".java", ".kt", ".kts",
    ".cs", ".php", ".c", ".cc", ".cpp", ".cxx", ".m", ".mm",
})
COVERAGE_EXCLUDED_PATH_RE = re.compile(
    r"\.d\.[cm]?ts$|"
    r"(?:^|/)conftest\.py$|"
    r"(?:^|/)setup\.py$|"
    r"\.(?:stories|story)\.[^/]+$|"
    r"(?:^|/)(?:vitest|jest|setupTests?)\.setup\.[cm]?[jt]sx?$|"
    r"(?:^|/)(?:vite|vitest|jest|playwright|next|nuxt|svelte|astro|tailwind|"
    r"postcss|eslint|prettier|babel|webpack|rollup|tsup|esbuild|metro|capacitor|"
    r"drizzle|prisma|knex|storybook|cypress|turbo|wrangler|sentry|commitlint|"
    r"lint-staged|stylelint|uno|windi|remix|react-router|rsbuild|rspack|biome|"
    r"oxlint)\.config\.[cm]?[jt]s$",
    re.I,
)
UI_PATH_RE = re.compile(
    r"\.(?:tsx|jsx|css|scss|sass|less|html|svelte|vue)$|"
    r"(?:^|/)(?:ui|components|pages|views|styles)/",
    re.I,
)
HIGH_RISK_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("auth-security", re.compile(
        r"(?:^|/)[^/]*?(?:auth|oauth|jwt|session|login|permission|rbac|acl|crypto|security|csp|cors|middleware)[^/]*(?:/|$)",
        re.I,
    )),
    ("billing-payments", re.compile(
        r"(?:^|/)[^/]*?(?:billing|stripe|payment|checkout|subscription|invoice|pricing|webhook)[^/]*(?:/|$)",
        re.I,
    )),
    ("database-migration", re.compile(
        r"(?:^|/)migrations?/|schema\.prisma$|drizzle\.config\.|"
        r"(?:^|/)(?:db|database|supabase|sql)/[^/]*\.sql$",
        re.I,
    )),
    ("deploy-infra-ci", re.compile(
        r"^\.github/workflows/|(?:^|/)(?:Dockerfile|docker-compose\.ya?ml|compose\.ya?ml|"
        r"wrangler\.(?:toml|jsonc?)|railway\.(?:json|toml)|fly\.toml|netlify\.toml|vercel\.json|"
        r"wmill\.yaml|sync\.sh)$|(?:^|/)[^/]*deploy[^/]*(?:/|$)|\.(?:tf|tfvars)$",
        re.I,
    )),
)
PACKAGE_DEPENDENCY_KEYS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
OBSERVABILITY_MANIFESTS = frozenset({
    "package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
    "Pipfile", "go.mod", "Cargo.toml", "Package.swift", "Podfile", "Gemfile",
    "composer.json", "build.gradle", "build.gradle.kts", "pubspec.yaml",
})
OBSERVABILITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sentry", re.compile(
        r"@sentry/|getsentry/|\bio\.sentry:|\bsentry/sentry|\bsentry[-_]\w+|"
        r"^\s*pod\s+['\"]Sentry\b|^\s*sentry\s*=",
        re.I | re.M,
    )),
    ("posthog", re.compile(r"\bposthog", re.I)),
    ("datadog", re.compile(r"\bdd-?trace\b|@datadog/|\bdatadog", re.I)),
    ("opentelemetry", re.compile(r"\bopentelemetry\b", re.I)),
    ("newrelic", re.compile(r"\bnew-?relic", re.I)),
    ("bugsnag", re.compile(r"\bbugsnag", re.I)),
    ("rollbar", re.compile(r"\brollbar", re.I)),
    ("logrocket", re.compile(r"\blogrocket", re.I)),
    ("highlight", re.compile(r"@highlight-run/|\bhighlight-io\b", re.I)),
    ("axiom", re.compile(r"@axiomhq/|\bnext-axiom\b|\baxiom-py\b", re.I)),
    ("betterstack", re.compile(r"@logtail/|\blogtail\b", re.I)),
    ("logfire", re.compile(r"\blogfire\b", re.I)),
    ("amplitude", re.compile(r"@amplitude/|\bamplitude", re.I)),
    ("mixpanel", re.compile(r"\bmixpanel", re.I)),
    ("segment", re.compile(r"@segment/|\banalytics-node\b", re.I)),
)
DIFF_CHECK_HEADER_RE = re.compile(
    r"^.+:\d+:\s+(?:leftover conflict marker|new blank line at EOF\.|"
    r"(?:trailing whitespace|space before tab in indent|indent with spaces|tab in indent|trailing CR)"
    r"(?:,\s*(?:trailing whitespace|space before tab in indent|indent with spaces|tab in indent|trailing CR))*\.)$"
)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("stripe-live-key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}\b")),
    ("anthropic-api-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai-api-key", re.compile(r"\bsk-proj-[A-Za-z0-9_-]{20,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("sendgrid-api-key", re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b")),
    ("resend-api-key", re.compile(
        r"\bre_(?:[A-Za-z0-9]{8}_[A-Za-z0-9]{16,}|(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*[0-9])[A-Za-z0-9]{24,})\b"
    )),
    ("database-url-password", re.compile(
        r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/'\"]+:[^@\s/'\"]{8,}@(?!localhost\b|127\.0\.0\.1\b|0\.0\.0\.0\b|example\.)",
        re.I,
    )),
)
PLACEHOLDER_SECRET_RE = re.compile(
    r"(?:EXAMPLE|DUMMY|FAKE|PLACEHOLDER|REDACTED|YOUR_|CHANGE_?ME|XXXX|00000000|12345678|\$\{|<[A-Z_]+>)",
    re.I,
)
PREFERRED_JS_SCRIPTS: dict[str, tuple[str, ...]] = {
    "lint": ("lint",),
    "typecheck": ("typecheck", "type-check", "check:types"),
    "test": ("test:unit", "test"),
    "coverage": ("test:coverage", "test:cov", "coverage"),
    "build": ("build",),
}
COMMAND_CLASSES: dict[str, dict[str, Any]] = {
    "safe": {
        "auto_selected": True,
        "description": "Ordinary read-only or local validation.",
    },
    "safe_expensive": {
        "auto_selected": False,
        "description": (
            "Local validation with material runtime or service setup cost "
            "(container builds, disposable services, browser suites)."
        ),
    },
    "contextual": {
        "auto_selected": False,
        "description": (
            "Unrecognised validator, shell control/redirection, forwarded package-script "
            "arguments, or command touching auth, live services, or production-like data; "
            "inspect documentation and authority before use."
        ),
    },
    "mutation": {
        "auto_selected": False,
        "description": (
            "Deploys, publishes, migrates, seeds, syncs, writes files, or mutates repo "
            "or external state (including via package lifecycle hooks)."
        ),
    },
    "unavailable": {
        "auto_selected": False,
        "description": "Placeholder or explicitly missing validation command.",
    },
}
WORKFLOW_CATEGORIES: tuple[str, ...] = (
    "pr_validation", "ai_review", "hosted_schedule", "hosted_delivery", "other",
)
MAX_UNTRACKED_SCAN_BYTES = 2 * 1024 * 1024
MAX_DIFF_CHECK_ISSUES = 20
MAX_SECRET_FINDINGS = 50


def git(root: Path, *args: str, allow_failure: bool = False) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], text=True, errors="surrogateescape",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode and not allow_failure:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise RuntimeError(
            result.stderr.decode(errors="replace").strip() or f"git {' '.join(args)} failed"
        )
    return result.stdout


@dataclass(frozen=True)
class RepoView:
    """Read repository evidence from the exact working, index, or commit tree."""

    root: Path
    source: str
    files: frozenset[str]
    symlinks: frozenset[str]
    ref: str | None = None

    @classmethod
    def create(cls, root: Path, mode: str, commit: str) -> RepoView:
        if mode == "local":
            files: set[str] = set()
            symlinks: set[str] = set()
            for current, dirs, names in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in names:
                    candidate = Path(current) / name
                    relative = candidate.relative_to(root).as_posix()
                    if candidate.is_symlink():
                        try:
                            candidate.resolve(strict=True).relative_to(root)
                        except (OSError, ValueError):
                            symlinks.add(relative)
                            continue
                    files.add(relative)
            return cls(root, "working-tree", frozenset(files), frozenset(symlinks))

        if mode == "staged":
            output = git(root, "ls-files", "--stage", "-z")
            source = "index"
            ref = None
        else:
            ref = git(root, "rev-parse", "--verify", f"{commit if mode == 'commit' else 'HEAD'}^{{commit}}").strip()
            output = git(root, "ls-tree", "-r", "-z", ref)
            source = f"commit:{ref}"

        files = set()
        symlinks = set()
        for record in split_z(output):
            metadata, separator, path = record.partition("\t")
            if not separator:
                continue
            mode_bits = metadata.split(" ", 1)[0]
            files.add(path)
            if mode_bits == "120000":
                symlinks.add(path)
        return cls(root, source, frozenset(files), frozenset(symlinks), ref)

    @property
    def directories(self) -> frozenset[str]:
        result = {"."}
        for filename in self.files:
            parent = Path(filename).parent
            while parent != Path("."):
                result.add(parent.as_posix())
                parent = parent.parent
        return frozenset(result)

    def is_file(self, path: Path) -> bool:
        relative = rel(self.root, path)
        return self._resolve_file(relative) is not None

    def is_dir(self, path: Path) -> bool:
        return rel(self.root, path) in self.directories

    def read_text(self, path: Path) -> str:
        relative = rel(self.root, path)
        resolved = self._resolve_file(relative)
        if resolved is None:
            raise OSError(f"{relative} is unavailable in {self.source}")
        if self.source == "working-tree":
            return path.read_text(encoding="utf-8", errors="replace")
        spec = f":{resolved}" if self.source == "index" else f"{self.ref}:{resolved}"
        return git_bytes(self.root, "show", spec).decode("utf-8", errors="replace")

    def _read_link(self, relative: str) -> str:
        spec = f":{relative}" if self.source == "index" else f"{self.ref}:{relative}"
        return git_bytes(self.root, "show", spec).decode("utf-8", errors="surrogateescape")

    def _resolve_file(self, relative: str, seen: frozenset[str] = frozenset()) -> str | None:
        """Resolve an in-repository symlink using only the selected evidence tree."""
        if relative not in self.files:
            return None
        if relative not in self.symlinks:
            return relative
        if self.source == "working-tree" or relative in seen:
            return None
        target = self._read_link(relative)
        if not target or target.startswith("/"):
            return None
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(relative), target))
        if resolved == ".." or resolved.startswith("../"):
            return None
        return self._resolve_file(resolved, seen | {relative})


def git_root(start: Path) -> Path:
    return Path(git(start, "rev-parse", "--show-toplevel").strip()).resolve()


def split_z(output: str) -> list[str]:
    return [item for item in output.split("\0") if item]


def default_base(root: Path) -> str | None:
    symbolic = git(
        root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD",
        allow_failure=True,
    ).strip()
    if symbolic:
        return symbolic
    for candidate in ("origin/main", "origin/master", "main", "master"):
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", candidate],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if result.returncode == 0:
            return candidate
    return None


def changed_files(
    root: Path, mode: str, base: str | None, commit: str,
) -> tuple[list[str], str | None]:
    diff_args = ("--name-only", "-z", "--no-renames", "--diff-filter=ACDMRTUXB")
    if mode == "staged":
        return sorted(split_z(git(root, "diff", "--cached", *diff_args))), base
    if mode == "local":
        paths = set(split_z(git(root, "diff", "--cached", *diff_args)))
        paths.update(split_z(git(root, "diff", *diff_args)))
        paths.update(split_z(git(root, "ls-files", "--others", "--exclude-standard", "-z")))
        return sorted(paths), base
    if mode == "commit":
        commit_id = git(root, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        parent = _commit_parent(root, commit_id)
        if not parent:
            output = git(
                root, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z",
                commit_id,
            )
        else:
            output = git(root, "diff", *diff_args, parent, commit_id)
        return sorted(split_z(output)), base
    if mode == "branch":
        selected_base = base or default_base(root)
        if not selected_base:
            raise RuntimeError("Unable to determine branch base; pass --base explicitly")
        return sorted(split_z(git(root, "diff", *diff_args, f"{selected_base}...HEAD"))), selected_base
    raise ValueError(f"Unsupported mode: {mode}")


def worktree_divergence(root: Path, mode: str, ref: str | None) -> list[str]:
    """Return disk paths that differ from the frozen evidence tree."""
    if mode == "local":
        return []
    diff_args = ("--name-only", "-z", "--no-renames", "--diff-filter=ACDMRTUXB")
    if mode == "staged":
        paths = set(split_z(git(root, "diff", *diff_args)))
    else:
        if not ref:
            raise RuntimeError(f"Missing evidence ref for {mode} mode")
        paths = set(split_z(git(root, "diff", *diff_args, ref)))
    paths.update(split_z(git(root, "ls-files", "--others", "--exclude-standard", "-z")))
    return sorted(paths)


def walk_files(view: RepoView, names: set[str]) -> Iterable[Path]:
    for filename in sorted(view.files):
        path = Path(filename)
        if path.name in names and view.is_file(view.root / path):
            yield view.root / path


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def path_applies(unit: Path, changed: list[str], root: Path) -> bool:
    if not changed:
        return False
    if unit == root:
        return True
    unit_path = rel(root, unit).rstrip("/")
    return any(item == unit_path or item.startswith(f"{unit_path}/") for item in changed)


def instruction_files(view: RepoView, changed: list[str]) -> list[str]:
    root = view.root
    directories = {root}
    for item in changed:
        candidate = (root / item).parent
        while candidate == root or root in candidate.parents:
            directories.add(candidate)
            if candidate == root:
                break
            candidate = candidate.parent
    found: list[Path] = []
    for directory in sorted(directories, key=lambda item: (len(item.parts), str(item))):
        agents, claude = directory / "AGENTS.md", directory / "CLAUDE.md"
        if view.is_file(agents):
            found.append(agents)
        elif view.is_file(claude):
            found.append(claude)
    return [rel(root, item) for item in dict.fromkeys(found)]


def package_manager(directory: Path, view: RepoView) -> str:
    root = view.root
    current = directory
    while current == root or root in current.parents:
        for lock, manager in (
            ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
            ("bun.lock", "bun"), ("bun.lockb", "bun"),
            ("package-lock.json", "npm"),
        ):
            if view.is_file(current / lock):
                return manager
        if current == root:
            break
        current = current.parent
    return "npm"


def command_for(manager: str, script: str) -> str:
    if manager == "yarn":
        return f"yarn run {script}"
    if manager == "bun":
        return f"bun run {script}"
    return f"{manager} run {script}"


def expanded_script_commands(scripts: dict[str, Any], name: str) -> list[str]:
    """Expand lifecycle hooks and local package-script indirection for safety checks."""
    expanded: list[str] = []
    seen: set[str] = set()
    run_re = re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+run\s+([\w:.-]+)")

    def visit(script: str) -> None:
        if script in seen:
            return
        seen.add(script)
        for candidate in (f"pre{script}", script, f"post{script}"):
            command = scripts.get(candidate)
            if not isinstance(command, str):
                continue
            expanded.append(command)
            for match in run_re.finditer(command):
                referenced = match.group(1)
                if referenced in scripts:
                    visit(referenced)

    visit(name)
    return expanded


def classify_command(
    name: str, command: str, lifecycle: Iterable[str] = (),
) -> tuple[str, str]:
    command_bundle = (command, *lifecycle)
    combined = " && ".join(command_bundle)
    if any(PLACEHOLDER_RE.match(item) for item in command_bundle):
        return "unavailable", "placeholder or explicitly missing command"
    if re.search(r"\b(?:npm|pnpm|yarn|bun)\s+run\s+[\w:.-]+\b[^\n]*--if-present\b", combined):
        return "contextual", "optional package script can succeed without running validation"
    if re.search(r"(?:`|\$\(|<\(|>\(|(?<!&)&(?!&)|\|\||;|\n|(?<!\|)\|(?!\|)|>>?|<(?!=))", combined):
        return "contextual", "shell control, substitution, or redirection requires manual inspection"
    pieces = [piece.strip() for item in command_bundle for piece in item.split("&&") if piece.strip()]
    package_run_re = re.compile(
        r"^(?:(?:[A-Za-z_][A-Za-z0-9_]*=[^\s]+|env|cross-env)\s+)*"
        r"(?:npm|pnpm|yarn|bun)\s+run\s+[\w:.-]+(?P<arguments>\s+.+)?$",
        re.I,
    )
    if any(
        (match := package_run_re.match(piece)) and match.group("arguments")
        for piece in pieces
    ):
        return "contextual", "package-script arguments require inspection after forwarding"
    mutation_subject = re.sub(
        r"\bwrangler\s+deploy\b[^\n;&|]*--dry-run(?:\s|$)",
        "wrangler dry-run validation ", combined, flags=re.I,
    )
    if MUTATION_RE.search(mutation_subject):
        return "mutation", "command or lifecycle performs an external or repository mutation"
    if CONTEXT_RE.search(name) or CONTEXT_RE.search(combined):
        return "contextual", "command appears to use authentication, live services, or production-like data"
    if not pieces or not all(SAFE_VALIDATOR_SEGMENT_RE.match(piece) for piece in pieces):
        return "contextual", "command is not a recognised local validator; inspect it before use"
    if EXPENSIVE_RE.search(name) or EXPENSIVE_RE.search(combined):
        return "safe_expensive", "local validation with material runtime or service setup cost"
    return "safe", "ordinary local verification"


def add_command(
    commands: list[dict[str, Any]], *, category: str, cwd: str,
    command: str, source: str, name: str | None = None,
    lifecycle: Iterable[str] = (),
) -> None:
    safety, reason = classify_command(name or category, command, lifecycle)
    item = {
        "category": category, "cwd": cwd or ".", "command": command,
        "source": source, "safety": safety, "reason": reason,
        "selected": safety == "safe",
    }
    if item not in commands:
        commands.append(item)


def javascript_units(
    view: RepoView, changed: list[str], commands: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    root = view.root
    units: list[dict[str, Any]] = []
    manifests = [
        path for path in walk_files(view, {"package.json"})
        if path_applies(path.parent, changed, root)
    ]
    for manifest in manifests:
        try:
            data = json.loads(view.read_text(manifest))
        except (OSError, json.JSONDecodeError) as error:
            units.append({"path": rel(root, manifest), "ecosystem": "javascript", "error": str(error)})
            continue
        if not isinstance(data, dict):
            units.append({
                "path": rel(root, manifest), "ecosystem": "javascript",
                "error": "package.json must contain a JSON object",
            })
            continue
        raw_scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
        scripts = {
            key: value for key, value in raw_scripts.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        manager = package_manager(manifest.parent, view)
        cwd = rel(root, manifest.parent) if manifest.parent != root else "."
        unit = {
            "path": rel(root, manifest), "ecosystem": "javascript",
            "package_manager": manager, "script_names": sorted(scripts),
        }
        if len(scripts) != len(raw_scripts):
            unit["warning"] = "ignored non-string package script entries"
        units.append(unit)
        for category, names in PREFERRED_JS_SCRIPTS.items():
            for script in names:
                if script not in scripts:
                    continue
                lifecycle = expanded_script_commands(scripts, script)
                add_command(
                    commands, category=category, cwd=cwd,
                    command=command_for(manager, script),
                    source=f"{rel(root, manifest)}#scripts.{script}",
                    name=script, lifecycle=lifecycle,
                )
    return units


def python_units(
    view: RepoView, changed: list[str], commands: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    root = view.root
    units: list[dict[str, Any]] = []
    candidates = set(walk_files(view, {"pyproject.toml", "requirements.txt", "requirements-dev.txt"}))
    directories = sorted({path.parent for path in candidates if path_applies(path.parent, changed, root)})
    for directory in directories:
        files = sorted(path.name for path in candidates if path.parent == directory)
        cwd = rel(root, directory) if directory != root else "."
        text = "\n".join(
            view.read_text(directory / name) for name in files
        )
        has_tests = view.is_dir(directory / "tests")
        units.append({"path": cwd, "ecosystem": "python", "manifests": files})
        if "ruff" in text.lower():
            add_command(commands, category="lint", cwd=cwd, command="python3 -m ruff check .", source=",".join(files))
        if has_tests and "pytest" in text.lower():
            add_command(commands, category="test", cwd=cwd, command="python3 -m pytest -q", source=",".join(files))
        elif has_tests:
            add_command(
                commands, category="test", cwd=cwd,
                command="PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest discover -s tests",
                source="tests/",
            )
    return units


def other_units(
    view: RepoView, changed: list[str], commands: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    root = view.root
    units: list[dict[str, Any]] = []
    for manifest in walk_files(view, {"go.mod", "Cargo.toml", "Package.swift", "manifest.json"}):
        if not path_applies(manifest.parent, changed, root):
            continue
        cwd = rel(root, manifest.parent) if manifest.parent != root else "."
        source = rel(root, manifest)
        if manifest.name == "go.mod":
            units.append({"path": source, "ecosystem": "go"})
            add_command(commands, category="test", cwd=cwd, command="go test ./...", source=source)
            add_command(commands, category="build", cwd=cwd, command="go build ./...", source=source)
        elif manifest.name == "Cargo.toml":
            units.append({"path": source, "ecosystem": "rust"})
            add_command(commands, category="test", cwd=cwd, command="cargo test", source=source)
            add_command(commands, category="lint", cwd=cwd, command="cargo clippy --all-targets --all-features -- -D warnings", source=source)
        elif manifest.name == "Package.swift":
            units.append({"path": source, "ecosystem": "swift"})
            add_command(commands, category="test", cwd=cwd, command="swift test", source=source)
        else:
            try:
                manifest_data = json.loads(view.read_text(manifest))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(manifest_data, dict):
                continue
            if "location" not in manifest_data and "frameworkVersion" not in manifest_data:
                continue
            units.append({"path": source, "ecosystem": "zendesk"})
            add_command(commands, category="validate", cwd=cwd, command="zcli apps:validate", source=source, name="auth validate")
    return units


def capability(
    view: RepoView, changed: list[str], kind: str, evidence: Path, **extra: Any,
) -> dict[str, Any]:
    root = view.root
    evidence_rel = rel(root, evidence)
    scope = evidence if view.is_dir(evidence) else evidence.parent
    affected = path_applies(scope, changed, root) or evidence_rel in changed
    return {"kind": kind, "evidence": evidence_rel, "affected": affected, **extra}


def capabilities(
    view: RepoView, changed: list[str], commands: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    root = view.root
    result: list[dict[str, Any]] = []
    names = {
        "netlify.toml": "netlify", "vercel.json": "vercel",
        "railway.json": "railway", "railway.toml": "railway", "fly.toml": "fly",
        "wrangler.toml": "cloudflare-workers", "wrangler.json": "cloudflare-workers",
        "wrangler.jsonc": "cloudflare-workers", "wmill.yaml": "windmill",
        "Dockerfile": "docker", "docker-compose.yml": "docker-compose",
        "compose.yml": "docker-compose", "playwright.config.ts": "playwright",
        "playwright.config.js": "playwright",
        "vitest.config.ts": "vitest", "vitest.config.js": "vitest",
        "vitest.config.mjs": "vitest", "vitest.config.mts": "vitest",
        "jest.config.js": "jest", "jest.config.ts": "jest",
        "jest.config.mjs": "jest", "jest.config.cjs": "jest",
        "drizzle.config.ts": "drizzle",
    }
    for path in walk_files(view, set(names)):
        kind = names[path.name]
        extra: dict[str, Any] = {}
        if kind == "windmill":
            wrapper = path.parent / "sync.sh"
            extra = {
                "canonical_wrapper": rel(root, wrapper) if view.is_file(wrapper) else None,
                "post_merge_command": f"./{rel(root, wrapper)} push" if view.is_file(wrapper) else None,
                "mutation": True,
            }
        item = capability(view, changed, kind, path, **extra)
        result.append(item)
        cwd = rel(root, path.parent) if path.parent != root else "."
        if kind == "cloudflare-workers" and item["affected"]:
            add_command(
                commands, category="infra-validate", cwd=cwd,
                command="./node_modules/.bin/wrangler deploy --dry-run", source=rel(root, path),
            )
        if kind == "docker" and item["affected"]:
            add_command(commands, category="container-build", cwd=cwd, command="docker build .", source=rel(root, path))
    database_dirs: set[tuple[Path, str]] = set()
    for config in walk_files(view, {"config.toml"}):
        if config.parent.name == "supabase":
            database_dirs.add((config.parent, "supabase"))
    for schema in walk_files(view, {"schema.prisma"}):
        database_dirs.add((schema.parent, "prisma"))
    for relative in view.directories:
        directory = root / relative
        if directory.name == "supabase" and view.is_dir(directory / "migrations"):
            database_dirs.add((directory, "supabase"))
    for directory, kind in sorted(database_dirs, key=lambda item: (str(item[0]), item[1])):
        item = capability(view, changed, kind, directory)
        result.append(item)
        if not item["affected"]:
            continue
        cwd = rel(root, directory.parent) if directory.parent != root else "."
        if kind == "prisma":
            add_command(
                commands, category="schema-validate", cwd=cwd,
                command="./node_modules/.bin/prisma validate", source=rel(root, directory),
            )
        elif view.is_file(directory / "config.toml"):
            add_command(
                commands, category="schema-validate", cwd=cwd,
                command="./node_modules/.bin/supabase db lint --level error", source=rel(root, directory),
            )
    return sorted(result, key=lambda item: (item["kind"], item["evidence"]))


def observability_tools(view: RepoView) -> list[dict[str, Any]]:
    """Report error-tracking, analytics, and telemetry SDKs declared in dependency manifests."""
    found: dict[str, list[str]] = {}
    for manifest in walk_files(view, set(OBSERVABILITY_MANIFESTS)):
        text = view.read_text(manifest)
        if manifest.name == "package.json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            text = "\n".join(
                name for key in PACKAGE_DEPENDENCY_KEYS
                if isinstance(data.get(key), dict) for name in data[key]
            )
        for tool, pattern in OBSERVABILITY_RULES:
            if pattern.search(text):
                found.setdefault(tool, []).append(rel(view.root, manifest))
    return [{"tool": tool, "evidence": paths} for tool, paths in sorted(found.items())]


def workflows(view: RepoView) -> list[dict[str, Any]]:
    root = view.root
    directory = root / ".github" / "workflows"
    if not view.is_dir(directory):
        return []
    result: list[dict[str, Any]] = []
    paths = [
        root / filename for filename in view.files
        if Path(filename).parent.as_posix() == ".github/workflows"
        and Path(filename).suffix in {".yml", ".yaml"}
        and filename not in view.symlinks
    ]
    for path in sorted(paths):
        lower = view.read_text(path).lower()
        semantic_lines = [line for line in lower.splitlines() if not line.lstrip().startswith("#")]
        semantic = "\n".join(semantic_lines)
        name_match = re.search(r"^name:\s*(.+)$", semantic, re.M)
        identity = f"{path.stem} {name_match.group(1) if name_match else ''}"
        if (
            "pull_request" in semantic
            and "review" in identity
            and re.search(r"(?:gemini|claude|openai|codex|coderabbit)", semantic)
        ):
            category = "ai_review"
        elif re.search(r"^\s*(?:schedule|cron):", semantic, re.M):
            category = "hosted_schedule"
        elif (
            re.search(
                r"^\s{2,8}[\w.-]*(?:deploy|publish|release|backup|watchdog|scrap|indexnow)[\w.-]*:\s*$",
                semantic, re.M,
            )
            or re.search(
                r"(?:netlify\s+deploy|wrangler\s+deploy|railway\s+up|fly(?:ctl)?\s+deploy|"
                r"npm\s+publish|gh\s+release\s+create|actions/deploy-pages|"
                r"cloudflare/pages-action|supabase\s+db\s+push|wmill\s+sync)",
                semantic,
            )
        ):
            category = "hosted_delivery"
        elif "pull_request" in semantic:
            category = "pr_validation"
        else:
            category = "other"
        result.append({"path": rel(root, path), "category": category})
    return result


def is_lockfile_path(path: str) -> bool:
    return Path(path).name in LOCKFILE_NAMES


def is_doc_path(path: str) -> bool:
    file_path = Path(path)
    name = file_path.name
    if name.lower() in AGENT_INSTRUCTION_NAMES:
        return False
    suffix = file_path.suffix.lower()
    if suffix in DOC_EXTENSIONS or name in DOC_BASENAMES:
        return True
    return suffix == ".txt" and path.lower().startswith("docs/")


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path))


def is_coverage_target_path(path: str) -> bool:
    if is_test_path(path) or is_lockfile_path(path) or is_doc_path(path):
        return False
    if COVERAGE_EXCLUDED_PATH_RE.search(path):
        return False
    return Path(path).suffix.lower() in EXECUTABLE_CODE_EXTENSIONS


def is_dotenv_secret_path(path: str) -> bool:
    name = Path(path).name.lower()
    if name == ".env":
        return True
    if not name.startswith(".env."):
        return False
    return not any(name.endswith(suffix) for suffix in DOTENV_SAFE_SUFFIXES)


def _commit_parent(root: Path, commit_id: str) -> str | None:
    header = git(root, "cat-file", "-p", commit_id).split("\n\n", 1)[0]
    parents = [line.split(" ", 1)[1] for line in header.splitlines() if line.startswith("parent ")]
    if not parents:
        return None
    parent = parents[0]
    available = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{parent}^{{commit}}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    if available.returncode:
        raise RuntimeError(
            f"Parent of {commit_id} is unavailable; fetch enough history before commit discovery"
        )
    return parent


def _head_exists(root: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "HEAD"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    return result.returncode == 0


def _parse_diff_check_output(stdout: str) -> list[str]:
    """Keep only git diagnostic headers; drop echoed raw source lines to avoid leaking secrets."""
    issues: list[str] = []
    expect_source_line = False
    for raw_line in stdout.split("\n"):
        if expect_source_line:
            expect_source_line = False
            continue
        if not raw_line:
            continue
        if DIFF_CHECK_HEADER_RE.match(raw_line):
            issues.append(raw_line)
            expect_source_line = not raw_line.endswith(
                ("leftover conflict marker", "new blank line at EOF.")
            )
    return issues


def _run_diff_check(root: Path, *args: str, diff_tree: bool = False) -> list[str]:
    cmd = [
        "git", "-C", str(root), "-c", "core.quotepath=false",
        "diff-tree" if diff_tree else "diff",
        "--no-ext-diff", "--no-textconv", "--check", *args,
    ]
    env = {**os.environ, "LC_ALL": "C"}
    result = subprocess.run(
        cmd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode == 0:
        return []
    stdout = result.stdout.decode("utf-8", errors="surrogateescape")
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    issues = _parse_diff_check_output(stdout)
    if issues:
        return issues
    if stderr:
        raise RuntimeError(stderr)
    return ["git diff --check reported an unparsed diagnostic"]


def collect_diff_check(
    root: Path, mode: str, base: str | None, commit_ref: str | None, commit_parent: str | None,
) -> dict[str, Any]:
    issues: list[str] = []
    if mode == "staged":
        issues = _run_diff_check(root, "--cached")
    elif mode == "local":
        if _head_exists(root):
            issues = _run_diff_check(root, "HEAD")
        else:
            issues = list(dict.fromkeys([
                *_run_diff_check(root, "--cached"),
                *_run_diff_check(root),
            ]))
    elif mode == "branch":
        if base:
            issues = _run_diff_check(root, f"{base}...HEAD")
    elif mode == "commit" and commit_ref:
        if commit_parent:
            issues = _run_diff_check(root, commit_parent, commit_ref)
        else:
            issues = _run_diff_check(
                root, "--root", "--no-commit-id", "-r", commit_ref, diff_tree=True,
            )
    truncated = len(issues) > MAX_DIFF_CHECK_ISSUES
    return {
        "ok": not issues,
        "issue_count": len(issues),
        "issues": issues[:MAX_DIFF_CHECK_ISSUES],
        "truncated": truncated,
    }


def _scan_text_lines_for_secrets(
    path: str, lines: Iterable[tuple[int, str]], findings: list[dict[str, Any]],
) -> None:
    seen: set[tuple[str, int, str]] = {
        (item["file"], item["line"], item["type"]) for item in findings
    }
    for line_no, text in lines:
        if len(findings) >= MAX_SECRET_FINDINGS:
            return
        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                if PLACEHOLDER_SECRET_RE.search(match.group(0)):
                    continue
                key = (path, line_no, label)
                if key not in seen:
                    seen.add(key)
                    findings.append({"file": path, "line": line_no, "type": label})
                if len(findings) >= MAX_SECRET_FINDINGS:
                    return
                break


def _scan_unified_diff_for_secrets(patch: str, findings: list[dict[str, Any]]) -> None:
    current_file: str | None = None
    line_no = 0
    remaining_old = 0
    remaining_new = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    for raw_line in patch.split("\n"):
        if len(findings) >= MAX_SECRET_FINDINGS:
            return
        if remaining_old > 0 or remaining_new > 0:
            if raw_line.startswith("+"):
                if current_file is not None:
                    _scan_text_lines_for_secrets(current_file, [(line_no, raw_line[1:])], findings)
                line_no += 1
                remaining_new = max(0, remaining_new - 1)
            elif raw_line.startswith("-"):
                remaining_old = max(0, remaining_old - 1)
            elif raw_line.startswith(" "):
                line_no += 1
                remaining_old = max(0, remaining_old - 1)
                remaining_new = max(0, remaining_new - 1)
            elif raw_line.startswith("\\"):
                continue
            continue

        if raw_line.startswith("diff --git "):
            current_file = None
            continue
        if raw_line.startswith("+++ "):
            target = raw_line[4:]
            if target == "/dev/null":
                current_file = None
            elif target.startswith("b/"):
                current_file = target[2:]
            else:
                current_file = target
            continue
        if raw_line.startswith("--- "):
            continue
        hunk_match = hunk_re.match(raw_line)
        if hunk_match:
            remaining_old = int(hunk_match.group(1)) if hunk_match.group(1) is not None else 1
            line_no = int(hunk_match.group(2))
            remaining_new = int(hunk_match.group(3)) if hunk_match.group(3) is not None else 1
            continue


def _deleted_paths(
    root: Path, mode: str, base: str | None, commit_ref: str | None, commit_parent: str | None,
) -> set[str]:
    diff_args = ("--name-only", "-z", "--no-renames", "--diff-filter=D")
    if mode == "staged":
        return set(split_z(git(root, "diff", "--cached", *diff_args)))
    if mode == "local":
        if _head_exists(root):
            return set(split_z(git(root, "diff", *diff_args, "HEAD")))
        return set()
    if mode == "branch" and base:
        return set(split_z(git(root, "diff", *diff_args, f"{base}...HEAD")))
    if mode == "commit" and commit_ref and commit_parent:
        return set(split_z(git(root, "diff", *diff_args, commit_parent, commit_ref)))
    return set()


def _iter_untracked_text_files(root: Path) -> Iterable[tuple[str, bytes]]:
    for rel_path in sorted(split_z(git(root, "ls-files", "--others", "--exclude-standard", "-z"))):
        candidate = root / rel_path
        try:
            if candidate.is_symlink():
                candidate.resolve(strict=True).relative_to(root)
            if not candidate.is_file() or candidate.stat().st_size > MAX_UNTRACKED_SCAN_BYTES:
                continue
            raw = candidate.read_bytes()
        except (OSError, ValueError):
            continue
        if b"\0" in raw[:8192]:
            continue
        yield rel_path, raw


def collect_secret_findings(
    root: Path, mode: str, changed: list[str], base: str | None,
    commit_ref: str | None, commit_parent: str | None,
    deleted: set[str],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for path in changed:
        if path not in deleted and is_dotenv_secret_path(path):
            findings.append({"file": path, "line": 1, "type": "dotenv-file"})
            if len(findings) >= MAX_SECRET_FINDINGS:
                return findings

    diff_common = (
        "-c", "core.quotepath=false",
        "-c", "diff.mnemonicPrefix=false",
        "-c", "diff.noprefix=false",
        "diff", "-U0", "--no-renames", "--no-ext-diff", "--no-textconv",
    )

    def raw_git_text(*args: str) -> str:
        return git_bytes(root, *args).decode("utf-8", errors="surrogateescape")

    if mode == "staged":
        patch = raw_git_text(*diff_common, "--cached")
        _scan_unified_diff_for_secrets(patch, findings)
    elif mode == "local":
        if _head_exists(root):
            _scan_unified_diff_for_secrets(raw_git_text(*diff_common, "HEAD"), findings)
        else:
            _scan_unified_diff_for_secrets(raw_git_text(*diff_common, "--cached"), findings)
            _scan_unified_diff_for_secrets(raw_git_text(*diff_common), findings)
        for rel_path, raw in _iter_untracked_text_files(root):
            if len(findings) >= MAX_SECRET_FINDINGS:
                break
            text_lines = enumerate(raw.decode("utf-8", errors="replace").split("\n"), start=1)
            _scan_text_lines_for_secrets(rel_path, text_lines, findings)
    elif mode == "branch" and base:
        patch = raw_git_text(*diff_common, f"{base}...HEAD")
        _scan_unified_diff_for_secrets(patch, findings)
    elif mode == "commit" and commit_ref:
        if commit_parent:
            patch = raw_git_text(*diff_common, commit_parent, commit_ref)
        else:
            patch = raw_git_text(
                "-c", "core.quotepath=false",
                "-c", "diff.mnemonicPrefix=false", "-c", "diff.noprefix=false",
                "diff-tree", "--root", "--no-commit-id", "-p", "-U0", "-r", "--no-renames",
                "--no-ext-diff", "--no-textconv", commit_ref,
            )
        _scan_unified_diff_for_secrets(patch, findings)

    return sorted(findings, key=lambda item: (item["file"], item["line"], item["type"]))


def _parse_numstat_z(output: str) -> dict[str, tuple[int, int]]:
    stats: dict[str, tuple[int, int]] = {}
    for record in split_z(output):
        parts = record.split("\t", 2)
        if len(parts) != 3:
            continue
        added_s, removed_s, path = parts
        added = int(added_s) if added_s.isdigit() else 0
        removed = int(removed_s) if removed_s.isdigit() else 0
        prev_add, prev_rem = stats.get(path, (0, 0))
        stats[path] = (prev_add + added, prev_rem + removed)
    return stats


def collect_diff_stats(
    root: Path, mode: str, changed: list[str], base: str | None,
    commit_ref: str | None, commit_parent: str | None,
    deleted: set[str],
) -> dict[str, Any]:
    numstat_args = (
        "-c", "core.quotepath=false", "diff",
        "--numstat", "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
    )
    per_file: dict[str, tuple[int, int]] = {}
    if mode == "staged":
        per_file = _parse_numstat_z(git(root, *numstat_args, "--cached"))
    elif mode == "local":
        if _head_exists(root):
            per_file = _parse_numstat_z(git(root, *numstat_args, "HEAD"))
        else:
            per_file = _parse_numstat_z(git(root, *numstat_args, "--cached"))
            for path, (a, r) in _parse_numstat_z(git(root, *numstat_args)).items():
                pa, pr = per_file.get(path, (0, 0))
                per_file[path] = (pa + a, pr + r)
        for rel_path, raw in _iter_untracked_text_files(root):
            per_file[rel_path] = (len(raw.splitlines()), 0)
    elif mode == "branch" and base:
        per_file = _parse_numstat_z(git(root, *numstat_args, f"{base}...HEAD"))
    elif mode == "commit" and commit_ref:
        if commit_parent:
            per_file = _parse_numstat_z(git(root, *numstat_args, commit_parent, commit_ref))
        else:
            output = git(
                root, "-c", "core.quotepath=false", "diff-tree",
                "--root", "--no-commit-id", "--numstat", "-z", "-r", "--no-renames",
                "--no-ext-diff", "--no-textconv", commit_ref,
            )
            per_file = _parse_numstat_z(output)

    total_added = sum(a for a, _ in per_file.values())
    total_removed = sum(r for _, r in per_file.values())
    non_test_added = 0
    non_test_removed = 0
    non_test_files = 0
    for path in changed:
        if is_test_path(path) or is_lockfile_path(path) or is_doc_path(path):
            continue
        non_test_files += 1
        a, r = per_file.get(path, (0, 0))
        non_test_added += a
        non_test_removed += r

    docs_only = bool(changed) and all(is_doc_path(path) for path in changed)
    lockfile_only = bool(changed) and all(is_lockfile_path(path) for path in changed)
    has_ui_changes = any(
        UI_PATH_RE.search(path) and not is_test_path(path) and not is_doc_path(path)
        for path in changed
    )
    coverage_target_files = [
        path for path in changed
        if path not in deleted and is_coverage_target_path(path)
    ]
    return {
        "files_changed": len(changed),
        "lines_added": total_added,
        "lines_removed": total_removed,
        "total_loc": total_added + total_removed,
        "non_test_files": non_test_files,
        "non_test_loc": non_test_added + non_test_removed,
        "docs_only": docs_only,
        "lockfile_only": lockfile_only,
        "has_ui_changes": has_ui_changes,
        "coverage_target_files": coverage_target_files,
        "has_executable_changes": bool(coverage_target_files),
    }


def classify_risk(changed: list[str], diff_stats: dict[str, Any]) -> tuple[str, list[str]]:
    reasons: list[str] = []
    seen: set[str] = set()
    for path in changed:
        if is_doc_path(path):
            continue
        test_only = is_test_path(path)
        for label, pattern in HIGH_RISK_RULES:
            if test_only and label in {"auth-security", "billing-payments"}:
                continue
            if pattern.search(path):
                tag = f"{label}:{path}"
                if tag not in seen:
                    seen.add(tag)
                    reasons.append(tag)
    if reasons:
        return "high_risk", sorted(reasons)
    if (
        not changed
        or diff_stats["docs_only"]
        or diff_stats["lockfile_only"]
        or (diff_stats["non_test_loc"] <= 40 and len(changed) <= 3)
    ):
        return "trivial", []
    return "standard", []


def mixed_staged_files(root: Path, mode: str, staged_paths: list[str]) -> list[str]:
    if mode != "staged" or not staged_paths:
        return []
    diff_args = ("--name-only", "-z", "--no-renames", "--diff-filter=ACDMRTUXB")
    unstaged = set(split_z(git(root, "diff", *diff_args)))
    return sorted(set(staged_paths) & unstaged)


def discover(
    start: Path, mode: str, base: str | None = None, commit: str = "HEAD",
    preflight: bool = False,
) -> dict[str, Any]:
    root = git_root(start)
    effective_mode = mode
    if mode == "auto":
        staged, _ = changed_files(root, "staged", base, commit)
        if staged:
            effective_mode = "staged"
        else:
            local, _ = changed_files(root, "local", base, commit)
            effective_mode = "local" if local else "branch"
    changed, selected_base = changed_files(root, effective_mode, base, commit)
    commit_ref = (
        git(root, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        if effective_mode == "commit"
        else None
    )
    commit_parent = _commit_parent(root, commit_ref) if commit_ref else None
    head = git(root, "rev-parse", "HEAD", allow_failure=True).strip() or None
    index_fingerprint = None
    if effective_mode == "staged":
        index_state = git_bytes(root, "ls-files", "--stage", "-z")
        index_fingerprint = hashlib.sha256(index_state).hexdigest()

    deleted = _deleted_paths(root, effective_mode, selected_base, commit_ref, commit_parent)
    diff_check = collect_diff_check(root, effective_mode, selected_base, commit_ref, commit_parent)
    secret_findings = collect_secret_findings(
        root, effective_mode, changed, selected_base, commit_ref, commit_parent, deleted,
    )
    diff_stats = collect_diff_stats(
        root, effective_mode, changed, selected_base, commit_ref, commit_parent, deleted,
    )
    risk_tier, risk_reasons = classify_risk(changed, diff_stats)
    mixed = mixed_staged_files(root, effective_mode, changed)
    preflight_ok = bool(diff_check["ok"] and not secret_findings and not mixed)
    simplify_candidate = (
        not preflight and effective_mode != "staged" and diff_stats["non_test_loc"] >= 30
        and not diff_stats["docs_only"] and not diff_stats["lockfile_only"]
    )

    if preflight:
        source = (
            "working-tree" if effective_mode == "local"
            else "index" if effective_mode == "staged"
            else f"commit:{commit_ref or head}"
        )
        return {
            "schema_version": 6, "root": str(root), "mode": effective_mode,
            "requested_mode": mode, "preflight": True, "evidence_source": source,
            "base": selected_base, "commit": commit_ref,
            "head": head, "index_fingerprint": index_fingerprint,
            "changed_files": changed, "mixed_staged_files": mixed,
            "diff_check": diff_check, "secret_findings": secret_findings,
            "diff_stats": diff_stats, "risk_tier": risk_tier,
            "risk_reasons": risk_reasons, "preflight_ok": preflight_ok, "simplify_candidate": simplify_candidate,
        }

    view = RepoView.create(root, effective_mode, commit)
    commands: list[dict[str, Any]] = []
    units = javascript_units(view, changed, commands)
    units.extend(python_units(view, changed, commands))
    units.extend(other_units(view, changed, commands))
    caps = capabilities(view, changed, commands)
    divergence = worktree_divergence(root, effective_mode, view.ref)
    if divergence:
        for command_item in commands:
            command_item["selected"] = False
            command_item["execution_note"] = (
                "working tree differs from frozen evidence; isolate the target or inspect divergence before execution"
            )
    workflow_list = workflows(view)
    return {
        "schema_version": 6, "root": str(root), "mode": effective_mode,
        "requested_mode": mode, "evidence_source": view.source,
        "base": selected_base, "commit": view.ref if effective_mode == "commit" else None,
        "head": head, "index_fingerprint": index_fingerprint, "changed_files": changed,
        "mixed_staged_files": mixed, "worktree_divergence": divergence,
        "diff_check": diff_check, "secret_findings": secret_findings,
        "diff_stats": diff_stats, "risk_tier": risk_tier,
        "risk_reasons": risk_reasons, "preflight_ok": preflight_ok, "simplify_candidate": simplify_candidate,
        "has_pr_ci": any(item["category"] == "pr_validation" for item in workflow_list),
        "instructions": instruction_files(view, changed),
        "units": sorted(units, key=lambda item: (item["ecosystem"], item["path"])),
        "verification_commands": sorted(
            commands, key=lambda item: (item["cwd"], item["category"], item["command"]),
        ),
        "capabilities": caps, "workflows": workflow_list,
        "observability": observability_tools(view),
    }


def describe_schema() -> dict[str, Any]:
    """Return output schema, mode proof contracts, and classifier inventories."""
    preflight_fields = {
        "schema_version": "Integer schema version (6).",
        "root": "Resolved repository root path.",
        "mode": "Effective discovery mode (staged, local, branch, commit).",
        "requested_mode": "Mode passed on CLI (including auto).",
        "preflight": "True when --preflight was requested.",
        "evidence_source": "Exact tree read for evidence (working-tree, index, or commit:<sha>).",
        "base": "Resolved base ref in branch mode, or null.",
        "commit": "Resolved commit SHA in commit mode, or null.",
        "head": "Current HEAD commit SHA, or null if unborn.",
        "index_fingerprint": "SHA-256 fingerprint of staged index entries in staged mode, or null.",
        "changed_files": "Sorted repo-relative paths changed in the selected mode.",
        "mixed_staged_files": "Staged files that also have unstaged modifications (staged mode).",
        "diff_check": "Result of git diff --check (ok, issue_count, issues, truncated).",
        "secret_findings": "Detected credential locations (file, line, type only; no raw values).",
        "diff_stats": "Change size, classification flags, and executable coverage targets.",
        "risk_tier": "Default effort tier: trivial, standard, or high_risk.",
        "risk_reasons": "High-risk path rule matches (<category>:<path>).",
        "preflight_ok": "True when diff_check.ok and both secret_findings and mixed_staged_files are empty.",
        "simplify_candidate": "True when non-preflight, non-staged, non-docs/lockfile, and non_test_loc >= 30.",
    }
    full_fields = {
        **{k: v for k, v in preflight_fields.items() if k != "preflight"},
        "worktree_divergence": "Working-tree paths differing from the frozen evidence tree; disables auto-selection when non-empty.",
        "has_pr_ci": "True when any workflow has category pr_validation.",
        "instructions": "Applicable AGENTS.md / CLAUDE.md files from root to changed directories.",
        "units": "Detected language/package units intersecting changed files.",
        "verification_commands": "Discovered commands with category, cwd, command, source, safety, reason, and selected.",
        "capabilities": "Detected deploy/runtime/test/database capabilities with evidence and affected flag.",
        "workflows": "Detected .github/workflows entries with path and category.",
        "observability": "Error-tracking, analytics, or telemetry SDKs declared in dependency manifests ({tool, evidence}).",
    }
    diff_stats_fields = {
        "files_changed": "Count of changed_files.",
        "lines_added": "Total added lines across changed files.",
        "lines_removed": "Total removed lines across changed files.",
        "total_loc": "lines_added + lines_removed.",
        "non_test_files": "Changed files excluding tests, lockfiles, and docs.",
        "non_test_loc": "Added + removed lines in non_test_files.",
        "docs_only": "True when all changed files are docs (excluding agent instruction files).",
        "lockfile_only": "True when all changed files are lockfiles.",
        "has_ui_changes": "True when non-test, non-doc UI paths changed.",
        "coverage_target_files": "Non-deleted executable production files eligible for diff coverage.",
        "has_executable_changes": "True when coverage_target_files is non-empty.",
    }
    mode_proof_requirements = {
        "branch": {
            "evidence_source": "commit:<HEAD>",
            "identity_field": "head",
            "coverage_verified_head_required": True,
            "worktree_divergence_must_be_empty": True,
        },
        "commit": {
            "evidence_source": "commit:<commit>",
            "identity_field": "commit",
            "coverage_verified_head_required": False,
            "worktree_divergence_must_be_empty": True,
        },
        "staged": {
            "evidence_source": "index",
            "identity_field": "index_fingerprint",
            "coverage_verified_head_required": False,
            "worktree_divergence_must_be_empty": True,
            "mixed_staged_files_must_be_empty": True,
        },
        "local": {
            "evidence_source": "working-tree",
            "identity_field": None,
            "coverage_verified_head_required": False,
            "worktree_divergence_must_be_empty": False,
        },
    }
    return {
        "schema_version": 6,
        "modes": ["auto", "staged", "local", "branch", "commit"],
        "mode_proof_requirements": mode_proof_requirements,
        "preflight_fields": preflight_fields,
        "full_fields": full_fields,
        "diff_stats_fields": diff_stats_fields,
        "risk_tiers": ["trivial", "standard", "high_risk"],
        "high_risk_categories": [label for label, _ in HIGH_RISK_RULES],
        "command_classes": COMMAND_CLASSES,
        "preferred_js_scripts": {k: list(v) for k, v in PREFERRED_JS_SCRIPTS.items()},
        "workflow_categories": list(WORKFLOW_CATEGORIES),
        "observability": {
            "manifests": sorted(OBSERVABILITY_MANIFESTS),
            "tools": [tool for tool, _ in OBSERVABILITY_RULES],
            "package_json_keys": list(PACKAGE_DEPENDENCY_KEYS),
            "matching": "package.json inspects dependency names only; other manifests match text.",
        },
        "secret_types": ["dotenv-file", *(label for label, _ in SECRET_PATTERNS)],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Path inside the Git repository")
    parser.add_argument("--mode", choices=("auto", "staged", "local", "branch", "commit"), default="auto")
    parser.add_argument("--base", help="Explicit branch/PR base ref")
    parser.add_argument("--commit", default="HEAD", help="Commit to inspect in commit mode")
    parser.add_argument(
        "--preflight", action="store_true",
        help="Run fast mechanical checks only (scope, diff --check, secrets, risk); exit 1 on failure",
    )
    parser.add_argument(
        "--describe", action="store_true",
        help="Print output schema, mode proof contracts, and classifier inventories as JSON",
    )
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args(argv)
    if args.describe:
        print(json.dumps(describe_schema(), indent=2 if args.pretty else None, sort_keys=True))
        return 0
    try:
        profile = discover(Path(args.root), args.mode, args.base, args.commit, preflight=args.preflight)
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(profile, indent=2 if args.pretty else None, sort_keys=True))
    if args.preflight and not profile["preflight_ok"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
