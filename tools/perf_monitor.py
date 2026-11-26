"""30-minute performance watch for the Arbex stack (backend :8000, news service :9000, dashboard :3002).

Read-only: GET requests and two WebSocket listeners, never a POST. Samples every 10 s and writes
perf_report.json (raw series + summary) and perf_report.md (tables) into the output folder.

Measures
  * feed freshness: per venue leg quote age, hub poll latency, polls and errors (/live/status)
  * tick delivery: /ws/dashboard tick messages, age on arrival = now - tick timestamp; message rates
  * opportunity delivery: /ws/arbitrage scored messages, age on arrival = now - detection timestamp
  * opportunity flow: rate, share penalised by news, how long gaps lasted (/ui/opportunities)
  * news pipeline: publisher -> Arbex delay, headline rate, stage timings (/ui/news, /sentiment/metrics)
  * API latency: client round trip and Server-Timing for each /ui route and the dashboard page
  * process load: CPU % and memory of the three services (psutil)

Run: python tools/perf_monitor.py --minutes 30 --out C:\\Users\\xyreo\\arbex\\retail
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psutil
import websockets

API = "http://127.0.0.1:8000"
WS = "ws://127.0.0.1:8000"
SEM = "http://127.0.0.1:9000"
WEB = "http://127.0.0.1:3002"
ROUTES = ["/ui/snapshot", "/ui/opportunities?minutes=5", "/ui/news?limit=120", "/ui/bars/EURUSD?minutes=480",
          "/ui/prices/EURUSD?seconds=600", "/ui/calendar?hours=168", "/live/status", "/sentiment/metrics"]
PAGES = ["/", "/opportunities", "/news", "/status"]


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(len(s) * q))]


def summ(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "p50": round(pct(xs, 0.5), 2), "p95": round(pct(xs, 0.95), 2), "max": round(max(xs), 2),
            "mean": round(statistics.fmean(xs), 2)}


class Monitor:
    def __init__(self, minutes: float, every: float, out: Path):
        self.minutes, self.every, self.out = minutes, every, out
        self.t0 = time.time()
        self.series = []
        self.tick_age = []                       # ms, all ticks
        self.tick_age_by_venue = defaultdict(list)
        self.msg_types = Counter()
        self.ws_reconnects = Counter()
        self.opp_age = []                        # ms from detection to scored message on the socket
        self.route_ms = defaultdict(list)
        self.route_server_ms = defaultdict(list)
        self.route_errors = Counter()
        self.page_ms = defaultdict(list)
        self.leg_age = defaultdict(list)
        self.hub_latency = defaultdict(list)
        self.news_delay_min = []
        self.news_seen = {}
        self.opp_rows = {}
        self.proc = defaultdict(lambda: {"cpu": [], "rss_mb": []})
        self.stage = {}
        self.first_status = None
        self.last_status = None

    # ---- WebSocket listeners -------------------------------------------------------------------
    async def listen(self, path: str):
        while time.time() - self.t0 < self.minutes * 60:
            try:
                async with websockets.connect(f"{WS}{path}", max_size=2**23, open_timeout=10) as ws:
                    connected_ms = time.time() * 1000      # the socket replays recent history on connect
                    while time.time() - self.t0 < self.minutes * 60:
                        raw = await asyncio.wait_for(ws.recv(), timeout=60)
                        now = time.time() * 1000
                        if not isinstance(raw, str):
                            continue
                        for line in raw.strip().splitlines():
                            try:
                                m = json.loads(line)
                            except ValueError:
                                self.msg_types[f"{path}:non-json"] += 1
                                continue
                            kind = m.get("type") or ("scored" if "opportunity" in m else "other")
                            self.msg_types[f"{path}:{kind}"] += 1
                            if kind == "tick" and m.get("timestamp"):
                                age = now - float(m["timestamp"])
                                self.tick_age.append(age)
                                self.tick_age_by_venue[str(m.get("source", "?")).split("_")[1] if "_" in str(m.get("source")) else "?"].append(age)
                            if kind == "scored":
                                ts = (m.get("opportunity") or {}).get("timestamp_ms")
                                if ts and float(ts) >= connected_ms:      # live only, not the replayed history
                                    self.opp_age.append(now - float(ts))
            except Exception:
                self.ws_reconnects[path] += 1
                await asyncio.sleep(2)

    # ---- polling ------------------------------------------------------------------------------
    async def sample(self, client: httpx.AsyncClient):
        row = {"t": round(time.time() - self.t0, 1)}
        for r in ROUTES:
            t = time.perf_counter()
            try:
                resp = await client.get(f"{API}{r}", timeout=15)
                ms = (time.perf_counter() - t) * 1000
                self.route_ms[r].append(ms)
                st = resp.headers.get("server-timing", "")
                if "dur=" in st:
                    self.route_server_ms[r].append(float(st.split("dur=")[1].split(",")[0]))
                body = resp.json()
            except Exception:
                self.route_errors[r] += 1
                continue
            if r == "/live/status":
                self.last_status = body
                self.first_status = self.first_status or body
                for leg in body.get("legs", []):
                    if leg.get("age_ms") is not None:
                        self.leg_age[leg["id"]].append(leg["age_ms"])
                for name, hub in (body.get("hubs") or {}).items():
                    if hub.get("last_latency_ms") is not None:
                        self.hub_latency[name].append(hub["last_latency_ms"])
                row["legs_healthy"] = sum(1 for leg in body.get("legs", []) if leg.get("healthy"))
                row["opps_seen"] = body.get("opportunities_seen")
            elif r.startswith("/ui/opportunities"):
                for o in body.get("rows", []):
                    self.opp_rows[o["id"]] = o
            elif r.startswith("/ui/news"):
                for it in body.get("items", []):
                    if it["id"] not in self.news_seen:
                        self.news_seen[it["id"]] = it
                        if it.get("delay_ms") is not None and 0 <= it["delay_ms"] < 6 * 3600_000 and \
                                it.get("received_ms", 0) / 1000 >= self.t0 - 60:
                            self.news_delay_min.append(it["delay_ms"] / 60000)
                row["news_items"] = len(body.get("items", []))
                row["news_pairs"] = {p: v.get("ratio") for p, v in (body.get("pairs") or {}).items()}
            elif r == "/sentiment/metrics":
                self.stage = ((body.get("metrics") or {}).get("metrics") or {}).get("timings_ms") or self.stage
        for p in PAGES:
            t = time.perf_counter()
            try:
                await client.get(f"{WEB}{p}", timeout=15)
                self.page_ms[p].append((time.perf_counter() - t) * 1000)
            except Exception:
                self.route_errors[f"page {p}"] += 1
        for name, port in (("backend", 8000), ("news_service", 9000), ("dashboard", 3002)):
            proc = _proc_on(port)
            if proc is not None:
                try:
                    self.proc[name]["cpu"].append(proc.cpu_percent(interval=None))
                    self.proc[name]["rss_mb"].append(proc.memory_info().rss / 2**20)
                except psutil.Error:
                    pass
        row["ticks_total"] = len(self.tick_age)
        self.series.append(row)

    async def run(self):
        listeners = [asyncio.create_task(self.listen("/ws/dashboard")), asyncio.create_task(self.listen("/ws/arbitrage"))]
        async with httpx.AsyncClient() as client:
            for name, port in (("backend", 8000), ("news_service", 9000), ("dashboard", 3002)):
                p = _proc_on(port)
                if p:
                    p.cpu_percent(interval=None)       # prime the CPU counters
            while time.time() - self.t0 < self.minutes * 60:
                started = time.time()
                await self.sample(client)
                elapsed = time.time() - self.t0
                if len(self.series) % 6 == 0:
                    self.write(partial=True)
                    print(f"[{elapsed / 60:5.1f} min] ticks={len(self.tick_age)} opps={len(self.opp_rows)} news={len(self.news_seen)}", flush=True)
                await asyncio.sleep(max(0.0, self.every - (time.time() - started)))
        for t in listeners:
            t.cancel()
        self.write(partial=False)

    # ---- report -------------------------------------------------------------------------------
    def summary(self):
        dur_min = (time.time() - self.t0) / 60
        rows = list(self.opp_rows.values())
        lasted = [r["lasted_ms"] for r in rows if r.get("lasted_ms") is not None]
        by_pair = Counter(r["pair"] for r in rows)
        ratios = defaultdict(list)
        for s in self.series:
            for p, v in (s.get("news_pairs") or {}).items():
                if v is not None:
                    ratios[p].append(v)
        hubs_first = (self.first_status or {}).get("hubs") or {}
        hubs_last = (self.last_status or {}).get("hubs") or {}
        polls = {h: (hubs_last[h].get("polls", 0) - hubs_first.get(h, {}).get("polls", 0),
                     hubs_last[h].get("errors", 0) - hubs_first.get(h, {}).get("errors", 0)) for h in hubs_last}
        return {
            "started_at": datetime.fromtimestamp(self.t0, timezone.utc).isoformat(), "minutes": round(dur_min, 1),
            "samples": len(self.series),
            "tick_age_ms": summ(self.tick_age), "tick_age_ms_by_venue": {v: summ(x) for v, x in self.tick_age_by_venue.items()},
            "ticks_per_s": round(len(self.tick_age) / max(1, dur_min * 60), 2),
            "ws_messages": dict(self.msg_types), "ws_reconnects": dict(self.ws_reconnects),
            "opportunity_delivery_ms": summ(self.opp_age),
            "opportunities": {"count": len(rows), "per_min": round(len(rows) / max(0.1, dur_min), 2), "by_pair": dict(by_pair),
                              "share_penalised": round(sum(1 for r in rows if r["risk_penalty"] > 0) / len(rows), 3) if rows else None,
                              "lasted_ms": summ(lasted), "share_lasted_over_1s": round(sum(1 for v in lasted if v >= 1000) / len(lasted), 3) if lasted else None,
                              "gap_pips": summ([r["gap_pips"] for r in rows])},
            "leg_quote_age_ms": {k: summ(v) for k, v in self.leg_age.items()},
            "hub_poll_latency_ms": {k: summ(v) for k, v in self.hub_latency.items()},
            "hub_polls_errors_during_watch": polls,
            "news": {"new_headlines": len([1 for it in self.news_seen.values() if (it.get("received_ms") or 0) / 1000 >= self.t0]),
                     "tracked": len(self.news_seen), "publisher_to_arbex_min": summ(self.news_delay_min),
                     "levels": dict(Counter(it.get("level") for it in self.news_seen.values())),
                     "risk_ratio_by_pair": {p: summ(v) for p, v in ratios.items()}, "stage_timings_ms": self.stage},
            "api_ms": {r: {"client": summ(v), "server": summ(self.route_server_ms.get(r, []))} for r, v in self.route_ms.items()},
            "page_ms": {p: summ(v) for p, v in self.page_ms.items()},
            "errors": dict(self.route_errors),
            "process": {k: {"cpu_pct": summ(v["cpu"]), "rss_mb": summ(v["rss_mb"])} for k, v in self.proc.items()},
        }

    def write(self, partial: bool):
        self.out.mkdir(parents=True, exist_ok=True)
        s = self.summary()
        (self.out / "perf_report.json").write_text(json.dumps({"partial": partial, "summary": s, "series": self.series}, indent=1), encoding="utf-8")
        (self.out / "perf_report.md").write_text(render_md(s, partial), encoding="utf-8")


def _proc_on(port: int):
    for c in psutil.net_connections(kind="tcp"):
        if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
            try:
                return psutil.Process(c.pid)
            except psutil.Error:
                return None
    return None


def render_md(s, partial):
    def row(name, d, unit=""):
        return f"| {name} | {d.get('n', 0)} | {d.get('p50', '—')}{unit} | {d.get('p95', '—')}{unit} | {d.get('max', '—')}{unit} |"
    lines = [f"# Arbex performance watch{' (in progress)' if partial else ''}", "",
             f"Started {s['started_at']}, {s['minutes']} minutes, {s['samples']} samples every 10 s.", "",
             "## Live data path", "", "| Measure | n | p50 | p95 | max |", "|---|---|---|---|---|",
             row("Tick age on arrival at a client (ms)", s["tick_age_ms"]),
             *[row(f"  venue {v} (ms)", d) for v, d in s["tick_age_ms_by_venue"].items()],
             row("Opportunity: detection to scored message (ms)", s["opportunity_delivery_ms"]),
             *[row(f"Hub poll latency {h} (ms)", d) for h, d in s["hub_poll_latency_ms"].items()],
             *[row(f"Quote age {k} (ms)", d) for k, d in sorted(s["leg_quote_age_ms"].items())],
             "", f"Ticks per second: {s['ticks_per_s']}. WebSocket messages: {s['ws_messages']}. Reconnects: {s['ws_reconnects'] or 'none'}.",
             f"Hub polls / errors during the watch: {s['hub_polls_errors_during_watch']}.", "",
             "## Opportunities", "", f"{json.dumps(s['opportunities'])}", "",
             "## News", "", f"{json.dumps({k: v for k, v in s['news'].items() if k != 'stage_timings_ms'})}", "",
             "| Stage | n | p50 | p95 | max |", "|---|---|---|---|---|",
             *[f"| {k} | {v.get('count')} | {v.get('p50')} | {v.get('p95')} | {v.get('max')} |" for k, v in (s["news"]["stage_timings_ms"] or {}).items()],
             "", "## API and pages (client round trip, ms)", "", "| Route | n | p50 | p95 | max | server p50 |", "|---|---|---|---|---|---|",
             *[f"| {r} | {d['client'].get('n')} | {d['client'].get('p50')} | {d['client'].get('p95')} | {d['client'].get('max')} | {d['server'].get('p50', '—')} |" for r, d in s["api_ms"].items()],
             *[f"| page {p} | {d.get('n')} | {d.get('p50')} | {d.get('p95')} | {d.get('max')} | — |" for p, d in s["page_ms"].items()],
             "", f"Errors: {s['errors'] or 'none'}", "", "## Process load", "", "| Service | CPU p50 % | CPU p95 % | RSS p50 MB | RSS max MB |", "|---|---|---|---|---|",
             *[f"| {k} | {v['cpu_pct'].get('p50')} | {v['cpu_pct'].get('p95')} | {v['rss_mb'].get('p50')} | {v['rss_mb'].get('max')} |" for k, v in s["process"].items()]]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--every", type=float, default=10)
    ap.add_argument("--out", default=r"C:\Users\xyreo\arbex\retail")
    a = ap.parse_args()
    asyncio.run(Monitor(a.minutes, a.every, Path(a.out)).run())
