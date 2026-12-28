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
        self.assertEqual(lengths(["😀"]), [1])
        self.assertEqual(lengths(["1/2 first", "2/2 " + "a" * 275]), [9, 279])
        for posts in ("string", [], [None], ["1/ valid", " "], ["1/2 " + "a" * 276]):
            with self.subTest(posts=posts), self.assertRaises(ValueError):
                lengths(posts)

    def test_rejects_semicolons_outside_urls(self):
        with self.assertRaisesRegex(ValueError, "semicolon"):
            lengths(["Short sentences win; long ones stall."])
        # Semicolons inside URLs are allowed.
        self.assertEqual(lengths(["Read https://example.com/a;b=1 today"]), [36])

    def test_rejects_more_than_two_hashtags(self):
        self.assertEqual(lengths(["Shipped v2 #buildinpublic #saas"]), [31])
        # Numeric references (#1, #4) and URL anchors are not hashtags.
        self.assertEqual(lengths(["See #1 and #4 at https://example.com#top #ai #x"]), [47])
        with self.assertRaisesRegex(ValueError, "hashtag"):
            lengths(["Shipped v2 #ai #saas #growth"])

    def test_rejects_weak_openers(self):
        for bad in (
            "I want to share my thoughts on pricing today.",
            "i want to share my thoughts on pricing",
            "Thread about growth loops:",
            "Some thoughts on hiring engineers",
            "1/ Thread about building in public",
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "weak opener"):
                lengths([bad])

    def test_rejects_structural_bullet_emojis(self):
        # Single emoji or non-bullet tone emoji stays valid.
        self.assertEqual(lengths(["Shipped v2 today 🚀"]), [18])
        self.assertEqual(lengths(["🔥 Hot take: most roadmaps are wishlists."]), [40])
        for bad in (
            "🔥 Tip 1: write clearly\n🔥 Tip 2: cut filler",
            "👉 First point\n✅ Second point",
            "1️⃣ Start small\n2️⃣ Ship daily",
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "bullet"):
                lengths([bad])

    def test_requires_thread_numbering_for_multi_post(self):
        self.assertEqual(lengths(["1/ Hook tweet", "2/ Payoff tweet"]), [13, 15])
        self.assertEqual(lengths(["1/2 Hook tweet", "2/2 Payoff tweet"]), [14, 16])
        for bad in (
            ["Hook tweet", "Payoff tweet"],
            ["1/ Hook tweet", "Payoff tweet"],
            ["2/ Hook tweet", "1/ Payoff tweet"],
            ["1/3 Hook tweet", "2/3 Payoff tweet"],
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "thread numbering"):
                lengths(bad)

    def test_extended_mode_supports_long_single_post(self):
        long_post = "a" * 500
        with self.assertRaisesRegex(ValueError, "1 to 279 characters"):
            lengths([long_post])
        self.assertEqual(lengths([long_post], extended=True), [500])
        with self.assertRaisesRegex(ValueError, "25000"):
            lengths(["a" * 25001], extended=True)
        with self.assertRaisesRegex(ValueError, "semicolon"):
            lengths(["a" * 300 + "; bad"], extended=True)
        with self.assertRaisesRegex(ValueError, "single post"):
            lengths(["1/ first", "2/ second"], extended=True)

    def test_command(self):
        path = str(Path(__file__).with_name("check_length.py"))
        with (
            patch.object(sys, "argv", [path]),
            patch.object(sys, "stdin", io.StringIO('["post"]')),
            redirect_stdout(io.StringIO()) as out,
        ):
            runpy.run_path(path, run_name="__main__")
            self.assertEqual(json.loads(out.getvalue()), [4])
        with (
            patch.object(sys, "argv", [path]),
            patch.object(sys, "stdin", io.StringIO('[""]')),
            self.assertRaisesRegex(SystemExit, "Post 1"),
        ):
            runpy.run_path(path, run_name="__main__")
        with (
            patch.object(sys, "argv", [path]),
            patch.object(sys, "stdin", io.StringIO(json.dumps(["a" * 280]))),
            self.assertRaisesRegex(SystemExit, "1 to 279 characters"),
        ):
            runpy.run_path(path, run_name="__main__")
        with (
            patch.object(sys, "argv", [path, "--extended"]),
            patch.object(sys, "stdin", io.StringIO(json.dumps(["a" * 500]))),
            redirect_stdout(io.StringIO()) as out,
        ):
            runpy.run_path(path, run_name="__main__")
            self.assertEqual(json.loads(out.getvalue()), [500])
        with (
            patch.object(sys, "argv", [path]),
            patch.object(sys, "stdin", io.StringIO('["first", "second"]')),
            self.assertRaisesRegex(SystemExit, "thread numbering"),
        ):
            runpy.run_path(path, run_name="__main__")
