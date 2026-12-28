"""Tests for scripts/load_test.py (offline, in-memory, no credits).

The sequential (workers=1) run must pass every check. The concurrent
run asserts report consistency and the invariants that must hold under
any interleaving (charged-once, cap never exceeded, sequential
isolation); it deliberately does not assert the strict concurrent
checks pass, because those are the load gate itself -- see
docs/LOAD-TESTING.md for the current status.
"""
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "load_test", ROOT / "scripts" / "load_test.py")
load_test = importlib.util.module_from_spec(_spec)
sys.modules["load_test"] = load_test  # dataclasses resolve via sys.modules
_spec.loader.exec_module(load_test)

SMALL = dict(tenants=3, sessions_per_tenant=2, ops_per_tenant=12,
             duplicate_attempts=6, cap_tenants=1, cap_attempts=6)


def check_map(report):
    return {c["name"]: c["passed"] for c in report["checks"]}


class PercentileTests(unittest.TestCase):
    def test_nearest_rank(self):
        values = [float(i) for i in range(1, 101)]
        self.assertEqual(load_test.percentile(values, 50), 50.0)
        self.assertEqual(load_test.percentile(values, 95), 95.0)
        self.assertEqual(load_test.percentile(values, 100), 100.0)
        self.assertEqual(load_test.percentile([], 95), 0.0)
        with self.assertRaises(ValueError):
            load_test.percentile(values, 0)

    def test_latency_stats(self):
        stats = load_test.latency_stats([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["p50"], 2.0)
        self.assertLessEqual(stats["p50"], stats["p95"])
        self.assertEqual(load_test.latency_stats([])["count"], 0)


class ConfigValidationTests(unittest.TestCase):
    def test_defaults_are_small_and_valid(self):
        config = load_test.LoadConfig()
        config.validate()
        self.assertLessEqual(config.tenants * config.ops_per_tenant, 200)

    def test_bounds_rejected(self):
        for kwargs in ({"tenants": 1}, {"tenants": 129}, {"workers": 0},
                       {"workers": 65}, {"ops_per_tenant": 501},
                       {"duplicate_attempts": 1}, {"cap_minutes": 11.0},
                       {"minutes_per_event": 0.001},
                       {"max_error_rate": 1.5},
                       {"tenants": 128, "ops_per_tenant": 500}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                load_test.LoadConfig(**kwargs).validate()

    def test_planned_minutes_must_fit_trial_cap(self):
        with self.assertRaises(ValueError):
            load_test.LoadConfig(
                ops_per_tenant=500, minutes_per_event=1.0).validate()


class SequentialBaselineTests(unittest.TestCase):
    def test_workers_one_passes_every_check(self):
        report = load_test.run_load_test(
            load_test.LoadConfig(workers=1, **SMALL))
        self.assertTrue(report["passed"], report["checks"])
        self.assertTrue(report["offline"])
        self.assertEqual(report["provider_credits_used"], 0)
        load = report["phases"]["load"]
        self.assertEqual(load["ops"], 36)
        self.assertEqual(load["errors"], 0)
        self.assertEqual(load["error_rate"], 0.0)
        self.assertLessEqual(load["latency_ms"]["p50"],
                             load["latency_ms"]["p95"])
        self.assertEqual(set(load["per_op_latency_ms"]),
                         set(load_test.OPS))
        self.assertEqual(report["phases"]["isolation"]["ops"], 15)
        self.assertEqual(report["phases"]["isolation"]["violations"], 0)
        for detail in report["phases"]["duplicates"]["per_tenant"]:
            self.assertEqual(detail["created_201"], 1)
            self.assertEqual(detail["deduplicated_200"], 5)
            self.assertEqual(detail["charged_minutes"], 0.25)
        cap = report["phases"]["cap"]["per_tenant"][0]
        self.assertEqual(cap["successes_201"], 3)  # 3 x 3min of 10min cap
        self.assertEqual(cap["rejected_402"], 3)
        self.assertEqual(cap["final_used_minutes"], 10.0)
        self.assertEqual(cap["over_cap_status"], 402)
        self.assertFalse(cap["dispatch_allowed"])
        for entry in report["metering"]:
            self.assertEqual(entry["actual_minutes"],
                             entry["expected_minutes"])

    def test_same_seed_same_workload(self):
        first = load_test.run_load_test(
            load_test.LoadConfig(workers=1, **SMALL))
        second = load_test.run_load_test(
            load_test.LoadConfig(workers=1, **SMALL))
        for phase in ("load", "isolation", "duplicates", "cap"):
            self.assertEqual(first["phases"][phase]["status_counts"],
                             second["phases"][phase]["status_counts"])
        self.assertEqual(first["metering"], second["metering"])
        self.assertEqual(check_map(first), check_map(second))


class ConcurrentRunTests(unittest.TestCase):
    def test_report_consistency_and_hard_invariants(self):
        report = load_test.run_load_test(load_test.LoadConfig(
            tenants=4, sessions_per_tenant=2, ops_per_tenant=12, workers=4,
            duplicate_attempts=8, cap_tenants=1, cap_attempts=8))
        json.dumps(report)  # report must stay JSON-serializable
        load = report["phases"]["load"]
        self.assertEqual(load["ops"], 48)
        self.assertEqual(sum(load["status_counts"].values()), 48)
        self.assertAlmostEqual(load["error_rate"],
                               load["errors"] / load["ops"], places=6)
        self.assertEqual(report["phases"]["isolation"]["ops"], 20)
        checks = check_map(report)
        self.assertEqual(report["passed"], all(checks.values()))
        # Invariants that must hold under any interleaving, verified
        # sequentially after the concurrent phases.
        self.assertTrue(checks["duplicate_charged_once"], report["checks"])
        self.assertTrue(checks["cap_never_exceeded"], report["checks"])
        self.assertTrue(checks["cap_sequential_fill"], report["checks"])
        self.assertTrue(checks["sequential_isolation_and_config"],
                        report["checks"])
        for detail in report["phases"]["duplicates"]["per_tenant"]:
            self.assertLessEqual(detail["created_201"], 1)
            self.assertEqual(detail["charged_minutes"], 0.25)


class CliTests(unittest.TestCase):
    def test_cli_json_sequential_exit_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = load_test.main([
                "--workers", "1", "--tenants", "2", "--ops-per-tenant", "6",
                "--duplicate-attempts", "4", "--cap-tenants", "1",
                "--cap-attempts", "4", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["passed"])
        self.assertEqual(report["phases"]["load"]["ops"], 12)

    def test_cli_invalid_config_exit_two(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                load_test.main(["--tenants", "1"])
        self.assertEqual(ctx.exception.code, 2)

    def test_cli_threshold_failure_exit_one(self):
        # An impossible p95 budget must fail the gate, not pass silently.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = load_test.main([
                "--workers", "1", "--tenants", "2", "--ops-per-tenant", "6",
                "--duplicate-attempts", "4", "--cap-tenants", "1",
                "--cap-attempts", "4", "--max-p95-ms", "0.000001"])
        self.assertEqual(code, 1)
        self.assertIn("FAIL  load_p95_ms", out.getvalue())


if __name__ == "__main__":
    unittest.main()
