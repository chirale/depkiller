import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depkiller.cli import main
from depkiller.project import declarations, find_sources
from depkiller.scan import Inventory, scan


class ProjectTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main([str(self.root), *args]), 0)
        return out.getvalue(), err.getvalue()

    def analyze(self):
        files, local = find_sources(self.root, [])
        inventory = Inventory(declarations(self.root), local, {}, set())
        self.assertEqual(scan(self.root, files, inventory), 0)
        return inventory.usage

    def test_module_entry_point_and_no_execution(self):
        self.write("requirements.txt", "unused\n")
        self.write("app.py", "raise RuntimeError('must never run')\n")
        run = subprocess.run(
            [sys.executable, "-m", "depkiller", str(self.root)],
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
        )
        self.assertEqual(run.stderr, "")
        self.assertIn("|1|unused|100|0|0|0|", run.stdout)
        self.assertIn("check CLI/plugins", run.stdout)

    def test_manifests_normalization_and_local_includes(self):
        self.write(
            "pyproject.toml",
            """
            [project]
            dependencies = ["Some_Name[socks]>=2", "main @ https://example.invalid/x"]
            [project.optional-dependencies]
            web = ["Flask"]
            [dependency-groups]
            test = ["pytest", {include-group = "lint"}]
            lint = ["ruff"]
            [tool.poetry.dependencies]
            python = ">=3.14"
            Pillow = "*"
            [tool.poetry.group.docs.dependencies]
            mkdocs = "*"
            [tool.uv]
            dev-dependencies = ["ipdb"]
        """,
        )
        self.write(
            "requirements.txt",
            """
            --index-url https://example.invalid
            -r pins/base.in
            -r https://example.invalid/requirements.txt
            Some.Name==3
            ./tools
            git+https://example.invalid
        """,
        )
        self.write(
            "pins/base.in",
            """
            --requirement=base.in
            platform-only; sys_platform == 'win32' # comment
        """,
        )
        self.write("requirements/dev.txt", "Mypy\n")
        deps = declarations(self.root)
        self.assertEqual(
            set(deps),
            {
                "some-name",
                "main",
                "flask",
                "pytest",
                "ruff",
                "pillow",
                "mkdocs",
                "ipdb",
                "platform-only",
                "mypy",
            },
        )
        self.assertEqual(deps["some-name"].origins, ["pyproject.toml", "requirements.txt:4"])
        self.assertEqual(deps["flask"].origins, ["extra:web"])
        self.assertEqual(deps["pytest"].origins, ["group:test"])

    def test_configured_tools_and_multiple_manifests(self):
        self.write(
            "pyproject.toml",
            """
            [project]
            name = "self"
            dependencies = ["ruff", "self[web]"]
            [tool.ruff]
            line-length = 99
        """,
        )
        self.write(
            "setup.cfg",
            """
            [options]
            install_requires =
                config-only>=1
            [options.extras_require]
            db =
                driver
        """,
        )
        self.write(
            "Pipfile",
            """
            [packages]
            web = "*"
            [dev-packages]
            coverage = "*"
        """,
        )
        self.write("app.py", "print('x')")
        out, _ = self.run_cli()
        self.assertIn("5 declared", out)
        self.assertIn("|ruff|75|", out)
        self.assertIn("tool.ruff", out)
        self.assertIn("|driver|", out)
        self.assertIn("Pipfile:dev-packages", out)
        self.assertNotIn("|self|", out)

    @patch("depkiller.popularity.enrich")
    def test_allow_list_before_enrichment(self, enrich):
        self.write("requirements.txt", "a\nb\nc\n")
        self.write("run.py", "import a")
        out, _ = self.run_cli("--only", "A", "--only", "c", "--popularity")
        self.assertEqual([c.usage.name for c in enrich.call_args.args[0]], ["c", "a"])
        self.assertNotIn("|b|", out)

    @patch("depkiller.popularity.enrich")
    def test_excluded_local_modules_do_not_become_online_candidates(self, enrich):
        self.write("app.py", "import internal, private_lib, helpers, tools, public_pkg")
        self.write("internal.py", "import hidden")
        self.write("src/private_lib/__init__.py", "import hidden")
        self.write("src/helpers.py", "import hidden")
        self.write("tools/tasks.py", "import hidden")
        for pattern in ("src/*", "src"):
            out, _ = self.run_cli(
                "--popularity",
                "--exclude",
                "internal.py",
                "--exclude",
                pattern,
                "--exclude",
                "tools/*",
            )
            self.assertIn("1 file | 1 inferred", out)
            self.assertEqual([c.usage.name for c in enrich.call_args.args[0]], ["public-pkg"])

    @patch("depkiller.popularity.enrich")
    def test_invalid_filters_fail_before_online_lookups(self, enrich):
        self.write("requirements.txt", "internal_lib\npublic")
        self.write("app.py", "pass")
        for option in ("--ignore", "--only"):
            for name in ("", "internal-lib>=1", "internal_lib[cli]", "internal-lib,public"):
                with self.subTest(option=option, name=name), self.assertRaises(SystemExit) as exc:
                    self.run_cli("--popularity", option, name)
                self.assertEqual(exc.exception.code, 2)
        enrich.assert_not_called()
        out, _ = self.run_cli(
            "--popularity", "--only", "internal-lib", "--only", "public", "--ignore", "INTERNAL.Lib"
        )
        self.assertEqual([c.usage.name for c in enrich.call_args.args[0]], ["public"])
        self.assertNotIn("internal", out)
        out, _ = self.run_cli("--ignore", "internal_lib", "--ignore", "public")
        self.assertIn("2 declared", out)
        self.assertIn("No candidates.", out)
        self.assertNotIn("internal", out)

    @patch("depkiller.popularity.enrich")
    @patch("socket.socket.connect", side_effect=AssertionError("network access"))
    @patch("socket.getaddrinfo", side_effect=AssertionError("DNS access"))
    def test_offline_is_default_and_flag_must_be_explicit(self, dns, connect, enrich):
        self.write("requirements.txt", "rare\n")
        self.write("app.py", "import rare\nrare.run()\n")
        out, _ = self.run_cli()
        self.assertIn("offline", out)
        self.assertNotIn("PyPI", out)
        self.assertNotIn("Maintainers", out)
        with self.assertRaises(SystemExit):
            self.run_cli("--pop")
        dns.assert_not_called()
        connect.assert_not_called()
        enrich.assert_not_called()

    def test_aliases_chains_and_scopes(self):
        self.write(
            "app.py",
            """
            import requests as r, yaml
            from PIL import Image as I
            from sklearn.metrics import accuracy_score as accuracy
            from .local import something
            def shadow(r):
                return r.fake()
            def inner():
                import tomli as r
                return r.loads("")
            I.open("demo.jpg").save("new.jpg")
            r.get("url").json()
            r.get("url")
            r.utils.quote("text")
            accuracy([], [])
            __all__ = ["yaml"]
            r = object()
            r.not_requests()
        """,
        )
        deps = self.analyze()
        self.assertEqual(set(deps), {"requests", "tomli", "pillow", "scikit-learn", "pyyaml"})
        self.assertEqual(deps["requests"].symbols, {"requests.get": 2, "requests.utils.quote": 1})
        self.assertEqual(deps["requests"].sites["requests.get"], "app.py:11")
        self.assertEqual(deps["tomli"].symbols, {"tomli.loads": 1})
        self.assertEqual(deps["pillow"].symbols, {"PIL.Image.open": 1})
        self.assertEqual(deps["scikit-learn"].symbols, {"sklearn.metrics.accuracy_score": 1})
        self.assertEqual(deps["pyyaml"].symbols, {"yaml": 1})

    def test_import_only_dynamic_and_wildcard(self):
        self.write(
            "tests/test_demo.py",
            """
            import importlib as lib
            from importlib import import_module as load
            from plug import *
            import side_effect
            lib.import_module("first.lib")
            load("second")
            __import__("third")
            load(".relative", package="p")
        """,
        )
        out, _ = self.run_cli()
        self.assertIn("tests only wildcard", out)
        self.assertIn("check side effects/exports", out)
        self.assertIn("|side-effect|80|1|0|0|", out)
        self.assertIn("|plug|80|", out)
        for name in ("first", "second", "third"):
            self.assertIn(f"|{name}|63|", out)
        self.assertNotIn("relative", out)
        self.assertEqual(out.count("tests only dynamic"), 3)

    def test_inference_filters_stdlib_local_modules_and_environments(self):
        self.write("src/demo/__init__.py", "")
        self.write("src/utils.py", "import sys")
        self.write(
            "app.py",
            """
            import math, os, tomllib, demo, utils, other
            from .foo import bar
        """,
        )
        for folder in (".venv", "build", "dist", "vendor", ".hidden", "env2", "generated"):
            self.write(f"{folder}/bad.py", "import unwanted")
        self.write("env2/pyvenv.cfg", "")
        out, _ = self.run_cli("--exclude", "generated")
        self.assertIn("1 inferred", out)
        self.assertIn("|other|", out)

    def test_threshold_limit_mapping_and_ignoring(self):
        self.write("requirements.txt", "internal\nmy-pkg\nheavy\ntomli\n")
        self.write(
            "app.py",
            """
            import custom
            from tomli import loads
            import heavy
            heavy.one(heavy.two(), heavy.three(), heavy.four())
            loads("")
        """,
        )
        args = ["--map", "My_Pkg=custom", "--ignore", "INTERNAL"]
        out, err = self.run_cli(*args)
        self.assertEqual(err, "")
        self.assertIn("2/2 candidates", out)
        self.assertNotIn("|heavy|", out)
        self.assertNotIn("internal", out)
        self.assertIn("|my-pkg|80|", out)
        self.assertIn("tomllib", out)
        out, _ = self.run_cli(*args, "--top", "1", "--threshold", "0")
        self.assertIn("1/3 candidates", out)
        self.assertNotIn("tomli", out)

    @patch("depkiller.popularity.enrich")
    @patch("depkiller.cli.inspect_installed")
    def test_only_explains_filters_without_enriching_omitted_names(self, inspect, enrich):
        self.write("requirements.txt", "demo-codec\nwide\nplugin\nprivate\nhelper\n")
        self.write(
            "app.py",
            "import demo_codec, wide, helper\nhelper.go()\nwide.go()\n" + "demo_codec.read()\n" * 5,
        )
        args = [
            "--only",
            "DEMO_Codec",
            "--only",
            "missing",
            "--only",
            "plugin",
            "--only",
            "wide",
            "--only",
            "helper",
            "--only",
            "private",
            "--ignore",
            "private",
            "--replacement-candidates",
            "--top",
            "1",
            "--popularity",
        ]
        out, err = self.run_cli(*args)
        self.assertEqual(err, "")
        self.assertIn("filtered by `--only`", out)
        self.assertIn("underuse 47 is below threshold 50", out)
        self.assertIn("--threshold 0", out)
        self.assertIn("not declared here", out)
        self.assertIn("no API references", out)
        self.assertIn("outside the displayed rows", out)
        self.assertNotIn("private", out)
        self.assertEqual([u.name for u in inspect.call_args.args[1]], ["helper"])
        self.assertEqual([row.usage.name for row in enrich.call_args.args[0]], ["helper"])
        data = json.loads(self.run_cli(*args, "--json")[0])
        project = data["projects"][0]
        self.assertEqual(project["candidate_count"], 2)
        self.assertEqual(
            {name: info["reason"] for name, info in project["omitted"].items()},
            {
                "demo-codec": "below_threshold",
                "missing": "not_found",
                "plugin": "no_api_references",
                "wide": "outside_top",
            },
        )
        self.assertEqual(project["omitted"]["demo-codec"]["underuse"], 47)
        self.assertIn("popularity", project["candidates"][0])

    def test_only_no_results_distinguishes_threshold_from_unmatched_import(self):
        self.write("app.py", "import demo_codec\ndemo_codec.write(data)\n")
        out, _ = self.run_cli("--only", "unknown")
        self.assertIn("no matching import inferred", out)
        out, _ = self.run_cli("--only", "demo-codec", "--threshold", "64")
        self.assertIn("below threshold 64", out)
        self.assertIn("No candidates.", out)
        out, _ = self.run_cli("--only", "demo-codec")
        self.assertIn("|demo-codec|63|", out)
        self.assertNotIn("Omitted selections", out)

    def test_replacement_candidates_prioritize_narrow_usage_before_top(self):
        self.write("requirements.txt", "unused\nregistration\nsmall\nwide\npair\n")
        self.write(
            "app.py",
            "import registration, small, wide, pair\n"
            "wide.a(wide.b(), wide.c())\n"
            "pair.a(pair.b())\n" + "small.work()\n" * 20,
        )

        def rows(*args):
            data = json.loads(self.run_cli("--json", "--threshold", "0", *args)[0])
            return [(c["name"], c["underuse"]) for c in data["projects"][0]["candidates"]]

        default = rows()
        self.assertEqual(
            [name for name, _ in default], ["unused", "registration", "pair", "wide", "small"]
        )
        mode = "--replacement-candidates"
        self.assertEqual(rows(mode), [default[2], default[4], default[3]])
        self.assertEqual(rows(mode, "--top", "2"), [default[2], default[4]])
        out, _ = self.run_cli(mode)
        self.assertIn("1/1 candidate", out)
        self.assertIn("|pair|", out)

    def test_plan_and_json_distinguish_references_from_direct_calls_without_values(self):
        self.write(
            "app.py",
            """
            from demo_codec import encode as pack
            callback = pack
            pack('sensitive', strict=True, **hidden_options)
            pack(payload, limit=12345678, strict=False)
            """,
        )
        out, _ = self.run_cli("--plan")
        self.assertIn("2 calls, first at `app.py:3`", out)
        self.assertIn("Trace forwarded keyword arguments", out)
        self.assertIn("`limit`, `strict`, `**` (unknown keys)", out)
        raw, err = self.run_cli("--json", "--plan")
        self.assertEqual(err, "")
        for value in ("sensitive", "hidden_options", "payload", "12345678", str(self.root)):
            self.assertNotIn(value, raw + out)
        data = json.loads(raw)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["removal_risk"], "unknown")
        (project,) = data["projects"]
        (row,) = project["candidates"]
        self.assertTrue(project["inferred"])
        self.assertIn("direct dependency", project["checks"][0])
        self.assertEqual(row["references"], 3)
        self.assertNotIn("popularity", row)
        self.assertEqual(row["apis"][0]["site"], "app.py:2")
        self.assertEqual(
            row["apis"][0]["calls"],
            {
                "count": 2,
                "site": "app.py:3",
                "test_count": 0,
                "non_test_count": 2,
                "test_site": "",
                "non_test_site": "app.py:3",
                "keywords": ["limit", "strict"],
                "unpacked": True,
            },
        )

    def test_imports_outside_tests_with_direct_calls_only_in_tests(self):
        self.write("app.py", "import demo_codec\ncallback = demo_codec.pack\n")
        self.write("tests/unit.py", "import demo_codec\ndemo_codec.pack(data)\n")
        opts = ["--threshold", "0", "--plan"]
        (row,) = json.loads(self.run_cli("--json", *opts)[0])["projects"][0]["candidates"]
        self.assertFalse(row["tests_only"])
        self.assertIn("callbacks", row["check"])
        calls = row["apis"][0]["calls"]
        self.assertEqual((calls["test_count"], calls["non_test_count"]), (1, 0))
        self.assertEqual(calls["test_site"], "tests/unit.py:2")
        out, _ = self.run_cli(*opts)
        self.assertIn("calls only in tests, imports elsewhere", out)
        self.assertIn("test calls only", out)

    def test_mixed_calls_keep_both_sites_and_first_observation(self):
        self.write("conftest.py", "from demo import run\nrun()\nrun()\n")
        self.write("main.py", "from demo import run\nrun()\n")
        opts = ["--threshold", "0", "--plan"]
        (row,) = json.loads(self.run_cli("--json", *opts)[0])["projects"][0]["candidates"]
        calls = row["apis"][0]["calls"]
        self.assertEqual((calls["test_count"], calls["non_test_count"]), (2, 1))
        self.assertEqual((calls["site"], calls["test_site"]), ("conftest.py:2", "conftest.py:2"))
        self.assertEqual(calls["non_test_site"], "main.py:2")
        out, _ = self.run_cli(*opts)
        self.assertIn("2 in tests at `conftest.py:2`, 1 elsewhere at `main.py:2`", out)
        self.assertNotIn("calls only in tests", out)

    def test_json_preserves_coverage_warnings_without_replacement_advice(self):
        self.write("requirements.txt", "tomli\nunused")
        self.write("good.py", "import tomli\ntomli.loads(text)")
        self.write("bad.py", "if True")
        self.write("deps/tomli-1.dist-info/RECORD", "tomli.py,,")
        self.write("deps/tomli.py", "pass")
        out, err = self.run_cli("--json", "--plan", "--site-packages", str(self.root / "deps"))
        self.assertIn("bad.py", err)
        project = json.loads(out)["projects"][0]
        self.assertTrue(project["incomplete"])
        self.assertEqual(project["skipped"], 1)
        self.assertIn("coverage gaps", project["checks"][0])
        unused, parser = project["candidates"]
        self.assertFalse(unused["tests_only"])
        self.assertEqual(parser["network"]["source"], "?")
        self.assertNotIn("check", parser)
        self.assertNotIn("compare", parser)

    def test_incomplete_plan_takes_precedence_even_when_filter_removes_all_rows(self):
        self.write("requirements.txt", "demo\n")
        self.write("broken.py", "if True")
        args = ["--only", "demo", "--replacement-candidates", "--plan"]
        out, _ = self.run_cli(*args)
        self.assertIn("coverage gaps", out)
        self.assertNotIn("Run without", out)
        data = json.loads(self.run_cli(*args, "--json")[0])["projects"][0]
        self.assertEqual(data["candidates"], [])
        self.assertIn("coverage gaps", data["checks"][0])

    def test_plan_groups_checks_and_keeps_ranking_and_sources_unchanged(self):
        self.write("requirements.txt", "unused\nother\nrequests\ntomli")
        self.write("app.py", "import requests, tomli\nrequests.get(url)\ntomli.loads(text)")
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        default, _ = self.run_cli()
        out, _ = self.run_cli("--plan")
        self.assertNotIn("## Review plan", default)
        self.assertIn("**other**, **unused**", out)
        self.assertEqual(out.count("Check entry points"), 1)
        self.assertIn("timeouts", out)
        self.assertIn("Python 3.11+", out)
        self.assertIn("cost more to maintain", out)
        self.assertEqual(
            default.partition("## Usage footprint")[2], out.partition("## Usage footprint")[2]
        )
        limited, _ = self.run_cli("--plan", "--top", "1")
        self.assertIn("**other**", limited)
        self.assertNotIn("**unused**", limited)
        self.assertNotIn("timeouts", limited)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})

    def test_usage_footprint_is_not_a_removal_risk_estimate(self):
        self.write("requirements.txt", "unused\nside-effect\nrequests\nmore-itertools")
        self.write(
            "app.py",
            "import side_effect, requests, more_itertools\nrequests.get(url)\n"
            + "more_itertools.first(items, default=None)\n" * 20,
        )
        out, _ = self.run_cli("--threshold", "0")
        self.assertIn("## Usage footprint", out)
        self.assertIn("Removal risk is **unknown**", out)
        self.assertNotIn("|Risk|", out)
        self.assertIn("|1|unused|100|0|0|0|", out)
        self.assertIn("|2|side-effect|80|1|0|0|", out)
        self.assertIn("|3|requests|63|1|1|1|repo|", out)
        self.assertIn("|4|more-itertools|37|1|20|1|", out)

    def test_shared_import_requires_a_provider_choice(self):
        self.write("requirements.txt", "pydispatcher\npypydispatcher")
        self.write("app.py", "from pydispatch import dispatcher\ndispatcher.send(signal)")
        out, _ = self.run_cli("--plan")
        self.assertEqual(out.count("shared import `pydispatch`"), 2)
        self.assertNotIn("no import match", out)
        self.assertIn("Check platform markers", out)
        out, _ = self.run_cli("--ignore", "pypydispatcher")
        self.assertIn("shared import `pydispatch`", out)
        out, _ = self.run_cli("--map", "pydispatcher=pydispatch", "--ignore", "pypydispatcher")
        self.assertIn("|pydispatcher|63|1|1|1|", out)
        self.assertNotIn("shared import", out)

    def test_plan_handles_inference_guards_and_incomplete_scans(self):
        self.write("app.py", "try:\n import tomli\nexcept ImportError:\n pass\ntomli.loads(data)")
        out, _ = self.run_cli("--plan")
        self.assertIn("direct dependency", out)
        self.assertIn("including the fallback", out)
        self.write("bad.py", "if True")
        out, _ = self.run_cli("--plan")
        self.assertIn("coverage gaps", out)
        self.assertNotIn("compare `tomllib`", out)
        self.assertNotIn("including the fallback", out)

    def test_plan_does_not_assume_mapped_requests_is_the_requests_distribution(self):
        self.write("app.py", "import requests\nrequests.get(url)")
        out, _ = self.run_cli("--map", "custom=requests", "--plan")
        self.assertNotIn("urllib.request", out)
        self.assertIn("network path", out)

    def test_encoding_cookie_and_partial_results(self):
        self.write("requirements.txt", "rare\n")
        self.write("broken.py", "if True")
        (self.root / "ok.py").write_bytes(b"# coding: latin-1\nimport rare\nrare.run('\xe9')\n")
        out, err = self.run_cli()
        self.assertIn("broken.py", err)
        self.assertNotIn("broken.py", out)
        self.assertIn("Incomplete scan", out)
        self.assertIn("|rare|63|1|1|1|", out)
        self.assertIn("Removal risk is **unknown**", out)

    def test_incomplete_scan_preserves_positive_evidence_only(self):
        self.write("requirements.txt", "rare\nrequests")
        self.write("app.py", "import requests\nrequests.get(url)")
        self.write("broken.py", "if True")
        self.write("deps/rare-1.0.dist-info/RECORD", "rare.py,,")
        self.write("deps/rare.py", "pass")
        out, _ = self.run_cli("--site-packages", str(self.root / "deps"))
        self.assertIn("|rare|100|0|0|0|?|", out)
        self.assertIn("|requests|63|1|1|1|repo|", out)
        self.assertNotIn("no import", out)
        self.assertNotIn("no match", out)

    def test_bad_metadata_diagnostics(self):
        self.write("setup.cfg", "https://private.example/confidential")
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as exc:
            main([str(self.root)])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("setup.cfg", err.getvalue())
        self.assertNotIn("confidential", err.getvalue())
        with patch("depkiller.cli.declarations", side_effect=RecursionError):
            with self.assertRaises(SystemExit) as exc:
                self.run_cli()
            self.assertEqual(exc.exception.code, 2)

    def test_empty_and_invalid_input(self):
        out, _ = self.run_cli()
        self.assertIn("No third-party dependencies found", out)
        for args in (["--top", "0"], ["--threshold", "101"], ["--map", "bad"]):
            with self.assertRaises(SystemExit) as exc:
                self.run_cli(*args)
            self.assertEqual(exc.exception.code, 2)
        self.write("pyproject.toml", "[invalid")
        with self.assertRaises(SystemExit) as exc:
            self.run_cli()
        self.assertEqual(exc.exception.code, 2)

    def test_only_displayed_names_reach_online_services(self):
        self.write("requirements.txt", "private\ncommon\nrare\nheavy")
        self.write("app.py", "import heavy\nheavy.do(heavy.a, heavy.b, heavy.c)\n")
        calls = []

        def fake_request(host, name):
            calls.append((host, name))
            if host == "pypistats.org":
                return {"data": {"last_month": 0 if name == "rare" else 900_000}}
            return {
                "info": {"summary": f"{name} text\n| # header \x60 <img>"},
                "urls": [{"upload_time": "2015-03-04"}],
            }

        with (
            patch.dict(os.environ, XDG_CACHE_HOME=str(self.root)),
            patch("depkiller.popularity.request", side_effect=fake_request),
        ):
            out, err = self.run_cli("--popularity", "--top", "1", "--ignore", "private")
            self.assertEqual(err, "")
            self.assertEqual(
                self.run_cli("--popularity", "--top", "1", "--ignore", "private")[0], out
            )
        self.assertCountEqual(
            calls,
            [("pypi.org", "common"), ("pypistats.org", "common")],
        )
        self.assertIn("common text / # header ' <img>", out)
        self.assertNotIn("rare", out)
        self.assertLess(out.index("common text"), out.index("## Usage footprint"))
        self.assertIn("|1|common|100|", out.splitlines()[-1])

    def test_registry_context_preserves_local_order_and_scores(self):
        self.write("requirements.txt", "org\nmissing\nsolo\npair")
        self.write("app.py", "pass")

        def fake_request(host, name):
            if host == "pypistats.org":
                return {"data": {"last_month": 200}}
            roles = [{"role": "Owner", "user": "first-user"}]
            if name == "pair":
                roles.append({"role": "Maintainer", "user": "second-user"})
            return {
                "urls": [{"upload_time": "2015-03-04"}],
                "ownership": {
                    "roles": roles if name != "missing" else None,
                    "organization": "team" if name == "org" else None,
                },
            }

        with (
            patch.dict(os.environ, XDG_CACHE_HOME=str(self.root)),
            patch("depkiller.popularity.request", side_effect=fake_request) as request,
        ):
            out, err = self.run_cli("--popularity")
        self.assertEqual(request.call_count, 8)
        self.assertEqual(err, "")
        self.assertIn("|Maintainers|", out)
        self.assertNotIn("Delta", out)
        self.assertNotIn("first-user", out)
        rows = out.splitlines()[-4:]
        for row, name, count in zip(
            rows,
            ["missing", "org", "pair", "solo"],
            ["?", "1 (org)", "2", "1"],
            strict=True,
        ):
            self.assertIn(f"|{name}|100|", row)
            self.assertIn(f"|{count}|`requirements.txt", row)
