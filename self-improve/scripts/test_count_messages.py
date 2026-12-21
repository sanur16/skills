from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from count_messages import antigravity_conversation_id, count_messages


def codex(key, text="Check wording"):
    return {"type": "response_item", "payload": {
        "type": "message", "id": key, "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }}


def antigravity(text="Check wording", created_at="2026-12-17T10:12:03Z", row_id=None, step_index=None):
    row = {
        "type": "USER_INPUT",
        "source": "USER_EXPLICIT",
        "created_at": created_at,
        "content": f"<USER_REQUEST><user_request>{text}</user_request></USER_REQUEST>",
    }
    if row_id is not None:
        row["id"] = row_id
    if step_index is not None:
        row["step_index"] = step_index
    return row


def create_t3_db(path, provider_threads=(), messages=()):
    con = sqlite3.connect(path)
    try:
        con.execute(
            "CREATE TABLE orchestration_v2_projection_provider_threads ("
            "provider_thread_id TEXT, thread_id TEXT, provider TEXT, payload_json TEXT)"
        )
        con.execute(
            "CREATE TABLE orchestration_v2_projection_messages ("
            "message_id TEXT, thread_id TEXT, role TEXT, created_at TEXT, payload_json TEXT)"
        )
        con.executemany(
            "INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?, ?, ?)",
            provider_threads,
        )
        con.executemany(
            "INSERT INTO orchestration_v2_projection_messages VALUES (?, ?, ?, ?, ?)",
            messages,
        )
        con.commit()
    finally:
        con.close()
    return path


class CountMessagesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, *rows):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def write_agy_logs(self, conv_id, *rows):
        base = self.root / "brain" / conv_id / ".system_generated" / "logs"
        compact = self.write(base / "transcript.jsonl", *rows)
        full = self.write(base / "transcript_full.jsonl", *rows)
        return compact, full

    def test_replays_across_files_keep_distinct_requests_with_identical_text(self):
        paths = []
        for i, keys in enumerate(["abc", "abc", "abc", "a"]):
            rows = [dict(codex(key), timestamp=str(i)) for key in keys]
            paths.append(self.write(str(i), *rows))
        self.assertEqual(count_messages(paths + paths, ["CHECK", "wording"]), {
            "unique_ids": 3, "duplicate_rows": 7, "rows_without_id": 0, "malformed_rows": 0,
        })

    def test_provider_ids_are_separate_and_missing_ids_require_review(self):
        claude = {"type": "user", "uuid": "a", "message": {
            "content": [{"type": "text", "text": "Check wording"}]}}
        agy = {"type": "USER_INPUT", "source": "USER_EXPLICIT",
               "content": "<USER_REQUEST><user_request>Check wording</user_request></USER_REQUEST>"}
        path = self.write("sample", codex("a"), claude, claude, agy, dict(agy, id="a"),
                          codex(None), codex("  "), codex(["bad"]), codex("b", "unrelated"))
        self.assertEqual(count_messages([path], ["wording"]), {
            "unique_ids": 3, "duplicate_rows": 1, "rows_without_id": 4, "malformed_rows": 0,
        })

    def test_imported_context_automations_and_tool_results_are_excluded(self):
        path = self.write("sample",
            *(codex(str(i), prefix + " wording") for i, prefix in enumerate((
                "[Historical user;", "Context handoff", " [T3 Code: scheduled task",
                "Delegated task ", "# AGENTS.md", "Thanks <assistant_citations>",
                "Thanks <t3_context", "Update on pull request "))),
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": "wording"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "wording"}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "text": "wording"}]}},
            {"type": "user", "message": {"content": None}},
            {"type": "user", "isMeta": True, "message": {"content": "wording"}},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT",
             "content": "<USER_REQUEST><t3_code_instructions>wording<user_request>OK</user_request>"},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT",
             "content": "<USER_REQUEST>\n<t3_code_instructions>wording<truncated 25 bytes>"},
        )
        self.assertEqual(sum(count_messages([path], ["wording"]).values()), 0)

    def test_antigravity_t3_db_resolves_native_thread_and_pending_handoff_ids(self):
        conv_direct = "c15b5bd0-6a15-4136-8dd4-600051be405d"
        conv_handoff = "fd1c6737-b69a-4ec1-a5b8-f52802f7b993"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[
                (
                    f"provider-thread:provider:antigravity:native-thread:{conv_direct}",
                    "thread-1",
                    "antigravity",
                    json.dumps({}),
                ),
                (
                    "provider-thread:provider:antigravity:native-thread:pending%3Arun%3A20",
                    "thread-2",
                    "antigravity",
                    json.dumps({"nativeThreadRef": {"driver": "antigravity", "nativeId": conv_handoff}}),
                ),
                # Agent/non-antigravity row and malformed JSON row should be ignored safely.
                ("provider-thread:provider:codex:native-thread:ignored", "thread-9", "codex", "{}"),
                ("provider-thread:provider:antigravity:native-thread:pending%3A9", "thread-9", "antigravity", "{bad"),
            ],
            messages=[
                (
                    "msg-1",
                    "thread-1",
                    "user",
                    "2026-12-17T10:12:03.698Z",
                    json.dumps({"createdBy": "user", "text": "fresh session automatically"}),
                ),
                (
                    "msg-2",
                    "thread-2",
                    "user",
                    "2026-12-17T10:10:08.626Z",
                    json.dumps({"createdBy": "user", "text": "new session each time"}),
                ),
                # Automated scheduled prompt with matching text must not resolve as a human message.
                (
                    "scheduled-task-message:1",
                    "thread-1",
                    "user",
                    "2026-12-18T00:00:00Z",
                    json.dumps({"createdBy": "agent", "text": "fresh session automatically (bot)"}),
                ),
            ],
        )
        p1, p2 = self.write_agy_logs(
            conv_direct,
            antigravity("fresh session automatically", "2026-12-17T10:12:03Z"),
            antigravity("fresh session automatically (bot)", "2026-12-18T00:00:01Z"),
        )
        p3, p4 = self.write_agy_logs(
            conv_handoff,
            antigravity("new session each time", "2026-12-17T10:10:12Z"),
        )
        # 4 human rows across compact+full collapse to 2 unique IDs + 2 duplicates; 2 bot rows stay unverified.
        self.assertEqual(
            count_messages([p1, p2, p3, p4], ["fresh session", "new session"], t3_db=db),
            {"unique_ids": 2, "duplicate_rows": 2, "rows_without_id": 2, "malformed_rows": 0},
        )

    def test_antigravity_t3_db_distinguishes_repeated_identical_text_by_timestamp(self):
        conv_id = "daf3d4e1-3c05-44b9-ab21-d8a22e342cd7"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-repeat",
                "antigravity",
                "{}",
            )],
            messages=[
                ("msg-first", "thread-repeat", "user", "2026-12-17T09:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session please"})),
                ("msg-second", "thread-repeat", "user", "2026-12-17T11:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session please"})),
            ],
        )
        compact, full = self.write_agy_logs(
            conv_id,
            antigravity("fresh session please", "2026-12-17T09:00:03Z"),
            antigravity("fresh session please", "2026-12-17T11:00:02Z"),
            # Missing timestamp on an ambiguous repeated message stays unverified.
            antigravity("fresh session please", None),
        )
        self.assertEqual(
            count_messages([compact, full], ["fresh session"], t3_db=db),
            {"unique_ids": 2, "duplicate_rows": 2, "rows_without_id": 2, "malformed_rows": 0},
        )

    def test_antigravity_t3_db_matches_queued_identical_requests_one_to_one(self):
        conv_id = "22222222-3333-4444-5555-666666666666"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-queued",
                "antigravity",
                "{}",
            )],
            messages=[
                ("msg-q1", "thread-queued", "user", "2026-12-17T10:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session please"})),
                ("msg-q2", "thread-queued", "user", "2026-12-17T10:01:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session please"})),
            ],
        )
        # Queued turns execute after both T3 messages were recorded; both must map 1-to-1
        # while compact + full copies of each step collapse as duplicates.
        compact, full = self.write_agy_logs(
            conv_id,
            antigravity("fresh session please", "2026-12-17T10:02:00Z", step_index=10),
            antigravity("fresh session please", "2026-12-17T10:03:00Z", step_index=20),
        )
        self.assertEqual(
            count_messages([compact, full], ["fresh session"], t3_db=db),
            {"unique_ids": 2, "duplicate_rows": 2, "rows_without_id": 0, "malformed_rows": 0},
        )

    def test_antigravity_t3_db_resolves_relative_paths_from_logs_directory(self):
        conv_id = "33333333-4444-5555-6666-777777777777"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-rel",
                "antigravity",
                "{}",
            )],
            messages=[(
                "msg-rel", "thread-rel", "user", "2026-12-17T10:00:00Z",
                json.dumps({"createdBy": "user", "text": "fresh session relative"}),
            )],
        )
        compact, full = self.write_agy_logs(
            conv_id,
            antigravity("fresh session relative", "2026-12-17T10:00:02Z", step_index=0),
        )
        previous_cwd = os.getcwd()
        os.chdir(compact.parent)
        self.addCleanup(os.chdir, previous_cwd)
        self.assertEqual(antigravity_conversation_id(Path(compact.name)), conv_id)
        self.assertEqual(
            count_messages([Path(compact.name), Path(full.name)], ["fresh session"], t3_db=db),
            {"unique_ids": 1, "duplicate_rows": 1, "rows_without_id": 0, "malformed_rows": 0},
        )

    def test_antigravity_t3_db_rejects_ambiguous_exact_timestamp_tie(self):
        conv_id = "44444444-5555-6666-7777-888888888888"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-tie",
                "antigravity",
                "{}",
            )],
            messages=[
                ("msg-clear", "thread-tie", "user", "2026-12-17T09:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session tie"})),
                ("msg-t1", "thread-tie", "user", "2026-12-17T10:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session tie"})),
                ("msg-t2", "thread-tie", "user", "2026-12-17T10:00:10Z",
                 json.dumps({"createdBy": "user", "text": "fresh session tie"})),
            ],
        )
        # The 09:00 request has an unambiguous match; only the 10:00:05 tie stays unverified.
        compact, _ = self.write_agy_logs(
            conv_id,
            antigravity("fresh session tie", "2026-12-17T09:00:01Z", step_index=0),
            antigravity("fresh session tie", "2026-12-17T10:00:05Z", step_index=10),
        )
        self.assertEqual(
            count_messages([compact], ["fresh session"], t3_db=db),
            {"unique_ids": 1, "duplicate_rows": 0, "rows_without_id": 1, "malformed_rows": 0},
        )

    def test_antigravity_t3_db_rejects_out_of_window_or_unmapped_paths(self):
        conv_id = "11111111-2222-3333-4444-555555555555"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-old",
                "antigravity",
                "{}",
            )],
            messages=[
                ("msg-old", "thread-old", "user", "2026-12-01T00:00:00Z",
                 json.dumps({"createdBy": "user", "text": "fresh session check"})),
            ],
        )
        # Timestamp 10 days after T3 message must not falsely match.
        compact, _ = self.write_agy_logs(
            conv_id,
            antigravity("fresh session check", "2026-12-11T00:00:00Z"),
        )
        # Standalone file without brain/<conv_id>/.system_generated/logs cannot map.
        loose = self.write("loose.jsonl", antigravity("fresh session check", "2026-12-01T00:00:02Z"))
        self.assertIsNone(antigravity_conversation_id(loose))
        self.assertEqual(
            count_messages([compact, loose], ["fresh session"], t3_db=db),
            {"unique_ids": 0, "duplicate_rows": 0, "rows_without_id": 2, "malformed_rows": 0},
        )

    def run_cli(self, *args):
        script = str(Path(__file__).with_name("count_messages.py"))
        self.stdout, self.stderr = StringIO(), StringIO()
        with patch.object(sys, "argv", [script, *args]):
            with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
                runpy.run_path(script, run_name="__main__")

    def test_cli_rejects_empty_terms_and_unreadable_files_without_printing_paths(self):
        missing = str(self.root / "private-filename")
        for term, reason in [(" ", "non-empty search phrase"), ("check", "Cannot read a transcript")]:
            with self.subTest(term=term), self.assertRaises(SystemExit) as error:
                self.run_cli("--no-t3-db", "--contains", term, missing)
            self.assertEqual(error.exception.code, 2)
            self.assertIn(reason, self.stderr.getvalue())
            self.assertNotIn("private-filename", self.stderr.getvalue())
            self.assertEqual(self.stdout.getvalue(), "")

    def test_cli_rejects_missing_or_invalid_explicit_t3_db_without_printing_paths(self):
        sample = self.write("sample.jsonl", codex("k1", "check wording"))
        missing_db = self.root / "secret-missing.sqlite"
        bad_db = self.root / "secret-corrupt.sqlite"
        bad_db.write_text("not a sqlite database")
        empty_db = self.root / "secret-empty.sqlite"
        sqlite3.connect(empty_db).close()

        for db_path in (missing_db, bad_db, empty_db):
            with self.subTest(db=db_path.name), self.assertRaises(SystemExit) as error:
                self.run_cli("--t3-db", str(db_path), "--contains", "wording", str(sample))
            self.assertEqual(error.exception.code, 2)
            self.assertIn("Cannot read the T3 database", self.stderr.getvalue())
            self.assertNotIn("secret-", self.stderr.getvalue())
            self.assertEqual(self.stdout.getvalue(), "")

    def test_cli_supports_explicit_t3_db_and_no_t3_db_flags(self):
        conv_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        db = create_t3_db(
            self.root / "statev2.sqlite",
            provider_threads=[(
                f"provider-thread:provider:antigravity:native-thread:{conv_id}",
                "thread-cli",
                "antigravity",
                "{}",
            )],
            messages=[(
                "msg-cli", "thread-cli", "user", "2026-12-17T10:00:00Z",
                json.dumps({"createdBy": "user", "text": "wording check"}),
            )],
        )
        compact, full = self.write_agy_logs(conv_id, antigravity("wording check", "2026-12-17T10:00:01Z"))
        self.run_cli("--t3-db", str(db), "--contains", "wording", str(compact), str(full))
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "unique_ids": 1, "duplicate_rows": 1, "rows_without_id": 0, "malformed_rows": 0,
        })

        self.run_cli("--no-t3-db", "--contains", "wording", str(compact), str(full))
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "unique_ids": 0, "duplicate_rows": 0, "rows_without_id": 2, "malformed_rows": 0,
        })

    def test_cli_reports_only_counts_for_partial_file(self):
        path = self.write("sample", codex("private-id", "wording private-text"), None, {})
        with path.open("ab") as stream:
            stream.write(b'\n{"partial":')
        self.run_cli("--no-t3-db", "--contains", "wording", str(path))
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(json.loads(self.stdout.getvalue()), {
            "unique_ids": 1, "duplicate_rows": 0, "rows_without_id": 0, "malformed_rows": 2,
        })


if __name__ == "__main__":
    unittest.main()
