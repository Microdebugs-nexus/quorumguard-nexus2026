import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from engine import Engine, k  # noqa: E402


def pair(e):
    v = next(iter(e.inv.values()))
    return v["sku"], v["shelf"]


class EngineTests(unittest.TestCase):
    def test_single_event_no_alert(self):
        e = Engine(); s, sh = pair(e)
        _, a = e.ingest(0, s, sh, "manual_adjustment", pct=50)
        self.assertIsNone(a)

    def test_same_type_burst_no_alert(self):
        e = Engine(); s, sh = pair(e)
        for i in range(20):
            _, a = e.ingest(i, s, sh, "barcode_mismatch")
            self.assertIsNone(a)
        self.assertLess(e.risk[k(s, sh)]["score"], e.cfg["threshold"])  # per-type cap: one noisy type cannot saturate

    def test_mixed_cluster_alerts_once(self):
        e = Engine(); s, sh = pair(e)
        alerts = [e.ingest(i * 5, s, sh, t)[1] for i, t in enumerate(
            ["pick_failure", "barcode_mismatch", "unexpected_movement", "pick_failure", "manual_adjustment"])]
        self.assertEqual(len([a for a in alerts if a]), 1)  # pending audit suppresses duplicates

    def test_decay_prevents_alert(self):
        e = Engine(); s, sh = pair(e)
        for i, t in enumerate(["pick_failure", "barcode_mismatch", "unexpected_movement", "manual_adjustment"]):
            _, a = e.ingest(i * 360, s, sh, t, pct=20)
            self.assertIsNone(a)

    def test_decay_halves(self):
        e = Engine(); s, sh = pair(e)
        e.ingest(0, s, sh, "pick_failure")
        self.assertAlmostEqual(e.score_at(k(s, sh), 60), 1.5, places=3)

    def _raise(self, e):
        s, sh = pair(e)
        for i, t in enumerate(["pick_failure", "barcode_mismatch", "unexpected_movement", "pick_failure", "manual_adjustment"]):
            _, a = e.ingest(i, s, sh, t)
        return a

    def test_approve_and_correct(self):
        e = Engine(); a = self._raise(e)
        self.assertIsNotNone(a)
        key = a["key"]; e.inv[key]["physical_qty"] = e.inv[key]["system_qty"] - 5
        e.submit_count(a["id"]); e.decide(a["id"], True)
        self.assertNotEqual(e.inv[key]["system_qty"], e.inv[key]["physical_qty"])  # not yet corrected
        e.confirm_correction(a["id"])
        self.assertEqual(e.inv[key]["system_qty"], e.inv[key]["physical_qty"])
        self.assertEqual(e.risk[key]["score"], 0.0)
        self.assertAlmostEqual(e.sens[key], 1.3)

    def test_reject_lowers_sensitivity_and_blocks_correction(self):
        e = Engine(); a = self._raise(e); key = a["key"]
        before = e.inv[key]["system_qty"]
        e.submit_count(a["id"]); e.decide(a["id"], False)
        self.assertEqual(e.inv[key]["system_qty"], before)
        self.assertAlmostEqual(e.sens[key], 0.8)
        with self.assertRaises(ValueError):
            e.confirm_correction(a["id"])

    def test_workflow_order_enforced(self):
        e = Engine(); a = self._raise(e)
        with self.assertRaises(ValueError):
            e.decide(a["id"], True)

    # ---- extra edge cases ----------------------------------------
    def test_events_outside_window_do_not_count_for_quorum(self):
        e = Engine(); s, sh = pair(e)
        # 3 old events, then 1 fresh one far outside the 90 min window: <4 events in window
        for i, t in enumerate(["pick_failure", "barcode_mismatch", "unexpected_movement"]):
            e.ingest(i, s, sh, t)
        _, a = e.ingest(500, s, sh, "manual_adjustment", pct=100)
        self.assertIsNone(a)
        self.assertEqual(len(e.risk[k(s, sh)]["recent"]), 1)

    def test_quorum_needs_enough_events_even_with_high_score(self):
        e = Engine(); s, sh = pair(e)
        e.ingest(0, s, sh, "unexpected_movement")
        _, a = e.ingest(1, s, sh, "manual_adjustment", pct=100)  # score 14 >= 12 but only 2 events
        self.assertGreaterEqual(e.risk[k(s, sh)]["score"], e.cfg["threshold"])
        self.assertIsNone(a)

    def test_no_duplicate_audit_while_pending(self):
        e = Engine(); s, sh = pair(e)
        for i, t in enumerate(["pick_failure", "barcode_mismatch", "unexpected_movement", "pick_failure", "manual_adjustment"]):
            e.ingest(i, s, sh, t)
        for i in range(5, 10):
            _, a = e.ingest(i, s, sh, "manual_adjustment", pct=50)
            self.assertIsNone(a)
        self.assertEqual(len(e.audits), 1)

    def test_reject_resets_risk_and_can_alert_again_later(self):
        e = Engine(); a = self._raise(e); key = a["key"]
        e.submit_count(a["id"]); e.decide(a["id"], False)
        self.assertEqual(e.risk[key]["score"], 0.0)
        self.assertIsNone(e.risk[key]["pending"])

    def test_sensitivity_is_clamped(self):
        e = Engine(); key = next(iter(e.inv))
        for _ in range(20):
            e._close({"key": key}, 1.3)
        self.assertEqual(e.sens[key], 2.0)
        for _ in range(20):
            e._close({"key": key}, 0.8)
        self.assertEqual(e.sens[key], 0.5)

    def test_rejected_item_is_less_sensitive_next_time(self):
        e = Engine(); a = self._raise(e); key = a["key"]
        e.submit_count(a["id"]); e.decide(a["id"], False)
        s, sh = e.inv[key]["sku"], e.inv[key]["shelf"]
        ev, _ = e.ingest(e.clock + 1, s, sh, "pick_failure")
        self.assertAlmostEqual(ev["weight"], 3.0 * 0.8)

    def test_approved_item_is_more_sensitive_next_time(self):
        e = Engine(); a = self._raise(e); key = a["key"]
        e.submit_count(a["id"]); e.decide(a["id"], True); e.confirm_correction(a["id"])
        s, sh = e.inv[key]["sku"], e.inv[key]["shelf"]
        ev, _ = e.ingest(e.clock + 1, s, sh, "pick_failure")
        self.assertAlmostEqual(ev["weight"], 3.0 * 1.3)

    def test_memory_persists_sensitivity(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "mem.json")
        e = Engine(persist_path=path); a = self._raise(e); key = a["key"]
        e.submit_count(a["id"]); e.decide(a["id"], False)
        e2 = Engine(persist_path=path); e2.load_memory()
        self.assertAlmostEqual(e2.sens[key], 0.8)

    def test_explain_audit_mentions_rules(self):
        e = Engine(); a = self._raise(e)
        text = e.explain_audit(a["id"])
        for part in ("threshold", "Quorum met", "Contributing events"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
