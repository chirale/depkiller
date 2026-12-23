import ast
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depkiller.cli import main
from depkiller.installed import inspect_installed, package_directory, safe_file
from depkiller.network import Network
from depkiller.ranking import Candidate, rank
from depkiller.scan import References, Usage


def detect(source):
    visitor = References(None, Path("client.py"))
    visitor.visit(ast.parse(source))
    return visitor.network


class NetworkTests(unittest.TestCase):
    def test_import_aliases_and_client_calls(self):
        examples = {
            "from urllib.request import urlopen as read\nread(url)": "urllib.request.urlopen",
            "import requests as r\nr.get(url)": "requests.get",
            "from requests import Session\nSession().post(url)": "requests.Session().post",
            "import httpx\ns: object = httpx.Client()\ns.get(url)": "httpx.Client().get",
            (
                "import aiohttp\nasync with aiohttp.ClientSession() as c:\n await c.post(url)"
            ): "aiohttp.ClientSession().post",
            "import socket as s\nsock = s.socket()\nsock.connect(addr)": "socket.socket().connect",
            "from socket import create_connection as dial\ndial(addr)": "socket.create_connection",
            "import asyncio as a\nawait a.open_connection(host)": "asyncio.open_connection",
            (
                "from http.client import HTTPSConnection as H\nc = H(host)\nc.request(verb, url)"
            ): "http.client.HTTPSConnection().request",
            "import smtplib\nsmtplib.SMTP(host='mail.example')": "smtplib.SMTP",
        }
        for source, expected in examples.items():
            with self.subTest(source=source):
                result = detect(source)
                self.assertEqual(result.api, expected)
                self.assertEqual(result.site, f"client.py:{len(source.splitlines())}")
                self.assertEqual(result.source, "pkg")

    def test_avoid_false_positives(self):
        for source in [
            "import requests\ncallback = requests.get",
            "import requests as r\nr = {}\nr.get('https://example.org')",
            "from . import requests\nrequests.post(url)",
            "from requests import get\ndef f(get):\n return get(key)",
            "import requests\nc = requests.Session()\nc = {}\nc.get(key)",
            "import httpx\nhttpx.Client()",
            "import urllib.parse\nurllib.parse.urlparse('https://example.org')",
            "from urllib.request import urlopen\nurlopen('file:///notes.txt')",
            "from urllib.request import urlopen\nurlopen(url='data:text/plain,abc')",
            "import socket\nsocket.socket(socket.AF_UNIX).connect(path)",
            "from socket import AF_UNIX, socket\ns = socket(family=AF_UNIX)\ns.connect(path)",
            "from smtplib import SMTP\nSMTP()",
            "from smtplib import SMTP\nSMTP('')",
            "from ftplib import FTP\nFTP(host='')",
            "import localdb as db\ndb.connect()",
            "# requests.get(url)\ntext = 'socket.create_connection(addr)'",
        ]:
            with self.subTest(source=source):
                self.assertFalse(detect(source).api)

    def test_network_evidence_does_not_change_rank(self):
        other = Candidate(Usage("other", []), 59)
        for source in ("repo", "pkg"):
            dep = Usage("networked", [], network=Network(source, "httpx.get", "app.py:3"))
            row = Candidate(dep, 55)
            self.assertEqual(rank([row, other]), [other, row])
            self.assertEqual(row.score, 55)


class InstalledTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.site = self.root / ".venv" / "lib" / "python3.14" / "site-packages"
        self.site.mkdir(parents=True)
        (self.root / "app.py").write_text("pass", encoding="utf-8")
        (self.root / "requirements.txt").write_text("my-tool\nother", encoding="utf-8")

    def package(self, files):
        record = self.site / "my_tool-1.0.dist-info" / "RECORD"
        record.parent.mkdir(exist_ok=True)
        record.write_text("".join(f"{p},,\n" for p in files), encoding="utf-8")
        for name, source in files.items():
            if source is not None:
                path = self.site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([str(self.root), *args]), 0)
        return out.getvalue()

    @patch("socket.socket.connect", side_effect=AssertionError("network access"))
    @patch("socket.getaddrinfo", side_effect=AssertionError("DNS access"))
    def test_installed_call_is_found_offline_without_running_code(self, dns, connect):
        self.package(
            {
                "custom/__init__.py": "raise RuntimeError('must never run')",
                "custom/api.py": "import requests as r\nr.post('https://example.org/secret')",
                "custom/next.py": "import httpx\nhttpx.get(url)",
            }
        )
        self.assertEqual(package_directory(self.root), self.site)
        out = self.run_cli("--top", "1")
        self.assertIn("1 file | 2 declared", out)
        self.assertIn("|my-tool|100|0|0|0|pkg ", out)
        self.assertIn("v1.0", out)
        self.assertIn("requests.post", out)
        self.assertIn("custom/api.py:2", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("next.py", out)
        dns.assert_not_called()
        connect.assert_not_called()

    def test_top_limits_installed_checks_after_ranking(self):
        (self.root / "app.py").write_text("import my_tool", encoding="utf-8")
        with patch("depkiller.cli.inspect_installed") as inspect:
            out = self.run_cli("--top", "1")
        inspect.assert_called_once()
        self.assertEqual([usage.name for usage in inspect.call_args.args[1]], ["other"])
        self.assertIn("1/2 candidates", out)
        self.assertIn("|1|other|100|", out)

    def test_direct_call_needs_no_install_and_leaves_underuse_unchanged(self):
        (self.root / "app.py").write_text(
            "from requests import get as fetch\nfetch(url)\nfetch(url)", encoding="utf-8"
        )
        self.package({"custom/__init__.py": "import socket\nsocket.create_connection(addr)"})
        with patch("depkiller.installed.inspect_record") as check:
            out = self.run_cli("--only", "my-tool", "--map", "my-tool=requests")
        self.assertIn("|my-tool|57|1|2|1|repo|", out)
        self.assertIn("app.py:2", out)
        self.assertEqual(out.count("requests.get"), 1)
        check.assert_not_called()

    def test_explicit_site_is_excluded_from_project(self):
        self.site = self.root / "deps"
        self.site.mkdir()
        self.package(
            {
                "custom/api.py": "import requests",
                "custom/tests/test_remote.py": "import requests\nrequests.post(url)",
                "custom/remote_test.py": "import requests\nrequests.post(url)",
                "examples/demo.py": "import requests\nrequests.post(url)",
            }
        )
        out = self.run_cli("--site-packages", str(self.site))
        self.assertIn("1 file | 2 declared", out)
        self.assertIn("|my-tool|100|0|0|0|no match|", out)
        self.assertIn("|other|100|0|0|0|?|", out)

    def test_partial_or_unsupported_source_is_unknown(self):
        for files in [
            {"custom/api.py": None},
            {"custom/api.py": "import socket\nif True"},
            {"custom/api.py": "pass", "custom/fast.so": None},
            {"custom/api.py": "pass", "../escape.py": None},
            {"custom/fast.pyd": None},
        ]:
            with self.subTest(files=files):
                self.package(files)
                self.assertIn("|my-tool|100|0|0|0|?|", self.run_cli())

    def test_source_limits_and_selection(self):
        self.package({"a.py": "pass", "b.py": "import requests\nrequests.post(url)"})
        with patch("depkiller.installed.MAX_FILES", 1):
            self.assertIn("|my-tool|100|0|0|0|?|", self.run_cli())
        with patch("depkiller.installed.inspect_record") as check:
            self.run_cli("--ignore", "my-tool")
            self.run_cli("--only", "other")
            (self.root / "app.py").write_text("import my_tool", encoding="utf-8")
            self.run_cli("--threshold", "90")
            check.assert_not_called()

    def test_linked_source_directories_are_not_followed(self):
        self.package({"custom/api.py": "import requests\nrequests.post(url)"})
        with patch("depkiller.project.linked", side_effect=lambda path: path.name == "custom"):
            self.assertIn("|my-tool|100|0|0|0|?|", self.run_cli())

    def test_windows_layout_and_path_boundaries(self):
        windows = self.root / ".venv" / "Lib" / "site-packages"
        windows.mkdir(parents=True, exist_ok=True)
        self.assertEqual(package_directory(self.root), windows)
        outside = self.root / "app.py"
        self.assertIsNone(safe_file(self.site, outside))
        self.assertIsNone(safe_file(self.site, Path(os.path.relpath(outside, self.site))))
        usage = Usage("my-tool", [])
        self.package({"custom/api.py": "import httpx\nhttpx.post(url)"})
        inspect_installed(self.site, [usage])
        self.assertEqual(usage.network.api, "httpx.post")
