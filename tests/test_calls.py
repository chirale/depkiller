import unittest
from unittest.mock import patch

from depkiller.scan import CallInfo
from tests.test_scan import analyze


class CallTests(unittest.TestCase):
    def test_aliases_merge_calls_and_keep_only_keyword_names(self):
        dep = analyze(
            """
            import demo_codec as c
            from demo_codec import encode as pack
            callback = c.encode
            pack("private", mode="compact", **{"hidden": secret})
            c.encode(data, mode=mode_name, limit=500)
            pack(*items)
            """
        )["demo-codec"]
        self.assertEqual(dep.symbols, {"demo_codec.encode": 4})
        self.assertEqual(dep.sites["demo_codec.encode"], "app.py:3")
        self.assertEqual(
            dep.calls,
            {
                "demo_codec.encode": CallInfo(
                    "app.py:4", 3, {"mode", "limit"}, unpacked=True, non_test_site="app.py:4"
                )
            },
        )
        self.assertNotIn("private", repr(dep.calls))
        self.assertNotIn("hidden", repr(dep.calls))

    def test_nested_calls_belong_to_their_own_symbols(self):
        deps = analyze(
            """
            import demo.core
            import demo.io
            demo.core.encode(demo.io.read(source=path), strict=True).save(target=dest)
            demo.core.close()
            """,
            mappings={"demo.core": "demo-core", "demo.io": "demo-io"},
        )
        self.assertEqual(
            deps["demo-core"].calls,
            {
                "demo.core.encode": CallInfo("app.py:3", 1, {"strict"}, non_test_site="app.py:3"),
                "demo.core.close": CallInfo("app.py:4", 1, non_test_site="app.py:4"),
            },
        )
        self.assertEqual(
            deps["demo-io"].calls,
            {"demo.io.read": CallInfo("app.py:3", 1, {"source"}, non_test_site="app.py:3")},
        )

    def test_shadowed_names_and_references_are_not_calls(self):
        dep = analyze(
            """
            import demo_codec
            def work(demo_codec):
                demo_codec.decode(ignore=True)
            execute(demo_codec.encode, data=items)
            """
        )["demo-codec"]
        self.assertEqual(dep.symbols, {"demo_codec.encode": 1})
        self.assertFalse(dep.calls)

    @patch.dict("depkiller.scan.CLIENTS", {"demo_cloud.Client": {"send"}})
    def test_network_client_methods_do_not_add_usage_symbols(self):
        dep = analyze(
            """
            from demo_cloud import Client
            client = Client(region=region)
            client.send(options=opts)
            Client().send(timeout=5)
            """
        )["demo-cloud"]
        self.assertEqual(dep.network.api, "demo_cloud.Client().send")
        self.assertEqual(dep.symbols, {"demo_cloud.Client": 2})
        self.assertEqual(
            dep.calls,
            {"demo_cloud.Client": CallInfo("app.py:2", 2, {"region"}, non_test_site="app.py:2")},
        )
