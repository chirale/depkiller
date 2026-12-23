import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from http.client import HTTPException
from pathlib import Path
from unittest.mock import patch

from depkiller.popularity import (
    MAX_BYTES,
    MAX_CACHE_BYTES,
    PYPI,
    STATS,
    cache_directory,
    download_data,
    enrich,
    lookup,
    project_data,
    request,
)
from depkiller.ranking import Candidate, Signals
from depkiller.scan import Usage


class PopularityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=folder.name))

    def test_current_release_and_summary(self):
        data = project_data(
            {
                "info": {"summary": None, "description": "one\n two  " + "x" * 300},
                "urls": [
                    {"upload_time": "2012-01-01", "yanked": True},
                    {"upload_time": "bad date"},
                    {"upload_time": "2024-12-01"},
                    {"upload_time_iso_8601": "2024-10-28T19:39:03.050Z"},
                ],
            }
        )
        self.assertEqual(data["released"], "2024-10-28")
        self.assertTrue(data["summary"].startswith("one two "))
        self.assertEqual(len(data["summary"]), 180)
        blank = {"info": {"summary": "  ", "description": "fallback text"}}
        self.assertEqual(project_data(blank)["summary"], "fallback text")
        self.assertIsNone(project_data({})["released"])
        for count in [-1, "123", True, None]:
            with self.assertRaises(ValueError):
                download_data({"data": {"last_month": count}})

    def test_direct_publishers_are_deduplicated_and_credits_are_ignored(self):
        payload = {"info": {"maintainer": "One author", "maintainer_email": "a@example.org"}}
        self.assertIsNone(project_data(payload)["maintainers"])
        payload["ownership"] = {
            "roles": [
                {"role": "Owner", "user": "OwnerName"},
                {"role": "Maintainer", "user": "ownername"},
                {"role": "Maintainer", "user": "AnotherUser"},
            ],
            "organization": None,
        }
        data = project_data(payload)
        self.assertEqual(data["maintainers"], 2)
        self.assertFalse(data["organization_owned"])
        payload["ownership"]["organization"] = "project-org"
        self.assertTrue(project_data(payload)["organization_owned"])

    def test_missing_or_incomplete_roster_is_neutral(self):
        owner = {"role": "Owner", "user": "owner"}
        for ownership in [
            None,
            "invalid",
            {},
            {"roles": "invalid"},
            {"roles": [owner, {}]},
            {"roles": [owner, {"role": "Maintainer", "user": " "}]},
            {"roles": [owner, {"role": "Unknown", "user": "another"}]},
        ]:
            with self.subTest(ownership=ownership):
                data = project_data({"ownership": ownership, "info": {"summary": "available"}})
                self.assertIsNone(data["maintainers"])
                self.assertEqual(data["summary"], "available")
        self.assertEqual(project_data({"ownership": {"roles": []}})["maintainers"], 0)

    @patch("depkiller.popularity.request")
    def test_refresh_old_pypi_cache_once_without_storing_usernames(self, get):
        cache = self.cache / "depkiller"
        cache.mkdir()
        path = cache / f"{PYPI}-demo.json"
        path.write_text('{"summary":"old","released":null}', encoding="utf-8")
        (cache / f"{STATS}-demo.json").write_text('{"downloads":500}', encoding="utf-8")
        get.return_value = {"ownership": {"roles": [{"user": "PrivateName", "role": "Owner"}]}}
        row = Candidate(Usage("demo", []), 70)
        for _ in range(2):
            enrich([row])
            self.assertEqual(row.signals.maintainers, 1)
            self.assertEqual(row.score, 70)
        get.assert_called_once_with(PYPI, "demo")
        self.assertNotIn("PrivateName", path.read_text(encoding="utf-8"))

    @patch("depkiller.popularity.HTTPSConnection")
    def test_fixed_hosts_timeout_and_bounded_reads(self, https):
        conn = https.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"value": 1}'
        for host, url in [(PYPI, "/pypi/demo/json"), (STATS, "/api/packages/demo/recent")]:
            self.assertEqual(request(host, "demo"), {"value": 1})
            https.assert_called_with(host, timeout=4)
            self.assertEqual(conn.request.call_args.args, ("GET", url))
            response.read.assert_called_with(MAX_BYTES + 1)
        response.status = 302
        with self.assertRaises(HTTPException):
            request(PYPI, "demo")
        response.status = 200
        with patch("depkiller.popularity.MAX_BYTES", 4), self.assertRaises(ValueError):
            request(PYPI, "demo")
        self.assertEqual(conn.close.call_count, 4)

    @patch("depkiller.popularity.HTTPSConnection")
    def test_only_normalized_names_and_expected_hosts_reach_network_or_cache(self, https):
        for host, name in [
            ("other.invalid", "demo"),
            (PYPI, "demo?a=b"),
            (STATS, "demo/other"),
            (PYPI, "My_Private_Package"),
        ]:
            with self.subTest(host=host, name=name):
                with self.assertRaises(ValueError):
                    request(host, name)
                with self.assertRaises(ValueError):
                    lookup(host, [name], self.cache)
        https.assert_not_called()
        self.assertEqual(list(self.cache.iterdir()), [])

    @patch("depkiller.popularity.request")
    def test_timeout_and_partial_data_preserve_local_result(self, get):
        def partial(host, name):
            if host == STATS:
                raise TimeoutError()
            return {"info": {"summary": "available"}, "urls": [{"upload_time": "2010-01-01"}]}

        get.side_effect = partial
        rows = [Candidate(Usage(name, []), 70) for name in ("rare", "other")]
        err = io.StringIO()
        with redirect_stderr(err):
            enrich(rows)
        self.assertIn("2 unavailable", err.getvalue())
        self.assertEqual(get.call_count, 3)
        for row in rows:
            self.assertEqual(row.score, 70)
            self.assertEqual(row.signals.summary, "available")
            self.assertIsNone(row.signals.downloads)

    @patch("depkiller.popularity.request")
    def test_empty_invalid_or_rate_limited(self, get):
        enrich([])
        get.assert_not_called()
        get.side_effect = [HTTPException("HTTP 404"), [], HTTPException("HTTP 429")]
        with redirect_stderr(io.StringIO()):
            self.assertEqual(lookup(STATS, ["a", "b", "c", "d"], self.cache), {})
        self.assertEqual(get.call_count, 3)

    @patch("depkiller.popularity.request", side_effect=HTTPException("bad\nresponse"))
    def test_diagnostics_do_not_echo_arbitrary_http_text(self, get):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(lookup(STATS, ["demo"], self.cache), {})
        self.assertEqual(err.getvalue(), f"{STATS}: 1 unavailable (HTTPException)\n")

    @patch("depkiller.popularity.request")
    def test_invalid_or_expired_cache_is_replaced(self, get):
        path = self.cache / f"{STATS}-demo.json"
        path.write_text("invalid", encoding="utf-8")
        get.return_value = {"data": {"last_month": 99}}
        self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 99}})
        os.utime(path, (time.time() - 90_000,) * 2)
        get.return_value = {"data": {"last_month": 100}}
        self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 100}})
        self.assertEqual(get.call_count, 2)

    @patch("depkiller.popularity.request", return_value={"data": {"last_month": 99}})
    def test_malformed_deep_or_oversized_cache_is_ignored(self, get):
        path = self.cache / f"{STATS}-demo.json"
        for content in [
            "{}",
            '{"downloads":true}',
            "[" * 2000 + "]" * 2000,
            '{"downloads":2}' + " " * MAX_CACHE_BYTES,
        ]:
            path.write_text(content, encoding="utf-8")
            self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 99}})
        self.assertEqual(get.call_count, 4)

    @patch("depkiller.popularity.request", return_value={"data": {"last_month": 99}})
    def test_refresh_replaces_the_file_instead_of_truncating_it(self, get):
        path = self.cache / f"{STATS}-demo.json"
        path.write_text("stale", encoding="utf-8")
        original = path.stat()
        for _ in range(2):
            self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 99}})
        self.assertFalse(os.path.samestat(original, path.stat()))
        get.assert_called_once()

    @patch("depkiller.popularity.request", return_value={"data": {"last_month": 99}})
    def test_linked_cache_directory_is_skipped(self, get):
        with patch.object(Path, "is_symlink", return_value=True):
            self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 99}})
        self.assertEqual(list(self.cache.iterdir()), [])

    @patch("depkiller.popularity.request", return_value={"data": {"last_month": 99}})
    def test_failed_write_preserves_old_cache_and_returns_live_data(self, get):
        path = self.cache / f"{STATS}-demo.json"
        path.write_text("stale", encoding="utf-8")
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertEqual(lookup(STATS, ["demo"], self.cache), {"demo": {"downloads": 99}})
        self.assertEqual(path.read_text(encoding="utf-8"), "stale")
        self.assertEqual(list(self.cache.iterdir()), [path])

    def test_cache_paths_cannot_be_relative_to_scanned_project(self):
        with patch.dict(os.environ, XDG_CACHE_HOME=".", LOCALAPPDATA=str(self.cache)):
            self.assertEqual(cache_directory(), self.cache / "depkiller")
        with (
            patch.dict(os.environ, clear=True),
            patch.object(Path, "home", side_effect=RuntimeError),
        ):
            self.assertIsNone(cache_directory())

    @patch("depkiller.popularity.request", return_value={})
    def test_metadata_missing_is_neutral(self, get):
        row = Candidate(Usage("absent", []), 70)
        with redirect_stderr(io.StringIO()):
            enrich([row])
        self.assertEqual(row.signals, Signals())
