"""Count distinct user message IDs in selected JSONL transcripts without printing text."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote


# Provider wrappers, imported history and automated follow-ups are not new requests.
EXCLUDED = (
    "# AGENTS.md", "<environment_context>", "<turn_aborted", "<system-reminder",
    "<local-command", "<subagent", "<t3_code_instructions>", "<truncated ",
    "[T3 Code:", "[Historical ", "Context handoff", "Delegated task ",
    "Update on pull request ", "This session is being continued",
)

DEFAULT_T3_DB = Path.home() / ".t3" / "userdata" / "statev2.sqlite"
_MAX_CLOCK_LEAD_SECONDS = 15.0
_MAX_QUEUE_DELAY_SECONDS = 86400.0


def user_message(row):
    """Return provider, stable ID (if present), and original user text."""
    kind = row.get("type")
    if kind == "response_item":
        message = row.get("payload")
        if (not isinstance(message, dict) or message.get("type") != "message"
                or message.get("role") != "user"):
            return
        provider, key = "codex", message.get("id")
    elif kind == "user":
        message = row.get("message")
        if row.get("isMeta") or row.get("isSidechain") or not isinstance(message, dict):
            return
        provider, key = "claude", row.get("uuid")
    elif kind == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
        provider, key, message = "antigravity", row.get("id"), row
    else:
        return

    body = message.get("content")
    if isinstance(body, list):
        body = " ".join(
            part["text"] for part in body
            if isinstance(part, dict) and part.get("type") in ("text", "input_text")
            and isinstance(part.get("text"), str)
        )
    if not isinstance(body, str):
        return
    if provider == "antigravity":
        body = body.removeprefix("<USER_REQUEST>").partition("</USER_REQUEST>")[0]
        if "<user_request>" in body:
            body = body.partition("<user_request>")[2].partition("</user_request>")[0]
    text = body.strip().partition("<assistant_citations>")[0].partition("<t3_context")[0]
    if text and not text.startswith(EXCLUDED):
        return provider, key, text


def antigravity_conversation_id(path):
    """Extract the Antigravity conversation UUID from a brain log path, if present."""
    parts = Path(path).parts
    for index in range(len(parts) - 4):
        if (parts[index] == "brain" and parts[index + 1]
                and parts[index + 2] == ".system_generated"
                and parts[index + 3] == "logs"):
            return parts[index + 1]
    return None


def _parse_iso_timestamp(value):
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _normalize_text(text):
    return text.strip().partition("<assistant_citations>")[0].partition("<t3_context")[0].strip()


class _T3MessageResolver:
    """Read-only lookup from Antigravity transcript rows to T3 message IDs."""

    REQUIRED_TABLES = (
        "orchestration_v2_projection_provider_threads",
        "orchestration_v2_projection_messages",
    )

    def __init__(self, db_path):
        resolved = Path(db_path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(2, "No such file or directory")
        uri = f"file:{quote(str(resolved))}?mode=ro"
        self._connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            tables = {
                row[0] for row in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not set(self.REQUIRED_TABLES).issubset(tables):
                raise sqlite3.DatabaseError("Missing required T3 message tables")
            self._conv_to_threads = self._load_conversation_map()
            self._thread_messages = {}
        except Exception:
            self._connection.close()
            raise

    def close(self):
        self._connection.close()

    def _load_conversation_map(self):
        mapping = {}
        query = (
            "SELECT provider_thread_id, thread_id, payload_json "
            "FROM orchestration_v2_projection_provider_threads "
            "WHERE provider = 'antigravity'"
        )
        for provider_thread_id, thread_id, payload_json in self._connection.execute(query):
            if not isinstance(thread_id, str) or not thread_id.strip():
                continue
            conv_ids = set()
            if isinstance(provider_thread_id, str) and ":native-thread:" in provider_thread_id:
                suffix = provider_thread_id.rsplit(":native-thread:", 1)[1]
                if suffix and not suffix.startswith("pending"):
                    conv_ids.add(suffix)
            if isinstance(payload_json, str) and payload_json:
                try:
                    payload = json.loads(payload_json)
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    ref = payload.get("nativeThreadRef")
                    if isinstance(ref, dict):
                        native_id = ref.get("nativeId")
                        if isinstance(native_id, str) and native_id.strip():
                            conv_ids.add(native_id.strip())
            for conv_id in conv_ids:
                threads = mapping.setdefault(conv_id, [])
                if thread_id not in threads:
                    threads.append(thread_id)
        return mapping

    def _messages_for_thread(self, thread_id):
        cached = self._thread_messages.get(thread_id)
        if cached is not None:
            return cached
        messages = []
        query = (
            "SELECT message_id, created_at, payload_json "
            "FROM orchestration_v2_projection_messages "
            "WHERE thread_id = ? AND role = 'user'"
        )
        for message_id, created_at, payload_json in self._connection.execute(query, (thread_id,)):
            if not isinstance(message_id, str) or not message_id.strip():
                continue
            if not isinstance(payload_json, str) or not payload_json:
                continue
            try:
                payload = json.loads(payload_json)
            except ValueError:
                continue
            if not isinstance(payload, dict) or payload.get("createdBy") != "user":
                continue
            raw_text = payload.get("text")
            if not isinstance(raw_text, str):
                continue
            normalized = _normalize_text(raw_text)
            if not normalized:
                continue
            messages.append((message_id.strip(), normalized, _parse_iso_timestamp(created_at)))
        self._thread_messages[thread_id] = messages
        return messages

    def resolve(self, path, text, created_at):
        conv_id = antigravity_conversation_id(path)
        if not conv_id:
            return None
        thread_ids = self._conv_to_threads.get(conv_id)
        if not thread_ids:
            return None
        target = _normalize_text(text)
        candidates = {}
        for thread_id in thread_ids:
            for message_id, message_text, message_ts in self._messages_for_thread(thread_id):
                if message_text == target and message_id not in candidates:
                    candidates[message_id] = message_ts
        if not candidates:
            return None
        row_ts = _parse_iso_timestamp(created_at)
        if len(candidates) == 1:
            message_id, message_ts = next(iter(candidates.items()))
            if row_ts is not None and message_ts is not None:
                delta = row_ts - message_ts
                if not (-_MAX_CLOCK_LEAD_SECONDS <= delta <= _MAX_QUEUE_DELAY_SECONDS):
                    return None
            return message_id
        if row_ts is None:
            return None
        scored = []
        for message_id, message_ts in candidates.items():
            if message_ts is None:
                continue
            delta = row_ts - message_ts
            if -_MAX_CLOCK_LEAD_SECONDS <= delta <= _MAX_QUEUE_DELAY_SECONDS:
                scored.append((abs(delta), message_id))
        if not scored:
            return None
        scored.sort()
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            return None
        return scored[0][1]


def count_messages(paths, phrases, t3_db=None, *, lazy_t3_db=False):
    terms = [phrase.casefold() for phrase in phrases]
    seen = set()
    duplicates = missing_id = malformed = 0
    resolver = None
    resolver_failed = False

    def get_resolver():
        nonlocal resolver, resolver_failed
        if resolver is not None or resolver_failed or t3_db is None:
            return resolver
        try:
            resolver = _T3MessageResolver(t3_db)
        except (OSError, sqlite3.Error):
            if not lazy_t3_db:
                raise
            resolver_failed = True
            return None
        return resolver

    if t3_db is not None and not lazy_t3_db:
        resolver = _T3MessageResolver(t3_db)

    try:
        for path in dict.fromkeys(paths):
            with path.open("rb") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        malformed += 1
                        continue
                    if not isinstance(row, dict):
                        malformed += 1
                        continue
                    message = user_message(row)
                    if message is None:
                        continue
                    provider, key, text = message
                    folded = text.casefold()
                    if not any(term in folded for term in terms):
                        continue
                    if (not isinstance(key, str) or not key.strip()) and provider == "antigravity":
                        active_resolver = get_resolver()
                        if active_resolver is not None:
                            key = active_resolver.resolve(path, text, row.get("created_at"))
                    if not isinstance(key, str) or not key.strip():
                        missing_id += 1
                    elif (provider, key) in seen:
                        duplicates += 1
                    else:
                        seen.add((provider, key))
    finally:
        if resolver is not None:
            resolver.close()

    return dict(unique_ids=len(seen), duplicate_rows=duplicates,
                rows_without_id=missing_id, malformed_rows=malformed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contains", action="append", required=True,
                        help="Case-insensitive literal phrase. Repeat for alternatives.")
    db_group = parser.add_mutually_exclusive_group()
    db_group.add_argument("--t3-db", type=Path, default=None,
                          help="Read-only T3 statev2.sqlite path for resolving Antigravity IDs.")
    db_group.add_argument("--no-t3-db", action="store_true",
                          help="Disable automatic T3 statev2.sqlite lookup for Antigravity rows.")
    parser.add_argument("files", type=Path, nargs="+", help="Sampled JSONL files")
    args = parser.parse_args()
    if any(not phrase.strip() for phrase in args.contains):
        parser.error("Give a non-empty search phrase.")

    if args.no_t3_db:
        t3_db, lazy_t3_db = None, False
    elif args.t3_db is not None:
        t3_db, lazy_t3_db = args.t3_db, False
    elif DEFAULT_T3_DB.is_file():
        t3_db, lazy_t3_db = DEFAULT_T3_DB, True
    else:
        t3_db, lazy_t3_db = None, False

    try:
        print(json.dumps(count_messages(args.files, args.contains, t3_db=t3_db, lazy_t3_db=lazy_t3_db)))
    except sqlite3.Error:
        parser.error("Cannot read the T3 database (invalid or unreadable SQLite store).")
    except OSError as error:
        if args.t3_db is not None and not args.t3_db.is_file():
            parser.error(f"Cannot read the T3 database ({error.strerror}).")
        parser.error(f"Cannot read a transcript ({error.strerror}).")


if __name__ == "__main__":
    main()
