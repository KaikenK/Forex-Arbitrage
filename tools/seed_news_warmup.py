"""Warm the news service's busy-news baseline from a prediction log, so the laptop need not run for days.

The live risk ratio needs about 20 fresh, relevant headlines per pair inside a 7-day window before it
leaves "Learning". The cloud recorder reads the same feeds around the clock and logs every headline's
per-pair scores (live_predictions.jsonl, pulled by `cloud.ps1 pull`). This tool replays that log through
the service's own CurrencyBiasTracker (same freshness, relevance and macro rules, each headline at its
receipt time) and merges the resulting risk inputs and seen headlines into the files the service loads
at start (services/semantic/artifacts/history/currency_bias_{risk_inputs,seen}.jsonl).

The cloud service runs the original V1 text model; the laptop serves the clean one. Their typical
expected moves agreed within about 5-8% per pair (21-29 Nov 2026), so the seeded baseline is close but
not identical; the ratio reads that much low at first and converges as live headlines arrive.

Usage, with the news service STOPPED (demo_stop.cmd), after a fresh `cloud.ps1 pull`:
  python tools/seed_news_warmup.py --predictions C:/Users/xyreo/arbex/cloud_data/predictions/live_predictions.jsonl
Then start the stack (demo_start.cmd). Existing files are backed up as *.bak first.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "semantic" / "src"))

from market.currency_bias_tracker import (  # noqa: E402
    LIVE_PAIRS, RISK_BASELINE_HOURS, RISK_BASELINE_MIN_ITEMS, CurrencyBiasTracker, headline_key, publisher_time,
)

HISTORY = ROOT / "services" / "semantic" / "artifacts" / "history"


def parse_ms(raw) -> float | None:
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp()


def load_headlines(path: Path, since_s: float) -> list[dict]:
    """One entry per headline: receipt time, publisher time, tone and every pair's score."""
    by_key: dict[str, dict] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            received = parse_ms(r.get("published_at")) or parse_ms(r.get("logged_at"))
            pair, mag = r.get("pair"), r.get("magnitude")
            if received is None or received < since_s or pair not in LIVE_PAIRS or mag is None:
                continue
            key = headline_key(str(r.get("headline") or ""))
            if not key:
                continue
            e = by_key.setdefault(key, {"headline": r.get("headline"), "received": received,
                                        "publisher_time": r.get("publisher_time"),
                                        "polarity": float(r.get("sentiment_score") or 0.0),
                                        "confidence": float(r.get("confidence") or 0.0), "scores": {}})
            e["received"] = min(e["received"], received)
            e["scores"][pair] = {"magnitude": float(mag), "confidence": float(r.get("confidence") or 0.0),
                                 "basis": r.get("basis") or "news"}
    return sorted(by_key.values(), key=lambda e: e["received"])


def seed(predictions: Path, history: Path, days: float = 7.0, now_s: float | None = None) -> dict:
    now_s = time.time() if now_s is None else now_s
    headlines = load_headlines(predictions, now_s - days * 86400)
    clock = {"t": now_s}
    tracker = CurrencyBiasTracker(lambda text: [0.0] * 8, clock=lambda: datetime.fromtimestamp(clock["t"], UTC))
    for h in headlines:
        clock["t"] = h["received"]                     # arrival = the cloud's receipt time
        meta = {"publisher_time": h["publisher_time"]} if h["publisher_time"] else {}
        tracker.observe(headline=h["headline"], published_at=publisher_time(meta) or datetime.fromtimestamp(h["received"], UTC),
                        polarity=h["polarity"], confidence=h["confidence"], pair_scores=h["scores"], metadata=meta)
    risk_new = [{"p": p, "t": round(t, 3), "b": round(b, 4)} for p, q in tracker._pair_baseline.items() for t, b in q
                if t >= now_s - RISK_BASELINE_HOURS * 3600]
    seen_new = {k: v for k, v in tracker._seen.items()}

    history.mkdir(parents=True, exist_ok=True)
    risk_file, seen_file = history / "currency_bias_risk_inputs.jsonl", history / "currency_bias_seen.jsonl"
    existing_risk, existing_seen = [], {}
    for f in (risk_file, seen_file):
        if f.exists():
            shutil.copy2(f, f.with_suffix(f.suffix + ".bak"))
    if risk_file.exists():
        for line in risk_file.read_text(encoding="utf-8").splitlines():
            try:
                existing_risk.append(json.loads(line))
            except ValueError:
                continue
    if seen_file.exists():
        for line in seen_file.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                existing_seen[str(row["k"])] = float(row["t"])
            except (ValueError, KeyError, TypeError):
                continue
    have = {(r.get("p"), round(float(r.get("t", 0)), 3)) for r in existing_risk}
    merged_risk = existing_risk + [r for r in risk_new if (r["p"], r["t"]) not in have]
    merged_risk.sort(key=lambda r: float(r.get("t", 0)))
    for k, v in seen_new.items():
        existing_seen[k] = min(v, existing_seen.get(k, v))
    risk_file.write_text("".join(json.dumps(r) + "\n" for r in merged_risk), encoding="utf-8")
    seen_file.write_text("".join(json.dumps({"k": k, "t": round(v, 3)}) + "\n" for k, v in existing_seen.items()),
                         encoding="utf-8")
    window = now_s - RISK_BASELINE_HOURS * 3600
    per_pair = {p: sum(1 for r in merged_risk if r.get("p") == p and float(r.get("t", 0)) >= window) for p in LIVE_PAIRS}
    return {"headlines": len(headlines), "added": len(merged_risk) - len(existing_risk), "per_pair": per_pair}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--predictions", type=Path, required=True)
    ap.add_argument("--history", type=Path, default=HISTORY)
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--force", action="store_true", help="run even if something listens on :9000")
    args = ap.parse_args()
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex(("127.0.0.1", 9000)) == 0 and not args.force:
            print("The news service is running on :9000. Stop it first (demo_stop.cmd): it rewrites these files.")
            return 1
    out = seed(args.predictions, args.history, args.days)
    print(f"{out['headlines']} headlines read, {out['added']} risk inputs added")
    for pair, n in out["per_pair"].items():
        print(f"  {pair}: {n} inputs in the last 7 days" + ("  ready" if n >= RISK_BASELINE_MIN_ITEMS else "  still learning"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
