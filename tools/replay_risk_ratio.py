"""Replay a recorded prediction log through the old and the new event-risk ratio.

Read-only: inputs are prediction-log rows (headline, receipt time, publisher time, per-pair move
size). No opportunity outcome is read. The old tracker is loaded from git at OLD_COMMIT (the last
commit before the 2026-11-27 risk-ratio fix).

Usage: python tools/replay_risk_ratio.py <repo root> <live_predictions.jsonl> [old commit]
Prints, per pair, the share of 5-minute samples with a warm baseline, with a penalty (ratio > 1)
and at the penalty cap (ratio >= 3), for the old and the new ratio.
"""
import json
import statistics
import subprocess
import sys
import types
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

repo, log_path = Path(sys.argv[1]), Path(sys.argv[2])
OLD_COMMIT = sys.argv[3] if len(sys.argv) > 3 else "89202b0"
sys.path.insert(0, str(repo / "services" / "semantic" / "src"))
from market import currency_bias_tracker as new_mod          # noqa: E402
from retrieval.embedder import LocalHashingEmbedder           # noqa: E402

old_src = subprocess.run(["git", "-C", str(repo), "show", f"{OLD_COMMIT}:services/semantic/src/market/currency_bias_tracker.py"],
                         capture_output=True, text=True, check=True).stdout
old_src = old_src.replace("from . import currency_bias_core as core", "from market import currency_bias_core as core")
old_mod = types.ModuleType("old_tracker")
sys.modules["old_tracker"] = old_mod
exec(compile(old_src, "old_tracker", "exec"), old_mod.__dict__)


def parse(raw):
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


events = {}
for line in log_path.read_text(encoding="utf-8").splitlines():
    try:
        r = json.loads(line)
    except json.JSONDecodeError:
        continue
    # One row per (headline, pair); the service analyses a headline once for all pairs, so group by headline.
    eid = new_mod.headline_key(r.get("headline") or "")
    pair, receipt = r.get("pair"), parse(r.get("published_at")) or parse(r.get("logged_at"))
    if not eid or not pair or receipt is None or r.get("magnitude") is None:
        continue
    e = events.setdefault(eid, {"headline": r.get("headline") or "", "receipt": receipt,
                                "publisher": parse(r.get("publisher_time")), "scores": {}})
    e["receipt"] = min(e["receipt"], receipt)
    e["scores"][pair] = {"magnitude": float(r["magnitude"]), "confidence": float(r.get("confidence") or 0.0),
                         "basis": r.get("basis")}
ordered = sorted(events.values(), key=lambda e: e["receipt"])
if not ordered:
    sys.exit("no rows")

clock = {"now": ordered[0]["receipt"]}
embed = LocalHashingEmbedder(dimensions=64).embed
old = old_mod.CurrencyBiasTracker(embed, clock=lambda: clock["now"])
new = new_mod.CurrencyBiasTracker(embed, clock=lambda: clock["now"])
stub = {c: {"bias": 0.0, "confidence": 0.0} for c in ("USD", "EUR", "GBP", "JPY", "CHF", "INR")}
PAIRS = ("EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF")
samples = {"old": defaultdict(list), "new": defaultdict(list)}


def sample(as_of):
    for name, tracker in (("old", old), ("new", new)):
        for pair in PAIRS:
            ratio = tracker._pair(pair, stub, as_of.timestamp(), 0.5)["event_risk"]["risk_ratio"]
            samples[name][pair].append(ratio)


step = timedelta(minutes=5)
next_sample = ordered[0]["receipt"] + step
publisher_known = 0
for e in ordered:
    while next_sample <= e["receipt"]:
        clock["now"] = next_sample
        sample(next_sample)
        next_sample += step
    clock["now"] = e["receipt"]
    publisher_known += e["publisher"] is not None
    old.observe(headline=e["headline"], published_at=e["receipt"], polarity=0.0, confidence=0.5,
                pair_scores=e["scores"])
    meta = {"publisher_time": e["publisher"].isoformat()} if e["publisher"] else {}
    new.observe(headline=e["headline"], published_at=new_mod.publisher_time(meta) or e["receipt"], polarity=0.0,
                confidence=0.5, pair_scores=e["scores"], metadata=meta)

print(f"log: {log_path}")
print(f"headlines: {len(ordered)}  span: {ordered[0]['receipt']:%Y-%m-%d %H:%M} to {ordered[-1]['receipt']:%Y-%m-%d %H:%M} UTC"
      f"  with publisher time: {publisher_known}")
stale = sum(1 for e in ordered if e["publisher"] and (e["receipt"] - e["publisher"]) > timedelta(hours=2))
print(f"published > 2 h before receipt: {stale} ({stale / max(1, publisher_known):.0%} of those with publisher time)")
print(f"{'pair':8} {'version':7} {'samples':>7} {'warm':>6} {'penalised':>9} {'at cap':>7} {'median ratio':>12}")
for pair in PAIRS:
    for name in ("old", "new"):
        vals = samples[name][pair]
        warm = [v for v in vals if v is not None]
        pen = sum(1 for v in warm if v > 1.0)
        cap = sum(1 for v in warm if v >= 3.0)
        med = statistics.median(warm) if warm else float("nan")
        print(f"{pair:8} {name:7} {len(vals):7d} {len(warm) / max(1, len(vals)):6.0%} "
              f"{pen / max(1, len(warm)):9.0%} {cap / max(1, len(warm)):7.0%} {med:12.2f}")
