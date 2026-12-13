"""Deterministic warehouse scenarios for testing QUORUMGUARD.

All quantities and events in this module are synthetic.  A seed controls every
random choice, so the same scenario can be replayed during development and review.
"""
from __future__ import annotations

import math
import random
from typing import Iterable, Optional

from engine import Engine, WEIGHTS

EVENT_TYPES = tuple(WEIGHTS)
EVENT_SOURCES = ("picker", "scanner", "wms_user")

# Rates are expected events per simulated minute.  Faults are planted in the
# simulator's ground truth; they are not inferred from the engine's alerts.
SCENARIOS = {
    "normal": {
        "background_rate": 0.03,
        "faulty_pairs": 1,
        "fault_interval": 30,
        "scanner_burst_rate": 0,
        "description": "Mostly stable operation with occasional harmless noise.",
    },
    "stress": {
        "background_rate": 0.15,
        "faulty_pairs": 3,
        "fault_interval": 20,
        "scanner_burst_rate": 5,
        "description": "More frequent discrepancies and a short scanner-glitch burst.",
    },
    "exception": {
        "background_rate": 0.05,
        "faulty_pairs": 2,
        "fault_interval": 8,
        "scanner_burst_rate": 10,
        "description": "A sudden multi-shelf disruption with recurring stock errors.",
    },
}


def poisson(rng: random.Random, rate: float) -> int:
    """Draw a Poisson event count without using global random state."""
    if rate < 0:
        raise ValueError("rate cannot be negative")
    if rate == 0:
        return 0

    # Knuth's method is suitable for the small per-minute rates used here.
    limit = math.exp(-rate)
    product = 1.0
    count = 0
    while product > limit:
        count += 1
        product *= rng.random()
    return count - 1


def _average(rows: list[dict], field: str) -> Optional[float]:
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values) / len(values) if values else None


def _standard_deviation(rows: list[dict], field: str) -> Optional[float]:
    values = [row[field] for row in rows if row.get(field) is not None]
    if not values:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))


class Simulator:
    """Generate operational events and controlled discrepancies for one run."""

    def __init__(self, engine: Engine, scenario: str = "normal", seed: int = 1):
        if scenario not in SCENARIOS:
            choices = ", ".join(SCENARIOS)
            raise ValueError(f"unknown scenario {scenario!r}; choose from: {choices}")
        if not engine.inv:
            raise ValueError("the engine inventory is empty")

        self.engine = engine
        # Keep the short attribute name for compatibility with the existing app.
        self.e = engine
        self.scenario = scenario
        self.config = SCENARIOS[scenario]
        self.cfg = self.config
        self.seed = seed
        self.rng = random.Random(seed)
        self.keys = list(engine.inv)
        self.time = engine.clock
        self.t = self.time
        self.faults: dict[str, dict] = {}
        self.faulty = self.faults
        self.event_counts = {event_type: 0 for event_type in EVENT_TYPES}
        self.background_events = 0
        self.burst_events = 0

        candidates = self.keys[:]
        self.rng.shuffle(candidates)
        selected = candidates[: self.config["faulty_pairs"]]

        for index, key in enumerate(selected):
            inventory_row = engine.inv[key]
            missing_units = self.rng.randint(3, 9)
            inventory_row["physical_qty"] = max(
                0, inventory_row["system_qty"] - missing_units
            )
            starts_at = 120 + index * 180
            self.faults[key] = {
                "start": starts_at,
                "next_event": starts_at,
                "first_event": None,
                "detected_at": None,
                "initial_variance": inventory_row["physical_qty"]
                - inventory_row["system_qty"],
                "resolved": False,
            }

        # A short-lived scanner fault is deliberately placed in zone B.
        self.burst_zone = "B"
        self.burst_window = (480, 510) if scenario == "stress" else (
            (360, 420) if scenario == "exception" else (0, 0)
        )

    def _record_event(self, key: str, event_type: str, source: str,
                      adjustment_pct: float = 0.0, origin: str = "background") -> dict:
        inventory_row = self.e.inv[key]
        event, audit = self.e.ingest(
            self.time,
            inventory_row["sku"],
            inventory_row["shelf"],
            event_type,
            source,
            adjustment_pct,
        )
        self.event_counts[event_type] += 1
        if origin == "background":
            self.background_events += 1
        elif origin == "scanner_glitch":
            self.burst_events += 1

        fault = self.faults.get(key)
        if audit is not None and fault and fault["detected_at"] is None:
            fault["detected_at"] = self.time
        return event

    def inject_anomaly(self, key: str, event_type: str, source: str = "scanner",
                       adjustment_pct: float = 0.0) -> dict:
        """Inject one explicit event, useful for demos and focused tests."""
        if key not in self.e.inv:
            raise KeyError(key)
        if event_type not in WEIGHTS:
            raise ValueError(f"unsupported event type: {event_type}")
        return self._record_event(key, event_type, source, adjustment_pct, "manual")

    def _emit_background_noise(self) -> None:
        count = poisson(self.rng, self.config["background_rate"])
        for _ in range(count):
            key = self.rng.choice(self.keys)
            event_type = self.rng.choice(EVENT_TYPES)
            pct = self.rng.uniform(2, 20) if event_type == "manual_adjustment" else 0
            self._record_event(
                key, event_type, self.rng.choice(EVENT_SOURCES), pct, "background"
            )

    def _emit_fault_signals(self) -> None:
        for key, fault in self.faults.items():
            inventory_row = self.e.inv[key]
            if fault["resolved"] or self.time < fault["next_event"]:
                continue
            if inventory_row["physical_qty"] == inventory_row["system_qty"]:
                fault["resolved"] = True
                continue

            # Schedule the next signal from the current time.  The fractional
            # interval is retained so the random stream does not bunch at minutes.
            interval = max(
                1.0,
                self.rng.expovariate(1.0 / self.config["fault_interval"]),
            )
            fault["next_event"] = self.time + interval
            event_type = self.rng.choice(EVENT_TYPES)
            if fault["first_event"] is None:
                fault["first_event"] = self.time
            pct = self.rng.uniform(5, 30) if event_type == "manual_adjustment" else 0
            self._record_event(key, event_type, self.rng.choice(EVENT_SOURCES), pct, "fault")

    def _emit_scanner_glitch(self) -> None:
        start, end = self.burst_window
        if not (start <= self.time < end) or not self.config["scanner_burst_rate"]:
            return
        affected = [
            key for key in self.keys
            if self.e.inv[key]["shelf"].startswith(self.burst_zone)
        ]
        if not affected:
            return
        for _ in range(poisson(self.rng, self.config["scanner_burst_rate"])):
            self._record_event(
                self.rng.choice(affected), "barcode_mismatch", "scanner", origin="scanner_glitch"
            )

    def step(self, minutes: int = 1) -> None:
        """Advance the simulated warehouse clock by a whole number of minutes."""
        if not isinstance(minutes, int) or minutes < 0:
            raise ValueError("minutes must be a non-negative integer")
        for _ in range(minutes):
            self.time += 1
            self.t = self.time
            self.e.advance(self.time)
            self._emit_background_noise()
            self._emit_fault_signals()
            self._emit_scanner_glitch()

    def ground_truth(self) -> dict:
        """Return a copy of the planted fault labels and detection timestamps."""
        return {
            key: dict(details)
            for key, details in self.faults.items()
        }


def auto_supervise(engine: Engine) -> None:
    """Simulate a supervisor counting stock before approving any correction."""
    for audit in list(engine.audits):
        if audit["status"] == "pending":
            engine.submit_count(audit["id"])
        if audit["status"] == "counted":
            engine.decide(audit["id"], approve=(audit["variance"] != 0))
        if audit["status"] == "approved":
            engine.confirm_correction(audit["id"])


def run_scenario(scenario: str, seed: int = 1, cfg: Optional[dict] = None,
                 minutes: int = 1440, supervise: bool = True) -> dict:
    """Run one synthetic shift and return metrics against planted ground truth."""
    if not isinstance(minutes, int) or minutes < 0:
        raise ValueError("minutes must be a non-negative integer")

    engine = Engine(cfg=cfg)
    simulator = Simulator(engine, scenario, seed)
    for _ in range(minutes):
        simulator.step()
        if supervise:
            auto_supervise(engine)

    faulty_keys = set(simulator.faults)
    alerted_keys = {alert["key"] for alert in engine.alerts}
    true_positive_keys = alerted_keys & faulty_keys
    false_positive_alerts = sum(
        1 for alert in engine.alerts if alert["key"] not in faulty_keys
    )
    false_negative_count = len(faulty_keys - true_positive_keys)

    latencies = []
    for fault in simulator.faults.values():
        first = fault["first_event"]
        detected = fault["detected_at"]
        if first is not None and detected is not None:
            latencies.append(detected - first)

    true_positives = len(true_positive_keys)
    precision = true_positives / len(engine.alerts) if engine.alerts else 1.0
    recall = true_positives / len(faulty_keys) if faulty_keys else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if precision + recall else 0.0

    return {
        "scenario": scenario,
        "seed": seed,
        "minutes": minutes,
        "events": len(engine.events),
        "alerts": len(engine.alerts),
        "faulty": len(faulty_keys),
        "tp": true_positives,
        "fp": false_positive_alerts,
        "fn": false_negative_count,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "latency": sum(latencies) / len(latencies) if latencies else None,
        "corrected": sum(audit["status"] == "corrected" for audit in engine.audits),
        "rejected": sum(audit["status"] == "rejected" for audit in engine.audits),
        "background_events": simulator.background_events,
        "scanner_glitch_events": simulator.burst_events,
        "event_types": dict(simulator.event_counts),
    }


def aggregate(rows: list[dict]) -> dict:
    """Summarise repeated runs; keep the original dashboard fields available."""
    fields = (
        "events", "alerts", "faulty", "tp", "fp", "fn", "precision",
        "recall", "f1", "latency", "corrected", "rejected",
        "background_events", "scanner_glitch_events",
    )
    summary = {"runs": len(rows)}
    for field in fields:
        summary[field] = _average(rows, field)
        summary[field + "_stddev"] = _standard_deviation(rows, field)
    return summary


def decay_demo() -> dict:
    """Compare the same four signal types when clustered and when widely spaced."""
    results = {}
    event_types = (
        "pick_failure",
        "barcode_mismatch",
        "unexpected_movement",
        "manual_adjustment",
    )
    for label, gap in (
        ("clustered (10 min apart)", 10),
        ("isolated (6 h apart)", 360),
    ):
        engine = Engine()
        first_item = next(iter(engine.inv.values()))
        sku, shelf = first_item["sku"], first_item["shelf"]
        peak_score = 0.0
        audit_raised = False
        for index, event_type in enumerate(event_types):
            _, audit = engine.ingest(
                index * gap, sku, shelf, event_type, pct=20
            )
            key = f"{sku}|{shelf}"
            peak_score = max(peak_score, engine.risk[key]["score"])
            audit_raised = audit_raised or audit is not None
        results[label] = {
            "peak_score": round(peak_score, 2),
            "audit_raised": audit_raised,
        }
    return results


def run_all(seeds: Iterable[int] = range(1, 11)) -> dict:
    """Run repeatable scenario benchmarks and a small threshold sensitivity sweep."""
    seed_list = tuple(seeds)
    if not seed_list:
        raise ValueError("at least one seed is required")

    output = {
        "simulation_note": (
            "Synthetic data only. Results describe this simulator configuration, "
            "not measured performance in a real warehouse."
        ),
        "seed_count": len(seed_list),
        "scenarios": {},
        "sweep": [],
        "decay_demo": decay_demo(),
    }

    # A threshold-only comparison keeps the score threshold but removes the
    # multi-event and multi-type quorum requirements.
    threshold_only = {"quorum_events": 1, "quorum_types": 1}
    for scenario in SCENARIOS:
        proposed_runs = [run_scenario(scenario, seed) for seed in seed_list]
        threshold_runs = [
            run_scenario(scenario, seed, cfg=threshold_only) for seed in seed_list
        ]
        summary = aggregate(proposed_runs)
        summary["threshold_only_alerts"] = _average(threshold_runs, "alerts")
        summary["threshold_only_precision"] = _average(threshold_runs, "precision")
        summary["single_event_alert_opportunities"] = summary["events"]
        summary["reduction_vs_single_event"] = (
            1 - summary["alerts"] / summary["events"]
            if summary["events"] else 0.0
        )
        output["scenarios"][scenario] = summary

    for threshold in (8, 10, 12, 14, 16):
        runs = [
            run_scenario("stress", seed, cfg={"threshold": threshold})
            for seed in seed_list
        ]
        summary = aggregate(runs)
        output["sweep"].append({
            "threshold": threshold,
            "alerts": summary["alerts"],
            "precision": summary["precision"],
            "recall": summary["recall"],
            "f1": summary["f1"],
        })

    return output


if __name__ == "__main__":
    import json

    print(json.dumps(run_all(), indent=2))
