"""Package a recorded window into a replay case for the dashboard's Replay screen.

A case is one static JSON file (arbex-web/public/replays/<id>.json) holding, for one pair and one time
window: both venues' quotes, the gaps Arbex detected (with their hypothetical value per unit), the
headlines it received (publisher and receipt times, release-model outputs), and the calendar's releases.
The screen plays it back without the backend, labelled as recorded data, so the news impact can be shown
even when nothing happens live during the demo.

Usage (from the repo root):
  python tools/build_replay_case.py --recording C:/Users/xyreo/arbex/retail/recordings/2026-11-26 \
      --pair EURUSD --center 2026-11-26T15:00:00Z --before 20 --after 40 \
      --predictions C:/Users/xyreo/arbex/retail/runtime/predictions/live_predictions.jsonl \
      --calendar %LOCALAPPDATA%/arbex/calendar/archive/ff_calendar_2026-W48.json \
      --id busy-2026-11-26 --title "A busy hour of gaps" --subtitle "EUR/USD, 26 Nov 2026"

Read-only on the recordings. Research note: the cloud recordings are the C44 sample; do not build a case
from them before its gate (2026-12-04 21:00 UTC).
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.server import paper_ledger, ui_routes  # noqa: E402

UTC = timezone.utc


def iso_ms(value) -> int | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp() * 1000)


def load_quotes(spot: Path, symbol: str, start: int, end: int) -> dict[str, list[list[float]]]:
    dp = 3 if symbol.endswith("JPY") else 5
    out: dict[str, list[list[float]]] = {}
    with spot.open(encoding="utf-8") as fh:
        for line in fh:
            if symbol not in line:
                continue
            try:
                q = json.loads(line)
            except ValueError:
                continue
            ts, bid, ask = q.get("recv_ts_ms"), q.get("bid"), q.get("ask")
            if q.get("symbol") != symbol or not (ts and bid and ask) or not (start <= ts <= end):
                continue
            series = out.setdefault(str(q.get("provider")), [])
            if not series or ts > series[-1][0]:
                series.append([int(ts), round(float(bid), dp), round(float(ask), dp)])
    return out


def load_gaps(opps: Path, symbol: str, start: int, end: int, tolerance_ms: int) -> tuple[list[dict], list[dict]]:
    rows = []
    if opps.is_file():
        with opps.open(encoding="utf-8") as fh:
            for line in fh:
                if symbol not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if (r.get("symbols") or [None])[0] != symbol or not (start <= int(r.get("timestamp_ms") or 0) <= end):
                    continue
                rows.append(ui_routes.compact_row(r))
    rows.sort(key=lambda r: r["ts_ms"])
    keep = ("id", "ts_ms", "pair", "buy_venue", "sell_venue", "buy_price", "sell_price", "gap_pips", "full_diff_pips",
            "usual_gap_pips", "confidence", "risk_penalty", "release_proximity")
    return [{k: r.get(k) for k in keep} for r in rows], paper_ledger.build_episodes(rows, tolerance_ms)


def load_headlines(predictions: Path | None, pair: str, start: int, end: int) -> list[dict]:
    if predictions is None or not predictions.is_file():
        return []
    seen: dict[str, dict] = {}
    with predictions.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("pair") != pair:
                continue
            received = iso_ms(r.get("published_at")) or iso_ms(r.get("logged_at"))
            published = iso_ms(r.get("publisher_time"))
            anchor = published or received
            if anchor is None or not (start <= anchor <= end):
                continue
            key = " ".join(str(r.get("headline") or "").lower().split())
            if not key or key in seen:
                continue
            seen[key] = {
                "headline": r.get("headline"), "source": r.get("source") or r.get("provider"),
                "published_ms": published, "received_ms": received, "basis": r.get("basis"),
                "release_event": r.get("release_event"), "release_utc": r.get("release_utc"),
                "standardized_surprise": r.get("standardized_surprise"), "release_direction": r.get("release_direction"),
                "p_direction": r.get("p_direction"), "expected_move_bps": r.get("expected_move_bps"),
            }
    return sorted(seen.values(), key=lambda h: h["published_ms"] or h["received_ms"])


def load_releases(calendar: Path | None, currencies: set[str], start: int, end: int) -> list[dict]:
    if calendar is None or not calendar.is_file():
        return []
    try:
        rows = json.loads(calendar.read_text(encoding="utf-8"))
    except ValueError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        ms = iso_ms(r.get("date"))
        if ms is None or not (start <= ms <= end) or str(r.get("country")) not in currencies:
            continue
        if str(r.get("impact", "")).lower() not in {"high", "medium"}:
            continue
        out.append({"utc_ms": ms, "currency": r.get("country"), "event": r.get("title"), "impact": r.get("impact"),
                    "forecast": r.get("forecast") or None, "previous": r.get("previous") or None})
    return sorted(out, key=lambda r: r["utc_ms"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--recording", type=Path, required=True, help="a day folder with spot.jsonl (and opportunities.jsonl)")
    ap.add_argument("--pair", required=True, help="symbol, e.g. EURUSD")
    ap.add_argument("--center", required=True, help="ISO time the case is built around, e.g. 2026-11-25T13:30:00Z")
    ap.add_argument("--before", type=float, default=20.0, help="minutes before the centre")
    ap.add_argument("--after", type=float, default=40.0, help="minutes after the centre")
    ap.add_argument("--predictions", type=Path, help="live_predictions.jsonl for the headlines")
    ap.add_argument("--calendar", type=Path, help="ForexFactory week JSON (calendar archive) for the releases")
    ap.add_argument("--id", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--note", default="", help="one sentence shown under the title")
    ap.add_argument("--out", type=Path, default=ROOT / "arbex-web" / "public" / "replays")
    args = ap.parse_args()

    symbol = args.pair.replace("/", "").upper()
    pair = ui_routes.pair_name(symbol)
    center = iso_ms(args.center)
    if center is None:
        ap.error("--center must be an ISO time")
    start, end = int(center - args.before * 60_000), int(center + args.after * 60_000)
    quotes = load_quotes(args.recording / "spot.jsonl", symbol, start, end)
    if not quotes:
        print(f"no {symbol} quotes between {args.center} -{args.before}/+{args.after} min in {args.recording}", file=sys.stderr)
        return 1
    gaps, episodes = load_gaps(args.recording / "opportunities.jsonl", symbol, start, end, paper_ledger.DEFAULT_TOLERANCE_MS)

    def mid_at(sym: str, venue: str, t: int):
        """The case's own quotes: a venue's mid in force at t (at most 10 s old), for the lag check."""
        series = quotes.get(venue) or []
        i = bisect.bisect_right([p[0] for p in series], t) - 1
        if i < 0 or t - series[i][0] > 10_000 or sym != symbol:
            return None
        return (series[i][1] + series[i][2]) / 2
    paper_ledger.flag_lags(episodes, mid_at)      # gaps that look like a lagging venue: not counted in the tally
    case = {
        "id": args.id, "title": args.title, "subtitle": args.subtitle, "note": args.note,
        "recorded": args.recording.name, "pair": pair, "symbol": symbol,
        "start_ms": start, "end_ms": end, "center_ms": center,
        "quotes": quotes, "gaps": gaps, "episodes": episodes,
        "headlines": load_headlines(args.predictions, pair, start, end),
        "releases": load_releases(args.calendar, set(pair.split("/")), start, end),
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.id}.json").write_text(json.dumps(case, separators=(",", ":")), encoding="utf-8")
    index_path = args.out / "index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        index = []
    index = [c for c in index if c.get("id") != args.id] + [
        {"id": args.id, "title": args.title, "subtitle": args.subtitle, "recorded": args.recording.name, "pair": pair}]
    index_path.write_text(json.dumps(index, indent=1), encoding="utf-8")
    print(f"{args.id}: {sum(len(v) for v in quotes.values())} quotes ({', '.join(quotes)}), {len(gaps)} detections, "
          f"{len(episodes)} gaps, {len(case['headlines'])} headlines, {len(case['releases'])} releases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
