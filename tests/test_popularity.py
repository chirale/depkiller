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
    PYPI,
    STATS,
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
        self.assertIsNone(project_data({})["released"])
        for count in [-1, "123", True, None]:
            with self.assertRaises(ValueError):
                download_data({"data": {"last_month": count}})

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
        self.assertEqual(conn.close.call_count, 3)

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

    @patch("depkiller.popularity.request", return_value={})
    def test_metadata_missing_is_neutral(self, get):
        row = Candidate(Usage("absent", []), 70)
        with redirect_stderr(io.StringIO()):
            enrich([row])
        self.assertEqual(row.signals, Signals())
