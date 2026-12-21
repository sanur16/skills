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


def _normalize_text(text):
    return text.strip().partition("<assistant_citations>")[0].partition("<t3_context")[0].strip()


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
    text = _normalize_text(body)
    if text and not text.startswith(EXCLUDED):
        return provider, key, text


def antigravity_conversation_id(path):
    """Extract the Antigravity conversation UUID from a brain log path, if present."""
    parts = Path(path).resolve().parts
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


def _in_delivery_window(row_ts, message_ts):
    delta = row_ts - message_ts
    return -_MAX_CLOCK_LEAD_SECONDS <= delta <= _MAX_QUEUE_DELAY_SECONDS


def _match_events_to_candidates(events, candidates):
    """Match distinct transcript events one-to-one with T3 messages in chronological order.

    events: list of (event_key, row_ts)
    candidates: list of (message_id, message_ts)
    Returns {event_key: message_id} for unambiguous matches only.
    """
    if not events or not candidates:
        return {}

    if len(events) == 1 and len(candidates) == 1:
        (event_key, row_ts), (message_id, message_ts) = events[0], candidates[0]
        if row_ts is not None and message_ts is not None and not _in_delivery_window(row_ts, message_ts):
            return {}
        return {event_key: message_id}

    timed_events = sorted(
        [(event_key, row_ts) for event_key, row_ts in events if row_ts is not None],
        key=lambda item: (item[1], str(item[0])),
    )
    timed_candidates = sorted(
        [(message_id, message_ts) for message_id, message_ts in candidates if message_ts is not None],
        key=lambda item: (item[1], item[0]),
    )
    if not timed_events or not timed_candidates:
        return {}

    k_len, m_len = len(timed_events), len(timed_candidates)
    # State: (matched_count, total_abs_delta, is_tied, assignment_tuple)
    # Higher matched_count wins; ties break on lower total_abs_delta.
    empty = (0, 0.0, False, ())
    dp = [[empty] * (m_len + 1) for _ in range(k_len + 1)]

    def combine(best, option):
        if best is None:
            return option
        if option[0] > best[0] or (option[0] == best[0] and option[1] < best[1]):
            return option
        if option[0] == best[0] and option[1] == best[1]:
            if option[3] == best[3]:
                return (best[0], best[1], best[2] and option[2], best[3])
            return (best[0], best[1], True, best[3])
        return best

    for i in range(1, k_len + 1):
        event_key, row_ts = timed_events[i - 1]
        for j in range(1, m_len + 1):
            message_id, message_ts = timed_candidates[j - 1]
            best = combine(dp[i - 1][j], dp[i][j - 1])
            if _in_delivery_window(row_ts, message_ts):
                prev = dp[i - 1][j - 1]
                matched = (
                    prev[0] + 1,
                    prev[1] + abs(row_ts - message_ts),
                    prev[2],
                    prev[3] + ((event_key, message_id),),
                )
                best = combine(best, matched)
            dp[i][j] = best

    _, _, is_tied, pairs = dp[k_len][m_len]
    if is_tied:
        return {}
    return dict(pairs)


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

    def resolve_batch(self, pending_rows):
        """Resolve a batch of (path, text, created_at, step_index, occurrence_index) tuples."""
        groups = {}
        row_lookup = []
        for path, text, created_at, step_index, occurrence_index in pending_rows:
            conv_id = antigravity_conversation_id(path)
            if not conv_id or conv_id not in self._conv_to_threads:
                row_lookup.append(None)
                continue
            target = _normalize_text(text)
            row_ts = _parse_iso_timestamp(created_at)
            if isinstance(step_index, int) and not isinstance(step_index, bool):
                event_key = ("step", step_index)
            else:
                event_key = ("ts", row_ts, occurrence_index)
            group_key = (conv_id, target)
            events_map = groups.setdefault(group_key, {})
            if event_key not in events_map or (events_map[event_key] is None and row_ts is not None):
                events_map[event_key] = row_ts
            row_lookup.append((group_key, event_key))

        resolved_groups = {}
        for group_key, events_map in groups.items():
            conv_id, target = group_key
            candidates_by_id = {}
            for thread_id in self._conv_to_threads[conv_id]:
                for message_id, message_text, message_ts in self._messages_for_thread(thread_id):
                    if message_text == target and message_id not in candidates_by_id:
                        candidates_by_id[message_id] = message_ts
            resolved_groups[group_key] = _match_events_to_candidates(
                list(events_map.items()),
                list(candidates_by_id.items()),
            )

        return [
            resolved_groups[lookup[0]].get(lookup[1]) if lookup is not None else None
            for lookup in row_lookup
        ]


def count_messages(paths, phrases, t3_db=None, *, lazy_t3_db=False):
    terms = [phrase.casefold() for phrase in phrases]
    seen = set()
    duplicates = missing_id = malformed = 0
    pending_antigravity = []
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
        get_resolver()

    try:
        for path in dict.fromkeys(paths):
            per_file_occurrences = {}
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
                        occ = per_file_occurrences.get(text, 0)
                        per_file_occurrences[text] = occ + 1
                        pending_antigravity.append(
                            (path, text, row.get("created_at"), row.get("step_index"), occ)
                        )
                        continue
                    if not isinstance(key, str) or not key.strip():
                        missing_id += 1
                    elif (provider, key) in seen:
                        duplicates += 1
                    else:
                        seen.add((provider, key))

        if pending_antigravity:
            active_resolver = get_resolver()
            resolved_ids = (
                active_resolver.resolve_batch(pending_antigravity)
                if active_resolver is not None
                else [None] * len(pending_antigravity)
            )
            for key in resolved_ids:
                if not isinstance(key, str) or not key.strip():
                    missing_id += 1
                elif ("antigravity", key) in seen:
                    duplicates += 1
                else:
                    seen.add(("antigravity", key))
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
