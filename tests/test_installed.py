import tempfile
import unittest
from pathlib import Path

from depkiller.installed import inspect_record


class InstalledCoverageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.site = Path(work.name)
        self.metadata = self.site / "demo-1.dist-info"
        self.metadata.mkdir()

    def inspect(self, files):
        for name, source in files.items():
            (self.site / name).write_text(source, encoding="utf-8")
        (self.metadata / "RECORD").write_text(
            "".join(f"{name},,\n" for name in files), encoding="utf-8"
        )
        return inspect_record(self.site, self.metadata)

    def test_invalid_code_is_unknown_even_without_network_keywords(self):
        result = self.inspect({"ok.py": "pass", "broken.py": "if True"})
        self.assertEqual(result.source, "?")

    def test_invalid_source_does_not_hide_a_later_match(self):
        result = self.inspect({"broken.py": "if True", "ok.py": "import requests\nrequests.get(u)"})
        self.assertEqual(result.api, "requests.get")

    def test_skip_single_file_test_suites(self):
        source = "import requests\nrequests.get(url)"
        result = self.inspect({"test.py": source, "tests.py": source, "main.py": "pass"})
        self.assertEqual(result.source, "no match")
