import io
import json
import runpy
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from check_length import lengths


class LengthTests(unittest.TestCase):
    def test_character_limits(self):
        self.assertEqual(lengths(["😀", "1/2 " + "a" * 275]), [1, 279])
        for posts in ("string", [], [None], ["valid", " "], ["1/2 " + "a" * 276]):
            with self.subTest(posts=posts), self.assertRaises(ValueError):
                lengths(posts)

    def test_command(self):
        path = str(Path(__file__).with_name("check_length.py"))
        with patch.object(sys, "stdin", io.StringIO('["post"]')), redirect_stdout(io.StringIO()) as out:
            runpy.run_path(path, run_name="__main__")
            self.assertEqual(json.loads(out.getvalue()), [4])
        with patch.object(sys, "stdin", io.StringIO('[""]')), self.assertRaisesRegex(SystemExit, "Post 1"):
            runpy.run_path(path, run_name="__main__")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(["a" * 280]))), self.assertRaisesRegex(
            SystemExit, "1 to 279 characters"
        ):
            runpy.run_path(path, run_name="__main__")
