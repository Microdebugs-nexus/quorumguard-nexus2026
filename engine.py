"""QUORUMGUARD scoring engine: weights + exponential decay + quorum rule,
audit workflow and Digital Quorum Memory. Pure stdlib, simulated clock (minutes).

How a score and an alert happen (the rules, in order):
  1. WEIGHT   Each event has a base weight (WEIGHTS). manual_adjustment scales up with the
              adjustment size (pct), capped at 2x. The weight is multiplied by the item's
              learned sensitivity (Digital Quorum Memory).
  2. DECAY    Every contribution halves each `half_life` minutes: v * exp(-lam * age),
              lam = ln2 / half_life. Old noise fades on its own.
  3. CAP      Per event type, the decayed contribution is capped at `type_cap_mult` x its base
              weight, so a burst of one noisy event type cannot reach the threshold alone.
  4. SCORE    Item score = sum of the per-type contributions.
  5. QUORUM   An audit is raised only if ALL hold: score >= threshold, at least
              `quorum_events` events inside the last `window` minutes, and at least
              `quorum_types` distinct event types among them. Isolated noise fails this.
  6. AUDIT    One pending audit per item (no duplicates). Flow: pending -> counted ->
              approved -> corrected, or counted -> rejected.
  7. MEMORY   Corrected (real problem): sensitivity x SENS_UP. Rejected (false alarm):
              sensitivity x SENS_DOWN. Always clamped to [SENS_MIN, SENS_MAX]. Either way
              the item's risk resets to zero.
Use Engine.explain_audit(id) to get a plain-language breakdown of why an audit fired.
"""
import json
import math
import os
import random

DEFAULT_CFG = {
    "half_life": 60.0,      # minutes for a risk contribution to halve
    "threshold": 12.0,      # score needed to raise an audit
    "quorum_events": 4,     # min distinct events inside the window
    "quorum_types": 2,      # min distinct event types inside the window
    "window": 90.0,         # minutes of event history counted for the quorum
    "elevated_ratio": 0.5,  # score/threshold above which a shelf shows "elevated"
    "type_cap_mult": 2.0,   # one event type can contribute at most this x its weight (no saturation)
}

WEIGHTS = {
    "pick_failure": 3.0,
    "barcode_mismatch": 2.0,
    "unexpected_movement": 4.0,
    "manual_adjustment": 5.0,
}

SENS_UP, SENS_DOWN, SENS_MAX, SENS_MIN = 1.3, 0.8, 2.0, 0.5

ZONES = {"A": "Ambient", "B": "Bulk", "C": "Fast-pick", "D": "Cold"}
SHELVES = ["A1", "A2", "B1", "B2", "C1", "C2", "D1", "D2"]
ITEMS = [
    "Bolt M8", "Nut M8", "Washer 8mm", "Cable 2m", "USB hub", "LED bulb", "Battery AA",
    "Battery AAA", "Duct tape", "Zip ties", "Gloves L", "Gloves M", "Safety goggles",
    "Pallet wrap", "Box 30cm", "Box 50cm", "Label roll", "Marker pen", "Toner black",
    "Toner cyan", "Paper A4", "Paper A3", "Coffee 1kg", "Tea 500g", "Milk UHT 1L",
    "Yogurt 4pk", "Cheese block", "Butter 250g", "Juice 1L", "Frozen peas", "Ice cream",
    "Pasta 1kg", "Rice 5kg", "Flour 2kg", "Sugar 1kg", "Salt 500g", "Olive oil 1L",
    "Soap bar", "Shampoo", "Towel roll",
]


def make_inventory(seed=7):
    rng = random.Random(seed)
    rows = []
    for i, name in enumerate(ITEMS):
        sku = f"SKU-{1001 + i}"
        shelf = SHELVES[i % len(SHELVES)]
        rows.append((sku, name, shelf, rng.randint(30, 400)))
    for i in range(8):  # a few SKUs are stocked on a second shelf
        base = rows[i * 5]
        alt = SHELVES[(SHELVES.index(base[2]) + 3) % len(SHELVES)]
        rows.append((base[0], base[1], alt, rng.randint(20, 200)))
    return rows


def k(sku, shelf):
    return f"{sku}|{shelf}"


class Engine:
    def __init__(self, cfg=None, seed=7, persist_path=None):
        self.cfg = dict(DEFAULT_CFG)
        if cfg:
            self.cfg.update(cfg)
        self.persist_path = persist_path
        self.clock = 0.0
        self.inv = {}        # key -> dict(sku,name,shelf,zone,system_qty,physical_qty)
        self.risk = {}       # key -> dict(score,t,recent[],pending)
        self.sens = {}       # key -> sensitivity multiplier (from memory)
        self.history = {}    # key -> [(t, score)]
        self.events = []
        self.alerts = []
        self.audits = []
        self.memory = []
        self._eid = 0
        for sku, name, shelf, qty in make_inventory(seed):
            key = k(sku, shelf)
            self.inv[key] = dict(sku=sku, name=name, shelf=shelf, zone=ZONES[shelf[0]],
                                 system_qty=qty, physical_qty=qty)
            self.risk[key] = dict(score=0.0, t=0.0, bt={}, recent=[], pending=None)
            self.history[key] = []
            self.sens[key] = 1.0

    # ---- helpers -------------------------------------------------
    @property
    def lam(self):
        return math.log(2) / self.cfg["half_life"]

    def score_at(self, key, t):
        r = self.risk[key]
        return r["score"] * math.exp(-self.lam * max(0.0, t - r["t"]))

    def _mem(self, kind, key, detail):
        entry = {"t": round(self.clock, 1), "kind": kind, "key": key, "detail": detail}
        self.memory.append(entry)
        if self.persist_path and kind != "event":
            try:
                with open(self.persist_path, "w") as f:
                    json.dump({"sens": self.sens, "memory": self.memory[-2000:]}, f)
            except OSError:
                pass

    def load_memory(self):
        if self.persist_path and os.path.exists(self.persist_path):
            try:
                with open(self.persist_path) as f:
                    data = json.load(f)
                for kk, v in data.get("sens", {}).items():
                    if kk in self.sens:
                        self.sens[kk] = v
                self.memory = data.get("memory", [])
            except (OSError, ValueError):
                pass

    # ---- ingest / scoring ---------------------------------------
    def ingest(self, t, sku, shelf, etype, source="scanner", pct=0.0):
        key = k(sku, shelf)
        if key not in self.risk:
            raise KeyError(key)
        self.clock = max(self.clock, t)
        r = self.risk[key]
        f = math.exp(-self.lam * max(0.0, t - r["t"]))
        r["bt"] = {tp: v * f for tp, v in r["bt"].items()}
        r["t"] = t
        w = WEIGHTS[etype]
        if etype == "manual_adjustment":  # bigger adjustments weigh more
            w *= min(2.0, 1.0 + pct / 25.0)
        w *= self.sens[key]
        r["bt"][etype] = min(self.cfg["type_cap_mult"] * WEIGHTS[etype], r["bt"].get(etype, 0.0) + w)
        r["score"] = sum(r["bt"].values())
        self._eid += 1
        ev = {"id": self._eid, "t": round(t, 1), "sku": sku, "shelf": shelf,
              "type": etype, "source": source, "weight": round(w, 2)}
        self.events.append(ev)
        r["recent"] = [e for e in r["recent"] if t - e["t"] <= self.cfg["window"]] + [ev]
        self.history[key].append((round(t, 1), round(r["score"], 2)))
        self._mem("event", key, f"{etype} w={ev['weight']} src={source}")
        return ev, self._maybe_alert(key, t)

    def _quorum(self, key):
        recent = self.risk[key]["recent"]
        return (len(recent) >= self.cfg["quorum_events"]
                and len({e["type"] for e in recent}) >= self.cfg["quorum_types"])

    def _maybe_alert(self, key, t):
        r = self.risk[key]
        if r["pending"] is not None:
            return None
        if r["score"] < self.cfg["threshold"] or not self._quorum(key):
            return None
        inv = self.inv[key]
        audit = {"id": len(self.audits) + 1, "key": key, "sku": inv["sku"], "shelf": inv["shelf"],
                 "name": inv["name"], "created": round(t, 1), "score": round(r["score"], 2),
                 "status": "pending", "system_qty": inv["system_qty"], "counted_qty": None,
                 "variance": None, "events": [dict(e) for e in r["recent"]]}
        self.audits.append(audit)
        r["pending"] = audit["id"]
        self.alerts.append({"t": round(t, 1), "key": key, "sku": inv["sku"], "shelf": inv["shelf"],
                            "score": audit["score"], "audit_id": audit["id"]})
        self._mem("alert", key, f"audit #{audit['id']} raised, score {audit['score']}")
        return audit

    def advance(self, t):
        self.clock = max(self.clock, t)

    def explain_audit(self, aid):
        """Plain-language, auditable breakdown of why audit `aid` was raised."""
        a = self._audit(aid)
        c = self.cfg
        events = a["events"]
        types = sorted({e["type"] for e in events})
        lines = [
            f"Audit #{a['id']} on {a['name']} ({a['sku']}, shelf {a['shelf']}) raised at t={a['created']} min.",
            f"Score {a['score']} >= threshold {c['threshold']} (weights decay with half-life {c['half_life']} min).",
            f"Quorum met: {len(events)} events (need {c['quorum_events']}) of {len(types)} types "
            f"(need {c['quorum_types']}) within {c['window']} min: {', '.join(types)}.",
            f"Item sensitivity (from memory) is now x{self.sens[a['key']]:.2f}.",
            "Contributing events: " + "; ".join(f"t={e['t']} {e['type']} w={e['weight']}" for e in events) + ".",
        ]
        return "\n".join(lines)

    # ---- audit workflow -----------------------------------------
    def _audit(self, aid):
        return self.audits[aid - 1]

    def submit_count(self, aid, counted=None):
        a = self._audit(aid)
        if a["status"] != "pending":
            raise ValueError("audit not pending")
        inv = self.inv[a["key"]]
        a["counted_qty"] = inv["physical_qty"] if counted is None else int(counted)
        a["variance"] = a["counted_qty"] - inv["system_qty"]
        a["status"] = "counted"
        self._mem("audit_count", a["key"], f"#{aid} counted {a['counted_qty']} vs system {inv['system_qty']}")
        return a

    def decide(self, aid, approve):
        a = self._audit(aid)
        if a["status"] != "counted":
            raise ValueError("submit a count first")
        if approve:
            a["status"] = "approved"
            self._mem("audit_decision", a["key"], f"#{aid} approved (variance {a['variance']:+d})")
        else:
            a["status"] = "rejected"
            self._close(a, SENS_DOWN)
            self._mem("audit_decision", a["key"], f"#{aid} rejected as false alarm; sensitivity x{self.sens[a['key']]:.2f}")
        return a

    def confirm_correction(self, aid):
        a = self._audit(aid)
        if a["status"] != "approved":
            raise ValueError("audit not approved")
        self.inv[a["key"]]["system_qty"] = a["counted_qty"]
        a["status"] = "corrected"
        self._close(a, SENS_UP)
        self._mem("correction", a["key"], f"#{aid} stock set to {a['counted_qty']}; sensitivity x{self.sens[a['key']]:.2f}")
        return a

    def _close(self, a, factor):
        key = a["key"]
        r = self.risk[key]
        r.update(score=0.0, t=self.clock, bt={}, recent=[], pending=None)
        self.history[key].append((round(self.clock, 1), 0.0))
        self.sens[key] = max(SENS_MIN, min(SENS_MAX, self.sens[key] * factor))

    # ---- views ---------------------------------------------------
    def status_of(self, key, now=None):
        now = self.clock if now is None else now
        if self.risk[key]["pending"] is not None:
            return "high_risk"
        s = self.score_at(key, now)
        return "elevated" if s >= self.cfg["threshold"] * self.cfg["elevated_ratio"] else "normal"

    def snapshot(self):
        rows = []
        for key, inv in self.inv.items():
            rows.append({"key": key, "sku": inv["sku"], "name": inv["name"], "shelf": inv["shelf"],
                         "zone": inv["zone"], "qty": inv["system_qty"],
                         "score": round(self.score_at(key, self.clock), 2),
                         "status": self.status_of(key), "sens": round(self.sens[key], 2),
                         "recent": len(self.risk[key]["recent"])})
        shelves = {}
        for r in rows:
            s = shelves.setdefault(r["shelf"], {"shelf": r["shelf"], "zone": r["zone"], "score": 0, "status": "normal", "skus": 0})
            s["skus"] += 1
            s["score"] = max(s["score"], r["score"])
            if r["status"] == "high_risk" or (r["status"] == "elevated" and s["status"] == "normal"):
                s["status"] = r["status"]
        return {"clock": round(self.clock, 1), "cfg": self.cfg, "weights": WEIGHTS, "inventory": rows,
                "shelves": sorted(shelves.values(), key=lambda s: s["shelf"]),
                "events": self.events[-60:][::-1], "alerts": self.alerts[-30:][::-1],
                "audits": self.audits[::-1],
                "stats": {"events": len(self.events), "alerts": len(self.alerts),
                          "pending": sum(a["status"] in ("pending", "counted", "approved") for a in self.audits),
                          "corrected": sum(a["status"] == "corrected" for a in self.audits),
                          "rejected": sum(a["status"] == "rejected" for a in self.audits)}}
