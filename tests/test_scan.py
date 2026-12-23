import ast
import io
import textwrap
import unittest
import warnings
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from depkiller.project import Declaration
from depkiller.scan import Inventory, References, parse_source, scan


def analyze(source, *, declared=(), local=(), mappings=None, ignored=(), path="app.py"):
    inventory = Inventory(
        {name: Declaration() for name in declared}, set(local), mappings or {}, set(ignored)
    )
    References(inventory, Path(path)).visit(ast.parse(textwrap.dedent(source).strip()))
    return inventory.usage


class DiagnosticTests(unittest.TestCase):
    def test_parse_does_not_echo_syntax_warnings(self):
        with warnings.catch_warnings(record=True, action="always") as seen:
            parse_source(rb'request("private\q")', Path("client.py"))
        self.assertFalse(seen)

    def test_skipped_diagnostic_escapes_paths_and_omits_parser_details(self):
        err = io.StringIO()
        with (
            patch.object(Path, "read_bytes", return_value=b"# coding: private-codec"),
            redirect_stderr(err),
        ):
            skipped = scan(Path("."), [Path("bad\x1b[31m.py")], Inventory({}, set(), {}, set()))
        self.assertEqual(skipped, 1)
        self.assertIn("SyntaxError", err.getvalue())
        self.assertNotIn("private", err.getvalue())
        self.assertNotIn("\x1b", err.getvalue())


class ReferenceTests(unittest.TestCase):
    def test_imports_with_different_distribution_names(self):
        for provider in ("pydispatcher", "pypydispatcher"):
            deps = analyze(
                "from OpenSSL import SSL\nfrom pydispatch import dispatcher\n"
                "SSL.Context(method)\ndispatcher.send(signal)",
                declared=["pyopenssl", provider],
            )
            self.assertEqual(deps["pyopenssl"].symbols, {"OpenSSL.SSL.Context": 1})
            self.assertEqual(deps[provider].symbols, {"pydispatch.dispatcher.send": 1})

    def test_markdown_it_import_distribution(self):
        deps = analyze(
            "from markdown_it import MarkdownIt\nMarkdownIt()", declared=["markdown-it-py"]
        )
        self.assertEqual(deps["markdown-it-py"].symbols, {"markdown_it.MarkdownIt": 1})

    def test_import_guards_preserve_presence_checks_and_nested_bindings(self):
        deps = analyze(
            """
            try:
                import h2
            except ImportError:
                raise
            try:
                import brotli
            except (ModuleNotFoundError, OSError):
                try:
                    import brotlicffi as brotli
                except ImportError:
                    brotli = None
            brotli.decompress(data)
            try:
                import zstandard as z
            except ModuleNotFoundError:
                z = None
            if z:
                z.compress(data)
            """
        )
        for name in ("h2", "brotli", "brotlicffi", "zstandard"):
            self.assertEqual(deps[name].flags, {"guarded"})
        self.assertFalse(deps["h2"].symbols)
        self.assertEqual(deps["brotli"].symbols, {"brotli.decompress": 1})
        self.assertEqual(deps["zstandard"].symbols, {"zstandard": 1, "zstandard.compress": 1})

    def test_guarded_fallback_and_unprotected_imports(self):
        deps = analyze(
            """
            try:
                import tomllib
                def later():
                    import deferred
            except ImportError:
                import tomli as tomllib
            else:
                import other
            finally:
                import cleanup
            tomllib.loads(text)
            try:
                import plain
            except OSError:
                pass
            """
        )
        self.assertEqual(deps["tomli"].flags, {"guarded"})
        self.assertEqual(deps["tomli"].symbols, {"tomli.loads": 1})
        for name in ("deferred", "other", "cleanup", "plain"):
            self.assertFalse(deps[name].flags)

    def test_namespace_imports_resolve_independently(self):
        source = """
            import google.cloud.storage
            import google.protobuf
            google.cloud.storage.Client()
            google.protobuf.message.Message()
        """
        deps = analyze(source)
        self.assertEqual(deps["google-cloud-storage"].symbols, {"google.cloud.storage.Client": 1})
        self.assertEqual(deps["protobuf"].symbols, {"google.protobuf.message.Message": 1})
        deps = analyze(source, ignored=["protobuf"])
        self.assertEqual(set(deps), {"google-cloud-storage"})
        self.assertEqual(deps["google-cloud-storage"].symbols, {"google.cloud.storage.Client": 1})

    def test_explicit_mapping_in_a_local_namespace(self):
        deps = analyze(
            """
            import acme.tools
            import acme.local
            acme.local.run()
            acme.tools.check()
            """,
            local=["acme"],
            declared=["external"],
            mappings={"acme.tools": "external"},
        )
        self.assertEqual(deps["external"].symbols, {"acme.tools.check": 1})

    def test_comprehensions_bind_after_iteration_without_leaking(self):
        for expression in [
            "[r.get(k) for r in r.rows()]",
            "{r.get(k) for r in r.rows()}",
            "{r.get(k): r.get(v) for r in r.rows()}",
            "(r.get(k) for r in r.rows() if r.get(flag))",
        ]:
            with self.subTest(expression=expression):
                dep = analyze(f"import requests as r\n{expression}\nr.post(url)")["requests"]
                self.assertEqual(dep.symbols, {"requests.rows": 1, "requests.post": 1})
                self.assertEqual(dep.network.api, "requests.post")
                self.assertEqual(dep.network.site, "app.py:3")

    def test_loop_and_function_binding_follow_evaluation_order(self):
        deps = analyze(
            """
            import requests as r
            import tomli
            def tomli(parse=tomli.loads):
                return parse('')
            for r in r.get(url):
                r.get(key)
            """
        )
        self.assertEqual(deps["tomli"].symbols, {"tomli.loads": 1})
        self.assertEqual(deps["requests"].symbols, {"requests.get": 1})
        self.assertEqual(deps["requests"].network.site, "app.py:5")

    def test_literal_dynamic_imports_by_keyword(self):
        deps = analyze(
            """
            from importlib import import_module as load
            load(name="demo.api")
            __import__(name="other")
            load(name=".relative", package="p")
            """
        )
        self.assertEqual(set(deps), {"demo", "other"})
        self.assertEqual(deps["demo"].symbols, {"demo.api": 1})
        self.assertEqual(deps["other"].flags, {"dynamic"})

    def test_annotated_exports_in_test_modules(self):
        for path in ["test.py", "app/tests.py"]:
            with self.subTest(path=path):
                dep = analyze('import yaml\n__all__: list[str] = ["yaml"]', path=path)["pyyaml"]
                self.assertTrue(dep.tests_only)
                self.assertEqual(dep.symbols, {"yaml": 1})
