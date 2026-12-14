"""QUORUMGUARD web server (stdlib only). Serves the dashboard and a JSON API on top of the
Python engine and simulator.   Run:  python server.py  ->  http://localhost:8000"""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from engine import Engine
from simulator import SCENARIOS, Simulator, aggregate, decay_demo, run_scenario

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(ROOT, "static")
DATA = os.path.join(ROOT, "data")
LOCK = threading.Lock()
STATE = {}
BENCH = {}
SEEDS = range(1, 11)
THRESHOLD_ONLY = {"quorum_events": 1, "quorum_types": 1}
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".json": "application/json"}


def reset(scenario="normal", seed=1, keep_memory=False):
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}")
    e = Engine(persist_path=os.path.join(DATA, "memory.json"))
    if keep_memory:
        e.load_memory()
    STATE.update(engine=e, sim=Simulator(e, scenario, seed), scenario=scenario, seed=seed)


def run_benchmark():
    """Re-run the repeatable benchmark: QuorumGuard vs threshold-only vs alert-on-every-event."""
    rows = []
    for scenario in SCENARIOS:
        quorum = aggregate([run_scenario(scenario, s) for s in SEEDS])
        thresh = aggregate([run_scenario(scenario, s, cfg=THRESHOLD_ONLY) for s in SEEDS])
        events = quorum["events"]
        rows.append({"scenario": scenario, "method": "Alert on every event", "alerts": events,
                     "fp": None, "precision": None, "recall": None, "latency": None})
        for name, a in (("Threshold only (no quorum)", thresh), ("QuorumGuard", quorum)):
            rows.append({"scenario": scenario, "method": name, "alerts": a["alerts"], "fp": a["fp"],
                         "precision": a["precision"], "recall": a["recall"], "latency": a["latency"]})
    result = {"seeds": len(SEEDS), "rows": rows, "decay_demo": decay_demo(),
              "note": "Synthetic data only. Simulated results, not measured warehouse savings. "
                      "'Alert on every event' counts one audit per event; its precision is not measured."}
    BENCH.clear()
    BENCH.update(result)
    return result


def item_detail(e, key):
    r = e.risk[key]
    inv = e.inv[key]
    audit_id = r["pending"]
    if audit_id is not None:
        text = e.explain_audit(audit_id)
    else:
        lines = [f"{inv['name']} ({inv['sku']}, shelf {inv['shelf']}): score {e.score_at(key, e.clock):.2f} "
                 f"/ threshold {e.cfg['threshold']} (no audit open).",
                 f"Quorum needs {e.cfg['quorum_events']}+ events of {e.cfg['quorum_types']}+ types within "
                 f"{e.cfg['window']} min; {len(r['recent'])} recent event(s) now.",
                 f"Item sensitivity (from memory): x{e.sens[key]:.2f}."]
        if r["recent"]:
            lines.append("Recent events: " + "; ".join(f"t={x['t']} {x['type']} w={x['weight']}" for x in r["recent"]) + ".")
        text = "\n".join(lines)
    return {"key": key, "audit_id": audit_id, "text": text,
            "recent": [dict(x) for x in r["recent"]], "system_qty": inv["system_qty"]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path.startswith("/api/"):
            with LOCK:
                e = STATE["engine"]
                try:
                    if u.path == "/api/state":
                        s = e.snapshot()
                        s.update(scenario=STATE["scenario"], seed=STATE["seed"],
                                 truth={"faulty_count": len(STATE["sim"].faults)})
                        return self._send(s)
                    if u.path == "/api/item":
                        return self._send(item_detail(e, q.get("key", [""])[0]))
                    if u.path == "/api/history":
                        key = q.get("key", [""])[0]
                        return self._send({"key": key, "points": e.history.get(key, [])[-200:],
                                           "threshold": e.cfg["threshold"]})
                    if u.path == "/api/explain":
                        return self._send({"text": e.explain_audit(int(q.get("id", ["0"])[0]))})
                    if u.path == "/api/benchmark":
                        return self._send(BENCH or run_benchmark())
                except (KeyError, IndexError, ValueError):
                    return self._send({"error": "unknown item"}, 400)
            return self._send({"error": "not found"}, 404)
        path = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, path))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES.get(os.path.splitext(full)[1], "text/plain; charset=utf-8"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            parts = urlparse(self.path).path.strip("/").split("/")
            with LOCK:
                if parts[:2] == ["api", "sim"] and parts[2] == "reset":
                    reset(body.get("scenario", "normal"), int(body.get("seed", 1)), bool(body.get("keep_memory")))
                elif parts[:2] == ["api", "sim"] and parts[2] == "step":
                    STATE["sim"].step(max(0, min(int(body.get("minutes", 1)), 720)))
                elif parts[:2] == ["api", "inject"]:
                    ev = STATE["sim"].inject_anomaly(f'{body["sku"]}|{body["shelf"]}', body["type"],
                                                     body.get("source", "wms_user"), float(body.get("pct", 10)))
                    return self._send({"ok": True, "event": ev})
                elif parts[:2] == ["api", "audits"]:
                    e, aid, act = STATE["engine"], int(parts[2]), parts[3]
                    if act == "count":
                        e.submit_count(aid, body.get("qty"))
                    elif act == "decide":
                        e.decide(aid, bool(body.get("approve")))
                    elif act == "confirm":
                        e.confirm_correction(aid)
                    elif act == "resolve":  # one click: count -> decide -> (if approved) confirm
                        a = e._audit(aid)
                        if a["status"] == "pending":
                            e.submit_count(aid, body.get("qty"))
                        if a["status"] == "counted":
                            e.decide(aid, bool(body.get("confirmed")))
                        if a["status"] == "approved":
                            e.confirm_correction(aid)
                    else:
                        return self._send({"error": "not found"}, 404)
                elif parts[:2] == ["api", "benchmark"] and parts[2] == "run":
                    return self._send(run_benchmark())
                else:
                    return self._send({"error": "not found"}, 404)
            self._send({"ok": True})
        except (ValueError, KeyError, IndexError, TypeError) as ex:
            self._send({"error": str(ex)}, 400)


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    reset()
    port = int(os.environ.get("PORT", 8000))
    print(f"QUORUMGUARD running at http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
