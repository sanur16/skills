"""Count distinct user message IDs in selected JSONL transcripts without printing text."""

import argparse
import json
from pathlib import Path


# Provider wrappers, imported history and automated follow-ups are not new requests.
EXCLUDED = (
    "# AGENTS.md", "<environment_context>", "<turn_aborted", "<system-reminder",
    "<local-command", "<subagent", "<t3_code_instructions>", "<truncated ",
    "[T3 Code:", "[Historical ", "Context handoff", "Delegated task ",
    "Update on pull request ", "This session is being continued",
)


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


def count_messages(paths, phrases):
    terms = [phrase.casefold() for phrase in phrases]
    seen = set()
    duplicates = missing_id = malformed = 0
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
                if not isinstance(key, str) or not key.strip():
                    missing_id += 1
                elif (provider, key) in seen:
                    duplicates += 1
                else:
                    seen.add((provider, key))
    return dict(unique_ids=len(seen), duplicate_rows=duplicates,
                rows_without_id=missing_id, malformed_rows=malformed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contains", action="append", required=True,
                        help="Case-insensitive literal phrase. Repeat for alternatives.")
    parser.add_argument("files", type=Path, nargs="+", help="Sampled JSONL files")
    args = parser.parse_args()
    if any(not phrase.strip() for phrase in args.contains):
        parser.error("Give a non-empty search phrase.")
    try:
        print(json.dumps(count_messages(args.files, args.contains)))
    except OSError as error:
        parser.error(f"Cannot read a transcript ({error.strerror}).")


if __name__ == "__main__":
    main()
