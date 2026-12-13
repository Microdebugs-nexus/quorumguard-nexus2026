"""Tests for the deterministic QUORUMGUARD warehouse simulator."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from engine import Engine
from simulator import SCENARIOS, Simulator, aggregate, decay_demo, run_all, run_scenario


class SimulatorTests(unittest.TestCase):
    def test_same_seed_reproduces_same_metrics(self):
        first = run_scenario("normal", seed=23, minutes=600)
        second = run_scenario("normal", seed=23, minutes=600)
        self.assertEqual(first, second)

    def test_different_seeds_can_change_event_stream(self):
        first = run_scenario("stress", seed=1, minutes=600)
        second = run_scenario("stress", seed=2, minutes=600)
        self.assertNotEqual(first["events"], second["events"])

    def test_invalid_scenario_is_rejected(self):
        with self.assertRaises(ValueError):
            Simulator(Engine(), "unknown", seed=1)

    def test_negative_time_step_is_rejected(self):
        simulator = Simulator(Engine(), "normal", seed=1)
        with self.assertRaises(ValueError):
            simulator.step(-1)

    def test_manual_anomaly_injection_records_event(self):
        engine = Engine()
        simulator = Simulator(engine, "normal", seed=4)
        key = next(iter(engine.inv))
        event = simulator.inject_anomaly(key, "barcode_mismatch")
        self.assertEqual(event["type"], "barcode_mismatch")
        self.assertEqual(len(engine.events), 1)

    def test_unknown_inventory_key_is_rejected(self):
        simulator = Simulator(Engine(), "normal", seed=1)
        with self.assertRaises(KeyError):
            simulator.inject_anomaly("NOT-A-REAL-KEY", "pick_failure")

    def test_zero_minutes_produces_no_events(self):
        result = run_scenario("normal", seed=10, minutes=0)
        self.assertEqual(result["events"], 0)
        self.assertEqual(result["alerts"], 0)

    def test_metrics_are_in_valid_ranges(self):
        result = run_scenario("stress", seed=5, minutes=720)
        for metric in ("precision", "recall", "f1"):
            self.assertGreaterEqual(result[metric], 0.0)
            self.assertLessEqual(result[metric], 1.0)
        self.assertEqual(result["faulty"], result["tp"] + result["fn"])

    def test_aggregate_handles_empty_latency_values(self):
        rows = [
            {"events": 4, "latency": None},
            {"events": 8, "latency": None},
        ]
        summary = aggregate(rows)
        self.assertEqual(summary["events"], 6)
        self.assertIsNone(summary["latency"])

    def test_decay_demo_distinguishes_clustered_and_spread_signals(self):
        demo = decay_demo()
        self.assertTrue(demo["clustered (10 min apart)"]["audit_raised"])
        self.assertFalse(demo["isolated (6 h apart)"]["audit_raised"])

    def test_run_all_reports_synthetic_data_and_three_scenarios(self):
        report = run_all(seeds=(1, 2))
        self.assertIn("Synthetic data only", report["simulation_note"])
        self.assertEqual(set(report["scenarios"]), set(SCENARIOS))
        self.assertEqual(report["seed_count"], 2)
        self.assertEqual(len(report["sweep"]), 5)


if __name__ == "__main__":
    unittest.main()
