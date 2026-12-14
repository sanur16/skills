import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from count_messages import count_messages


def codex(key, text="Check wording"):
    return {"type": "response_item", "payload": {
        "type": "message", "id": key, "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }}


class CountMessagesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, *rows):
        path = self.root / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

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
            {"type": "response_item", "payload": {"role": "assistant", "content": "wording"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "wording"}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "text": "wording"}]}},
            {"type": "user", "isMeta": True, "message": {"content": "wording"}},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT",
             "content": "<USER_REQUEST><t3_code_instructions>wording<user_request>OK</user_request>"},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT",
             "content": "<USER_REQUEST>\n<t3_code_instructions>wording<truncated 25 bytes>"},
        )
        self.assertEqual(sum(count_messages([path], ["wording"]).values()), 0)

    def test_cli_reports_only_counts_for_partial_file(self):
        path = self.write("sample", codex("private-id", "wording private-text"), None, {})
        with path.open("ab") as stream:
            stream.write(b'\n{"partial":')
        result = subprocess.run([sys.executable, str(Path(__file__).with_name("count_messages.py")),
                                 "--contains", "wording", str(path)],
                                check=True, text=True, capture_output=True)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "unique_ids": 1, "duplicate_rows": 0, "rows_without_id": 0, "malformed_rows": 2,
        })


if __name__ == "__main__":
    unittest.main()
