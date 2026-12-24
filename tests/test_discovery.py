import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from depkiller.project import discover_projects, find_sources


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()

    def write(self, *names):
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("invalid metadata", encoding="utf-8")

    def test_discovers_manifest_owners_without_parsing_or_counting_twice(self):
        self.write(
            "pyproject.toml",
            "requirements.txt",
            "docs/setup.cfg",
            "apps/web/Pipfile",
            "apps/web/worker/requirements-dev.in",
            "utils/requirements/requirements.txt",
            "utils/requirements/lint.in",
            "extras/requirements/runtime.txt",
            "misc/requirements.yml",
            "misc/other.txt",
            "misc/setup.py",
            "misc/requirements/nested/base.in",
        )
        expected = [
            self.root / p for p in (".", "apps/web", "apps/web/worker", "docs", "extras", "utils")
        ]
        self.assertEqual(discover_projects(self.root, []), expected)
        projects = set()
        find_sources(self.root, [], projects=projects)
        self.assertEqual(projects, set(expected))

    def test_requirements_directory_selected_as_root_never_escapes(self):
        self.write("requirements/base.in")
        self.assertEqual(discover_projects(self.root / "requirements", []), [])

    def test_manifest_case_matches_platform_conventions(self):
        self.write("app/PyProject.toml", "cli/Requirements.TXT", "docs/pipfile")
        expected = [self.root / p for p in ("app", "cli", "docs")] if os.name == "nt" else []
        self.assertEqual(discover_projects(self.root, []), expected)

    def test_source_scan_and_discovery_share_traversal_boundaries(self):
        for name in (".cache", "vendor", "custom", "sandbox", "linked", "tmp/generated", "app"):
            self.write(f"{name}/pyproject.toml", f"{name}/main.py")
        self.write("sandbox/pyvenv.cfg")
        site = self.root / "custom"
        exclude = ["tmp/*", "app/pyproject.toml"]
        projects = set()
        with patch("depkiller.project.linked", side_effect=lambda p: p.name == "linked"):
            self.assertEqual(discover_projects(self.root, exclude, site), [self.root / "app"])
            files, _ = find_sources(self.root, exclude, site, projects=projects)
        self.assertEqual(files, [self.root / "app/main.py"])
        self.assertEqual(projects, {self.root / "app"})

    def test_manifest_must_be_a_regular_file_without_following_symlinks(self):
        self.write("requirements.in", "nested/Pipfile")
        with patch.object(Path, "is_file", autospec=True, return_value=False) as probe:
            self.assertEqual(discover_projects(self.root, []), [])
            self.assertEqual(probe.call_count, 2)
            for call in probe.call_args_list:
                self.assertEqual(call.kwargs, {"follow_symlinks": False})

    def test_pruned_project_is_neither_a_source_nor_a_local_package(self):
        self.write("api/main.py", "api/worker/task.py", "api/tests/test_main.py", "api/cache.py")
        child = self.root / "api/worker"
        files, local = find_sources(
            self.root / "api",
            ["api/tests", "api/cache.py"],
            prune={child},
            exclude_root=self.root,
        )
        self.assertEqual(files, [self.root / "api/main.py"])
        self.assertEqual(local, {"main", "tests", "cache"})
