import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from depkiller.project import MetadataError, declarations, find_sources, safe_file


class ProjectFilesTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_requirements_skip_links_in_intermediate_directories(self):
        self.write("requirements.txt", "-r vendor/link/private.in\n-r local/base.in\n")
        self.write("vendor/link/private.in", "private\n")
        self.write("local/base.in", "--requirement=base.in\nvisible\n")

        def linked(path):
            self.assertNotEqual(path.name, "private.in")
            return path.name == "link"

        with patch("depkiller.project.linked", side_effect=linked):
            self.assertEqual(set(declarations(self.root)), {"visible"})

    def test_invalid_paths_are_rejected_before_any_file_probe(self):
        paths = ["../pkg.py", "https://example.invalid/pkg.py", "pkg.py:stream", "a\0b.py"]
        if os.name == "nt":
            paths.extend(["NUL.py", ".. /pkg.py", "C:pkg.py", r"\\server\share\pkg.py"])
        with patch("depkiller.project.linked") as probe:
            for path in paths:
                with self.subTest(path=path):
                    self.assertIsNone(safe_file(self.root, Path(path)))
            probe.assert_not_called()

    def test_requirement_continuations_archives_and_named_urls(self):
        self.write(
            "requirements.txt",
            "# Comment ending in a slash \\\n"
            "demo==\\\n"
            "1.2.3 \\\n"
            "  --hash=sha256:abc\n"
            "private-1.0-py3-none-any.whl\n"
            "local-1.0.tar.gz\n"
            "remote @ https://example.invalid/remote.zip\n",
        )
        deps = declarations(self.root)
        self.assertEqual(set(deps), {"demo", "remote"})
        self.assertEqual(deps["demo"].origins, ["requirements.txt:2"])
        self.assertEqual(deps["remote"].origins, ["requirements.txt:7"])

    def test_setup_cfg_inline_lists_markers_and_self_extras(self):
        self.write(
            "setup.cfg",
            "[metadata]\nname = my_project\n"
            "[options]\ninstall_requires = first; second>=3\n"
            "[options.extras_require]\n"
            "dev = my-project[web]; lint; test\n"
            "web =\n    conditional; python_version < '3.12'\n",
        )
        deps = declarations(self.root)
        self.assertEqual(set(deps), {"first", "second", "lint", "test", "conditional"})
        self.assertEqual(deps["test"].origins, ["extra:dev"])

    def test_invalid_toml_entry_does_not_silently_enable_inference(self):
        self.write("pyproject.toml", "[project]\ndependencies = [123]\n")
        with self.assertRaises(MetadataError):
            declarations(self.root)

    def test_setup_cfg_local_dependency_files(self):
        self.write("setup.cfg", "[options]\ninstall_requires = file: deps/web.in, deps/test.in\n")
        self.write("deps/web.in", "web>=2\n")
        self.write("deps/test.in", "test\n")
        self.assertEqual(set(declarations(self.root)), {"web", "test"})

    def test_poetry_extras_preserve_explicit_scope(self):
        self.write(
            "pyproject.toml",
            '[tool.poetry.dependencies]\nbase = "*"\n'
            'some_lib = { version = "*", optional = true }\n'
            'other = { version = "*", optional = true }\n'
            '[tool.poetry.extras]\nnotebook = ["some-lib"]\nui = ["some_lib"]',
        )
        deps = declarations(self.root)
        self.assertEqual(deps["base"].origins, ["pyproject.toml"])
        self.assertEqual(deps["some-lib"].origins, ["extra:notebook", "extra:ui"])
        self.assertEqual(deps["other"].origins, ["pyproject.toml (optional)"])

    def test_skip_special_files_in_source_tree(self):
        self.write("pipe.py", "")
        self.write("app.py", "")
        with patch.object(
            Path, "is_file", autospec=True, side_effect=lambda p, **kwargs: p.name != "pipe.py"
        ):
            self.assertEqual(find_sources(self.root, []), ([self.root / "app.py"], {"app"}))
