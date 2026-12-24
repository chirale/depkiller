import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from depkiller.cli import main


class MonorepoTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(self.root / ".cache")))

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(main([str(self.root), *args]), 0)
        return out.getvalue()

    def test_inference_points_to_nested_projects_without_changing_modes(self):
        self.write("apps/garden/requirements.txt", "demo-soil\n")
        self.write("main.py", "import demo_soil\n")
        out = self.run_cli()
        self.assertIn("1 inferred", out)
        self.assertIn("--monorepo", out)
        self.assertIn("apps/garden", out)
        self.assertNotIn(str(self.root), out)

    def test_separate_project_roots_and_repository_relative_exclusions(self):
        self.write("requirements.txt", "demo-seeds\n")
        self.write("tools/pyproject.toml", "[tool.linter]\n")
        self.write("tools/plant.py", "import demo_seeds\n")
        self.write("apps/garden/requirements.txt", "demo-seeds\n")
        self.write("apps/garden/main.py", "import demo_seeds\ndemo_seeds.grow()\n")
        self.write("apps/garden/generated.py", "import demo_seeds\ndemo_seeds.dry()\n")
        out = self.run_cli("--monorepo", "--json", "--exclude", "apps/garden/generated.py")
        projects = json.loads(out)["projects"]
        self.assertCountEqual([p["path"] for p in projects], [".", "apps/garden"])
        for project in projects:
            with self.subTest(path=project["path"]):
                self.assertEqual(project["files"], 1)
                (candidate,) = project["candidates"]
                self.assertEqual(candidate["name"], "demo-seeds")
                self.assertEqual(candidate["underuse"], 80 if project["path"] == "." else 63)

    def test_monorepo_without_declarations_does_not_infer_projects(self):
        self.write("pyproject.toml", "[tool.linter]\n")
        self.write("main.py", "import demo_soil\n")
        self.assertEqual(json.loads(self.run_cli("--monorepo", "--json"))["projects"], [])
        self.assertIn("No projects with dependency declarations", self.run_cli("--monorepo"))

    def test_markdown_keeps_shared_guidance_once_and_project_evidence_separate(self):
        for name in ("garden", "farm"):
            self.write(f"{name}/requirements.txt", "demo-seeds\n")
            self.write(f"{name}/main.py", "import demo_seeds\ndemo_seeds.grow(depth=3)\n")
        out = self.run_cli("--monorepo", "--plan", "--replacement-candidates")
        self.assertEqual(out.count("Removal risk"), 1)
        self.assertEqual(out.count("Keep the library"), 1)
        self.assertEqual(out.count("### Usage footprint"), 2)
        self.assertEqual(out.count("keywords `depth`"), 2)
        self.assertLess(out.index("## Project `farm`"), out.index("## Project `garden`"))

    def test_top_applies_per_project_and_requests_are_deduplicated(self):
        for name in ("garden", "farm"):
            self.write(f"{name}/requirements.txt", "demo-seeds\ndemo-soil\n")
            self.write(f"{name}/main.py", "import demo_soil\n")
        with (
            # A cache hit would hide a duplicate lookup.
            patch("depkiller.popularity.cached", return_value=None),
            patch("depkiller.popularity.request", return_value={"data": {"last_month": 3}}) as get,
        ):
            out = self.run_cli("--monorepo", "--top", "1", "--popularity", "--json")
        projects = json.loads(out)["projects"]
        self.assertEqual(
            [[c["name"] for c in p["candidates"]] for p in projects],
            [["demo-seeds"], ["demo-seeds"]],
        )
        self.assertCountEqual(
            get.call_args_list,
            [call("pypi.org", "demo-seeds"), call("pypistats.org", "demo-seeds")],
        )

    def test_invalid_later_manifest_stops_all_lookups(self):
        self.write("a/requirements.txt", "demo-soil\n")
        self.write("a/main.py", "import demo_soil\n")
        self.write("z/pyproject.toml", "[invalid")
        with (
            patch("depkiller.popularity.request", return_value={}) as get,
            self.assertRaises(SystemExit) as exc,
        ):
            self.run_cli("--monorepo", "--popularity")
        self.assertEqual(exc.exception.code, 2)
        get.assert_not_called()
