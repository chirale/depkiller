import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depkiller.cli import main


class CompactTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        base = Path(work.name).resolve()
        self.saved = base / "review.json"
        self.root = base / "repo"
        self.root.mkdir()
        self.site = base / "empty"
        self.site.mkdir()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(main(list(map(str, args))), 0)
        return out.getvalue()

    def scan(self, *args):
        return self.cli(self.root, "--site-packages", self.site, "--monorepo", *args)

    def rejected(self, *args):
        with self.assertRaises(SystemExit) as exc:
            self.cli(*args)
        self.assertEqual(exc.exception.code, 2)

    def fixture(self):
        self.write("a/requirements.txt", "demo-pack\nnarrow\nunused\n")
        self.write("a/test_main.py", "import demo_pack, narrow\ndemo_pack.one()\nnarrow.use()\n")
        self.write("b/requirements.txt", "Demo_Pack\nnarrow\n")
        self.write(
            "b/run.py",
            "import demo_pack, narrow\ndemo_pack.two(demo_pack.three())\n"
            "narrow.use(target='private')\n" + "demo_pack.two()\n" * 20,
        )
        self.write("c/requirements.txt", "demo-pack\n")
        self.write("c/app.py", "pass\n")

    def test_limit_is_global_and_uses_below_threshold_are_preserved(self):
        self.fixture()
        opts = ["--json", "--replacement-candidates", "--top-global"]
        data = json.loads(self.scan(*opts, "1"))
        self.assertEqual((data["projects"], data["eligible"], data["shown"]), (3, 2, 1))
        (row,) = data["candidates"]
        self.assertEqual(row["name"], "narrow")
        self.assertEqual(row["project"], "b")
        self.assertEqual((row["test_calls"], row["non_test_calls"]), (1, 1))
        other = json.loads(self.scan(*opts, "2"))["candidates"][1]
        self.assertEqual(other["name"], "demo-pack")
        self.assertEqual((other["projects"], other["with_refs"], other["apis"]), (3, 2, 3))
        self.assertEqual((other["test_calls"], other["non_test_calls"]), (1, 22))
        self.assertIn("no import", other["flags"])
        self.assertNotIn("private", self.scan(*opts, "2"))
        # Both tie at 100 in one project. Default mode breaks the tie by name.
        default = json.loads(self.scan("--top-global", "2", "--json"))
        self.assertEqual([c["name"] for c in default["candidates"]], ["demo-pack", "unused"])
        self.assertEqual(self.scan("--top", "1").count("\n|1|"), 3)

    def test_detail_and_filtering_without_a_second_scan(self):
        self.fixture()
        self.saved.write_text(self.scan("--json", "--threshold", "0", "--plan"), encoding="utf-8")
        saved = ["--from-json", self.saved, "--threshold", "0"]
        params = ["--replacement-candidates", "--top-global", "2", "--max-bytes", "2048"]
        expected = self.scan("--threshold", "0", *params)
        self.write("a/pyproject.toml", "[invalid")
        with (
            patch("depkiller.cli.read_projects", side_effect=AssertionError),
            patch("depkiller.cli.inspect_installed", side_effect=AssertionError),
            patch("depkiller.popularity.enrich", side_effect=AssertionError),
        ):
            self.assertEqual(self.cli(*saved, *params), expected)
            args = [*saved, "--only", "NARROW", "--plan"]
            text = self.cli(*args)
            self.assertIn("b/run.py:3", text)
            self.assertIn("a/test_main.py:3", text)
            self.assertIn("target", text)
            self.assertNotIn("private", text)
            self.assertNotIn("demo-pack", text)
            data = json.loads(self.cli(*args, "--project", "b", "--json"))
            self.assertEqual((data["view"], data["rows"]), ("details", 1))
            self.assertEqual(data["candidates"][0]["keywords"], ["target"])
            self.assertNotIn("narrow", self.cli(*args, "--ignore", "narrow"))
            self.rejected(*args, "--project", "../elsewhere")

    def test_limit_accounts_for_unicode_final_newline_and_count_digits(self):
        self.write("città/requirements.txt", "".join(f"demo-{n}\n" for n in range(10)))
        self.write("città/é.py", "".join(f"import demo_{n}\ndemo_{n}.use()\n" for n in range(10)))
        for fmt in ([], ["--json"]):
            with self.subTest(fmt=fmt):
                opts = [*fmt, "--top-global", "10"]
                expected = self.scan(*opts)
                size = len(expected.encode("utf-8"))
                self.assertEqual(expected, self.scan(*opts, "--max-bytes", size))
                smaller = self.scan(*opts, "--max-bytes", size - 1)
                self.assertLess(len(smaller.encode("utf-8")), size)
                if fmt:
                    parsed = json.loads(smaller)
                    self.assertEqual((parsed["shown"], parsed["rows"]), (9, 10))
                    self.assertEqual(len(parsed["candidates"]), 9)
                else:
                    self.assertIn("9/10 rows", smaller)
                    self.assertEqual(smaller.count("città/é.py:"), 9)
                    run = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "depkiller",
                            str(self.root),
                            "--monorepo",
                            *opts,
                            "--max-bytes",
                            str(size),
                        ],
                        capture_output=True,
                        check=True,
                    )
                    self.assertEqual(run.stdout, expected.encode("utf-8"))

    def test_warnings_survive_limits_and_partial_scans(self):
        self.write("requirements.txt", "demo\n")
        self.write("broken.py", "if")
        self.write("main.py", "import demo\ndemo.run()\n")
        data = json.loads(self.scan("--max-bytes", "320", "--json"))
        self.assertEqual((data["shown"], data["rows"]), (0, 1))
        self.assertIn("Incomplete", data["warnings"][0])
        (row,) = json.loads(self.scan("--top-global", "1", "--plan", "--json"))["candidates"]
        self.assertIn("coverage gaps", row["check"])
        self.assertNotIn("compare", row)
        self.rejected(self.root, "--max-bytes", "10")

    def test_details_trace_non_test_imports_and_only_show_keyword_names(self):
        self.write("lib/requirements.txt", "demo\n")
        self.write("lib/main.py", "import demo\nexport = demo.run\n")
        self.write("lib/tests/use.py", "import demo\ndemo.run(mode='secret', **options)\n")
        opts = ["--threshold", "0", "--top-global", "1", "--plan"]
        (row,) = json.loads(self.scan(*opts, "--json"))["candidates"]
        self.assertEqual(row["non_test_import"], "main.py:1")
        self.assertEqual(row["site"], "tests/use.py:2")
        self.assertEqual((row["test_calls"], row["non_test_calls"]), (1, 0))
        self.assertIn("non-call", row["flags"])
        self.assertIn("**", row["flags"])
        text = self.scan(*opts)
        self.assertIn("import outside tests `main.py:1`", text)
        self.assertIn("lib/tests/use.py:2", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("options", text)

    def test_saved_data_is_never_followed_or_interpreted_as_markdown(self):
        self.fixture()
        data = json.loads(self.scan("--json", "--threshold", "0", "--plan", "--exclude", "tmp"))
        data["projects"][0]["path"] = "../elsewhere|`\n# heading"
        self.saved.write_text(json.dumps(data), encoding="utf-8")
        opts = ["--from-json", self.saved, "--only", "narrow", "--plan"]
        text = self.cli(*opts)
        self.assertIn("Exclusions applied", text)
        self.assertNotIn("\n# heading", text)
        self.assertNotIn("elsewhere|", text)
        data["projects"][0]["candidates"][0]["name"] = "invalid|name"
        self.saved.write_text(json.dumps(data), encoding="utf-8")
        self.rejected(*opts)

    def test_name_limit_precedes_expansion_and_byte_limit_applies_to_details(self):
        self.fixture()
        opts = ["--top-global", "1", "--replacement-candidates", "--plan", "--json"]
        text = self.scan(*opts)
        detail = json.loads(self.scan(*opts, "--max-bytes", len(text.encode()) - 1))
        self.assertEqual((detail["selected"], detail["rows"], detail["shown"]), (1, 2, 1))
        self.assertEqual(detail["candidates"][0]["name"], "narrow")

    def test_coverage_and_no_projects(self):
        self.write("main.py", "import demo\ndemo.use()\n")
        self.write("sub/requirements.txt", "extra\n")
        text = self.cli(self.root, "--top-global", "5")
        self.assertIn("Inferred names", text)
        self.assertIn("--monorepo", text)
        text = self.scan("--exclude", "sub", "--top-global", "5")
        self.assertIn("No projects", text)
        self.assertIn("Exclusions applied", text)

    def test_saved_reports_reject_partial_inputs_and_incompatible_options(self):
        self.fixture()
        saved = ["--from-json", self.saved]
        for data in (
            "not json",
            "[]",
            "{}",
            '{"schema_version":2}',
            self.scan("--json"),
            self.scan("--json", "--threshold", "0", "--top", "1"),
            self.scan("--json", "--threshold", "0", "--replacement-candidates"),
            self.scan("--json", "--threshold", "0", "--only", "narrow"),
            self.scan("--json", "--top-global", "1"),
        ):
            self.saved.write_text(data, encoding="utf-8")
            self.rejected(*saved)
        self.saved.write_text(self.scan("--json", "--threshold", "0"), encoding="utf-8")
        self.assertIn("narrow", self.cli(*saved))
        self.rejected(*saved, "--plan")
        self.rejected(*saved, self.root)
        self.rejected(*saved, "--monorepo")
        self.rejected(*saved, "--exclude", "generated")
        self.rejected(*saved, "--map", "demo=other")

    @patch("depkiller.popularity.enrich")
    @patch("depkiller.cli.inspect_installed")
    def test_no_enrichment_or_ambiguous_limits(self, installed, online):
        self.fixture()
        for opts in (
            ["--top-global", "0"],
            ["--max-bytes", "-5"],
            ["--project", "a"],
            ["--top", "1", "--top-global", "1"],
            ["--top", "1", "--max-bytes", "800"],
            ["--popularity", "--top-global", "1"],
            ["--from-json", self.saved, "--popularity"],
        ):
            self.rejected(*opts)
        self.scan("--max-bytes", "1024")
        installed.assert_not_called()
        online.assert_not_called()
