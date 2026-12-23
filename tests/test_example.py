import io
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from depkiller.cli import main


class ExampleTests(unittest.TestCase):
    def test_documented_offline_ranking(self):
        example = Path(__file__).resolve().parents[1] / "docs" / "example.md"
        blocks = dict(
            re.findall(
                r"^```(toml|python|md)\n(.*?)^```$",
                example.read_text(encoding="utf-8"),
                re.MULTILINE | re.DOTALL,
            )
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "pyproject.toml").write_text(blocks["toml"], encoding="utf-8")
            (root / "app.py").write_text(blocks["python"], encoding="utf-8")
            site = root / "empty"
            site.mkdir()
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([str(root), "--site-packages", str(site)]), 0)
        self.assertEqual(output.getvalue(), blocks["md"])
