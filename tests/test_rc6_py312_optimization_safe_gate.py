"""The active offhost parity gate and workload must not vanish under -O."""
import ast
from copy import deepcopy
import inspect
import sys
import types
import unittest
from unittest.mock import patch

from scripts import porota_py312_runtime_benchmark as benchmark


class OptimizationSafeGate(unittest.TestCase):
    def qualified(self):
        expected = {"vector": {"finance": ["fixture"], "native": ["historical"],
             "broker_wire": "exact-wire", "aiops_labels": [1], "technical_flags": ["UP"],
             "numeric_values": [1.0, 2.0]}}
        actual = deepcopy(expected)
        actual.update(python="3.12.16", msgpack_backend="msgpack.fallback",
                      native_digest_domain=benchmark.CANONICAL_NATIVE_DOMAIN,
                      native_sha256=benchmark.CANONICAL_NATIVE_SHA256)
        actual["vector"]["native"] = list(benchmark.CANONICAL_NATIVE_DIGESTS)
        versions = {"numpy":"2.5.5", "scipy":"1.18.1", "scikit-learn":"1.10.0",
            "pandas":"2.3.3", "websocket-client":"1.0.0", "msgpack":"1.0.2",
            "ppi-client":"1.3.0", "signalrcoreppi":"0.9.2", "requests-toolbelt":"1.0.0"}
        return actual, expected, versions

    def test_qualified_vectors_and_versions_keep_scope(self):
        actual, expected, versions = self.qualified()
        for archival in (False, True):
            with self.subTest(archive=archival), patch.object(benchmark.importlib.metadata, "version", side_effect=versions.__getitem__) as lookup:
                self.assertEqual(benchmark.verify_semantics(actual, expected, archive_sdk=archival), 0)
                observed = {call.args[0] for call in lookup.call_args_list}
                self.assertEqual(observed, set(versions) if archival else set(versions) - {"ppi-client","signalrcoreppi","requests-toolbelt"})

    def test_mismatched_vectors_are_blocked(self):
        mutations = (
            lambda a: a.update(python="3.11.0"),
            lambda a: a.update(msgpack_backend="wrong"),
            lambda a: a["vector"].update(finance=["mismatch"]),
            lambda a: a.update(native_digest_domain="wrong"),
            lambda a: a["vector"].update(native=[]),
            lambda a: a.update(native_sha256="0"*64),
            lambda a: a["vector"].update(broker_wire="mismatch"),
            lambda a: a["vector"].update(aiops_labels=[-1]),
            lambda a: a["vector"].update(technical_flags=["DOWN"]),
            lambda a: a["vector"].update(numeric_values=[1.0]),
            lambda a: a["vector"].update(numeric_values=[1.0, 3.0]),
        )
        for i, mutate in enumerate(mutations):
            actual, expected, versions = self.qualified()
            mutate(actual)
            with self.subTest(mutation=i), patch.object(benchmark.importlib.metadata, "version", side_effect=versions.__getitem__):
                with self.assertRaises(AssertionError):
                    benchmark.verify_semantics(actual, expected)

    def test_invalid_distribution_pin_is_blocked(self):
        actual, expected, versions = self.qualified()
        versions["msgpack"] = "0.0.0"
        with patch.object(benchmark.importlib.metadata, "version", side_effect=versions.__getitem__):
            with self.assertRaises(AssertionError):
                benchmark.verify_semantics(actual, expected)

    def test_exact_repeat_loop_executes_all_100_fixture_calculations(self):
        # Execute only the actual timed loop AST with a harmless synthetic
        # callback. No provider, package install, finance engine or workload.
        body = ast.parse(inspect.getsource(benchmark.exercise)).body[0].body
        loop = next(n for n in body if isinstance(n, ast.For) and isinstance(n.iter, ast.Call)
                    and n.iter.args and ast.literal_eval(n.iter.args[0]) == 5)
        for optimize in (0, 1, 2):
            with self.subTest(optimize=optimize):
                calls = []
                def calc():
                    calls.append(True)
                    return {"fixture": 1}
                ns = dict(vars(benchmark), calc=calc, first={"fixture": 1}, wall=[], cpu=[])
                exec(compile(ast.Module(body=[loop], type_ignores=[]), "exact-timed-loop", "exec", optimize=optimize), ns)
                self.assertEqual(len(calls), 100)
                self.assertEqual(len(ns["wall"]), 5)
                self.assertEqual(len(ns["cpu"]), 5)

    def test_currency_mismatch_is_actually_exercised_before_receipt(self):
        calls = []
        class FakeError(Exception):
            pass
        class FakeReader:
            @staticmethod
            def _quote_depth(*args):
                raise AssertionError("not used by this deliberately fake parser")
            @staticmethod
            def _quote(fixture, *identity):
                quote = fixture.read_market_data("quote", *identity)
                calls.append(quote["symbol"])
                if quote["symbol"] == "OTHER":
                    raise FakeError("IOL_REST_QUOTE_IDENTITY_UNVERIFIED")
                fixture.read_market_data("depth", *identity)
                # Simulate a parser that wrongly retains depth when the
                # currency is mismatched; the parity checker must catch it.
                return {"last": 101.0, "variation_pct": 1.5, "cash_volume": 30000,
                        "provider_observed_at": "2026-11-24T13:00:00+00:00", "currency": "ARS",
                        "provider_book_at": "2026-11-24T13:00:00+00:00", "bid": 100.9,
                        "bid_size": 20, "ask": 101.1, "ask_size": 15}
        module=types.ModuleType("iol_rest_readonly_rc6")
        module.IOLRestReadOnly, module.IOLRestError = FakeReader, FakeError
        with patch.dict(sys.modules, {module.__name__: module}):
            with self.assertRaises(AssertionError):
                benchmark.iol_native_vector()
        self.assertEqual(calls, ["GGAL", "GGAL"])


if __name__ == "__main__":
    unittest.main()
