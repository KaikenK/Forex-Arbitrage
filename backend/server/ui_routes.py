"""Display-only routes for the retail dashboard (`/ui/*`).

Everything here is read-only. The routes reshape state the backend already keeps
(opportunity rows, venue quotes, the streamer's tick buffers, the currency-bias
cache, the sentiment bridge's news history) into what each dashboard screen needs,
in one request per screen. Nothing here writes to the recorder, the shadow log or
the prediction log, and nothing changes scoring.

Two small pieces of state live in `UIState`, both fed from existing hooks after the
recorder has written its row:
  * a compact ring of recent opportunities plus per-hour counters (the 500-row
    `live_opportunities` deque is too short for a day's timeline), and
  * how long each opportunity lasted, taken from the scorer's persistence tracker.

Every response carries a `Server-Timing` header so the client can separate server
time from network time.
"""
from __future__ import annotations

import asyncio
import bisect
import json
import re
import statistics
from array import array
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, Iterable, List, Optional

from fastapi import APIRouter, Response

from backend.server import paper_ledger

UTC = timezone.utc
CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CHF", "INR")
BUSY_RATIO = 1.5           # news at 1.5x normal or more counts as busy (matches the risk channel's ramp)
VERY_BUSY_RATIO = 3.0      # the risk penalty saturates at 3x normal
CALENDAR_TTL_S = 60.0
NEWS_TTL_S = 2.0
FOLD_EVERY_S = 5.0         # tick buffers hold minutes, so folding every few seconds loses nothing


MAX_USABLE_SPREAD_PIPS = 20.0   # a venue quoting wider than this has no usable price (Kraken's USD/JPY book)


def reference_mid(venues: List[Dict[str, Any]], fallback: Optional[float] = None) -> Optional[float]:
    """The pair's headline price: TrueFX (the interbank market) when healthy, else another healthy venue
    with a usable spread. Averaging venues gave a price neither quotes (they sit 2-8 pips apart, and
    Kraken's USD/JPY bid and ask are hundreds of pips apart)."""
    def usable(v: Dict[str, Any]) -> bool:
        spread = _f(v.get("spread_pips"))
        return bool(v.get("healthy")) and _f(v.get("bid")) is not None and _f(v.get("ask")) is not None and (
            spread is None or spread <= MAX_USABLE_SPREAD_PIPS)
    ranked = sorted((v for v in venues if usable(v)), key=lambda v: v.get("venue") != "truefx")
    if ranked:
        v = ranked[0]
        return (_f(v["bid"]) + _f(v["ask"])) / 2
    return fallback


def pair_name(symbol: str) -> str:
    s = str(symbol).replace("/", "").upper()
    return f"{s[:3]}/{s[3:]}" if len(s) == 6 else str(symbol)


def news_level(ratio: Optional[float]) -> str:
    if ratio is None:
        return "unknown"
    if ratio >= VERY_BUSY_RATIO:
        return "very_busy"
    if ratio >= BUSY_RATIO:
        return "busy"
    return "calm"


def venue_of(source_id: str) -> str:
    """'spot_kraken_eurusd' -> 'kraken'; 'replay_spot_truefx_eurusd' -> 'truefx'."""
    parts = [p for p in str(source_id).split("_") if p not in ("replay", "spot")]
    return parts[0] if parts else str(source_id)


def _f(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _iso_ms(value: Any) -> Optional[int]:
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


# ----------------------------------------------------------------------------------------------
# State
# ----------------------------------------------------------------------------------------------

class _QuoteSeries:
    """One venue's bid/ask for one pair, time-ordered, about a day at 1 Hz (compact arrays, not dicts)."""

    CAP = 90_000                       # ~25 h of one-second polls

    def __init__(self) -> None:
        self.ts, self.bid, self.ask = array("d"), array("d"), array("d")

    def add(self, ts: float, bid: float, ask: float) -> None:
        if self.ts and ts <= self.ts[-1]:
            # older than the newest: the recording is re-read after live ticks arrived (start-up, feed
            # switch). Insert it in place; a quote already held (same time) is skipped.
            i = bisect.bisect_left(self.ts, ts)
            if i < len(self.ts) and self.ts[i] == ts:
                return
            self.ts.insert(i, ts); self.bid.insert(i, bid); self.ask.insert(i, ask)
            return
        self.ts.append(ts); self.bid.append(bid); self.ask.append(ask)
        if len(self.ts) > self.CAP + 5_000:
            cut = len(self.ts) - self.CAP
            del self.ts[:cut]; del self.bid[:cut]; del self.ask[:cut]

    def window(self, start: float, end: float, lead: int = 1) -> List[List[float]]:
        """Points in [start, end], plus `lead` points before start (the price in force at start)."""
        i = max(0, bisect.bisect_left(self.ts, start) - lead)
        j = bisect.bisect_right(self.ts, end)
        return [[int(self.ts[k]), self.bid[k], self.ask[k]] for k in range(i, j)]


class UIState:
    """Display-only bookkeeping for the retail dashboard."""

    def __init__(self, ring_size: int = 20000, durations: int = 5000) -> None:
        self.rows: Deque[Dict[str, Any]] = deque(maxlen=ring_size)
        self._durations: "OrderedDict[str, str]" = OrderedDict()       # opportunity id -> gap episode
        self._episodes: "OrderedDict[str, float]" = OrderedDict()      # gap episode -> longest duration
        self._max_durations = durations
        self._hourly: Dict[tuple, Dict[str, Any]] = {}
        self._day_open: Dict[str, Dict[str, Any]] = {}
        self._bars = {}
        self._folded_to = {}
        self._quotes: Dict[tuple, _QuoteSeries] = {}   # (symbol, venue) -> a day of bid/ask, for any gap's chart
        self.generation = 0                              # bumped by reset_market: the router re-seeds

    def reset_market(self) -> None:
        """A feed switch (live <-> replay): forget every price and gap of the previous feed, so a replay
        never mixes into today's charts and counts. The router then re-seeds from the new feed's recording."""
        self.rows.clear()
        self._hourly.clear()
        self._durations.clear()
        self._episodes.clear()
        self._day_open.clear()
        self._bars, self._folded_to, self._quotes = {}, {}, {}
        self.generation += 1

    # -- opportunities -------------------------------------------------------------------------
    def observe_row(self, row: Dict[str, Any]) -> None:
        compact = compact_row(row)
        self.rows.append(compact)
        self._count(compact)

    def seed_rows(self, opportunities_file: Optional[Path], max_rows: int = 500_000) -> int:
        """Today's recorded opportunities, so a restart does not empty the screens or the ledger.

        Only rows older than the first one already in memory are added (live rows may have arrived
        before this ran), in front of them, so the ring stays in time order."""
        if opportunities_file is None or not opportunities_file.is_file():
            return 0
        first_live = self.rows[0]["ts_ms"] if self.rows else None
        seeded: List[Dict[str, Any]] = []
        try:
            with opportunities_file.open("r", encoding="utf-8") as fh:
                for n, line in enumerate(fh):
                    if n >= max_rows:
                        break
                    try:
                        compact = compact_row(json.loads(line))
                    except (ValueError, TypeError, AttributeError):
                        continue
                    if first_live is None or compact["ts_ms"] < first_live:
                        seeded.append(compact)
        except OSError:
            return 0
        seeded.sort(key=lambda r: r["ts_ms"])
        live = list(self.rows)
        self.rows.clear()
        self.rows.extend((seeded + live)[-(self.rows.maxlen or len(seeded) + len(live)):])
        for compact in seeded:
            self._count(compact)
        return len(seeded)

    def _count(self, compact: Dict[str, Any]) -> None:
        hour = datetime.fromtimestamp(compact["ts_ms"] / 1000, UTC).strftime("%Y-%m-%dT%H:00Z")
        bucket = self._hourly.setdefault((compact["pair"], hour), {"count": 0, "penalised": 0, "gaps": []})
        bucket["count"] += 1
        bucket["penalised"] += 1 if compact["risk_penalty"] > 0 else 0
        if len(bucket["gaps"]) < 5000:
            bucket["gaps"].append(compact["gap_pips"])

    def note_scored(self, message: Dict[str, Any]) -> None:
        """Link each detection to its gap (route + first-seen time) and keep the gap's longest duration.

        The scorer reports, per detection, how long its gap had lasted *so far*; a gap seen on three
        consecutive polls gives 0, ~1.4 s and ~2.8 s. Every detection of that gap reports the final
        figure, which is what "how long did this gap last" means to a reader.
        """
        opp = message.get("opportunity") or {}
        pers = message.get("persistence") or {}
        oid = opp.get("id")
        duration = _f(pers.get("duration_ms"))
        if not oid or duration is None:
            return
        episode = "|".join(str(x) for x in (opp.get("type"), opp.get("buy_source"), opp.get("sell_source"),
                                             ",".join(opp.get("symbols") or []), pers.get("first_seen_ts")))
        self._durations[oid] = episode
        self._durations.move_to_end(oid)
        self._episodes[episode] = max(duration, self._episodes.get(episode, 0.0))
        self._episodes.move_to_end(episode)
        while len(self._durations) > self._max_durations:
            self._durations.popitem(last=False)
        while len(self._episodes) > self._max_durations:
            self._episodes.popitem(last=False)

    def lasted_ms(self, oid: str) -> Optional[float]:
        episode = self._durations.get(oid)
        return self._episodes.get(episode) if episode is not None else None

    def hourly(self, pair: Optional[str], day: Optional[str] = None) -> List[Dict[str, Any]]:
        today = day or datetime.now(UTC).strftime("%Y-%m-%d")
        merged: Dict[str, Dict[str, Any]] = {}
        for (p, hour), b in self._hourly.items():
            if not hour.startswith(today) or (pair and p != pair):
                continue
            m = merged.setdefault(hour, {"hour": hour, "count": 0, "penalised": 0, "gaps": []})
            m["count"] += b["count"]
            m["penalised"] += b["penalised"]
            m["gaps"].extend(b["gaps"])
        out = []
        for hour in sorted(merged):
            m = merged[hour]
            out.append({"hour": hour, "count": m["count"], "penalised": m["penalised"],
                        "median_gap_pips": round(statistics.median(m["gaps"]), 2) if m["gaps"] else None})
        return out

    # -- start-of-day prices ---------------------------------------------------------------------
    def observe_mid(self, symbol: str, mid: Optional[float], ts_ms: int) -> None:
        if mid is None:
            return
        day = datetime.fromtimestamp(ts_ms / 1000, UTC).strftime("%Y-%m-%d")
        current = self._day_open.get(symbol)
        if current is None or current["date"] != day:
            self._day_open[symbol] = {"date": day, "mid": mid, "ts_ms": ts_ms}

    def seed_day_open(self, spot_file: Optional[Path]) -> None:
        """First quote of each symbol in today's recording, if the recorder is on."""
        if spot_file is None or not spot_file.is_file():
            return
        first: Dict[tuple, Dict[str, Any]] = {}
        try:
            with spot_file.open("r", encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    if i > 5000:
                        break
                    try:
                        q = json.loads(line)
                    except ValueError:
                        continue
                    sym, venue = q.get("symbol"), str(q.get("provider"))
                    bid, ask, ts = _f(q.get("bid")), _f(q.get("ask")), q.get("recv_ts_ms")
                    if sym and (sym, venue) not in first and bid and ask and ts:
                        spread = (ask - bid) / (0.01 if str(sym).endswith("JPY") else 0.0001)
                        if spread <= MAX_USABLE_SPREAD_PIPS:
                            first[(sym, venue)] = {"mid": (bid + ask) / 2, "ts_ms": int(ts)}
        except OSError:
            return
        seen: Dict[str, Dict[str, Any]] = {}
        for (sym, venue), v in sorted(first.items(), key=lambda kv: kv[0][1] != "truefx"):
            seen.setdefault(sym, v)            # the same reference venue as the live price
        for sym, v in seen.items():
            day = datetime.fromtimestamp(v["ts_ms"] / 1000, UTC).strftime("%Y-%m-%d")
            cur = self._day_open.get(sym)
            if cur is None or cur["date"] != day or cur["ts_ms"] > v["ts_ms"]:
                self._day_open[sym] = {"date": day, **v}

    def day_open(self, symbol: str) -> Optional[Dict[str, Any]]:
        return self._day_open.get(symbol)

    # -- one-minute bars -------------------------------------------------------------------------
    # The streamer keeps only ~500 ticks per venue (minutes at 1 Hz), so charts that span hours
    # need their own bars. Folded from the tick buffers every few seconds and, once, from today's
    # recording. Keyed by (symbol, venue); mid prices; capped at one day.
    _bars: Dict[tuple, "OrderedDict[int, List[float]]"]
    _folded_to: Dict[tuple, int]

    def _bar_add(self, symbol: str, venue: str, ts_ms: int, mid: float) -> None:
        if not hasattr(self, "_bars"):
            self._bars, self._folded_to = {}, {}
        key = (symbol, venue)
        bars = self._bars.setdefault(key, OrderedDict())
        minute = ts_ms - ts_ms % 60_000
        bar = bars.get(minute)
        if bar is None:
            bars[minute] = [mid, mid, mid, mid, 1]
            while len(bars) > 1440:
                bars.popitem(last=False)
        else:
            bar[1] = max(bar[1], mid)
            bar[2] = min(bar[2], mid)
            bar[3] = mid
            bar[4] += 1

    def fold_ticks(self, buffers: Dict[str, Dict[str, Iterable[Dict[str, Any]]]]) -> int:
        if not hasattr(self, "_bars"):
            self._bars, self._folded_to = {}, {}
        added = 0
        for source_id, by_symbol in (buffers or {}).items():
            venue = venue_of(source_id)
            for symbol, buf in by_symbol.items():
                key = (symbol, venue)
                last = self._folded_to.get(key, 0)
                newest = last
                for t in list(buf):
                    ts, mid = int(t.get("time_ms") or 0), _f(t.get("mid"))
                    if ts > last and mid:
                        self._bar_add(symbol, venue, ts, mid)
                        bid, ask = _f(t.get("bid")), _f(t.get("ask"))
                        if bid and ask:
                            self._quote_add(symbol, venue, ts, bid, ask)
                        newest = max(newest, ts)
                        added += 1
                self._folded_to[key] = newest
        return added

    def seed_bars(self, spot_file: Optional[Path], max_rows: int = 2_000_000) -> int:
        """Today's recording (one row per venue quote), so bars start when the recorder did."""
        if spot_file is None or not spot_file.is_file():
            return 0
        n = 0
        try:
            with spot_file.open("r", encoding="utf-8") as fh:
                for n, line in enumerate(fh):
                    if n >= max_rows:
                        break
                    try:
                        q = json.loads(line)
                    except ValueError:
                        continue
                    bid, ask, ts = _f(q.get("bid")), _f(q.get("ask")), q.get("recv_ts_ms")
                    sym, venue = q.get("symbol"), q.get("provider")
                    if sym and venue and bid and ask and ts:
                        self._bar_add(sym, str(venue), int(ts), (bid + ask) / 2)
                        self._quote_add(sym, str(venue), int(ts), bid, ask)
        except OSError:
            return 0
        return n

    def _quote_add(self, symbol: str, venue: str, ts: int, bid: float, ask: float) -> None:
        if not hasattr(self, "_quotes"):
            self._quotes = {}
        self._quotes.setdefault((symbol, venue), _QuoteSeries()).add(float(ts), bid, ask)

    def mid_at(self, symbol: str, venue: str, t_ms: int) -> Optional[float]:
        """A venue's mid price in force at t (its last quote at or before t, at most 10 s old), or None."""
        series = getattr(self, "_quotes", {}).get((symbol, venue))
        if series is None:
            return None
        pts = [p for p in series.window(t_ms, t_ms, lead=1) if p[0] <= t_ms]
        if not pts or t_ms - pts[-1][0] > 10_000:
            return None
        return (pts[-1][1] + pts[-1][2]) / 2

    def quotes(self, symbol: str, start_ms: int, end_ms: int) -> List[Dict[str, Any]]:
        """Every venue's bid/ask for `symbol` between two times (the venue-gap chart for any gap today)."""
        return [{"venue": venue, "points": series.window(start_ms, end_ms)}
                for (sym, venue), series in sorted(getattr(self, "_quotes", {}).items()) if sym == symbol]

    def bars(self, symbol: str, minutes: int) -> Dict[str, Any]:
        if not hasattr(self, "_bars"):
            return {"venue": None, "bars": []}
        candidates = [(venue, b) for (sym, venue), b in self._bars.items() if sym == symbol and b]
        if not candidates:
            return {"venue": None, "bars": []}
        # one venue's prices (mixing venues would add their basis to the line); prefer the fuller one
        venue, bars = max(candidates, key=lambda vb: (len(vb[1]), vb[0] == "truefx"))
        since = int(time.time() * 1000) - minutes * 60_000
        rows = lambda b: [[t, *[round(v, 6) for v in bar[:4]], bar[4]] for t, bar in b.items() if t >= since]
        # every venue too, so a chart can draw both prices (the gap is the distance between them)
        return {"venue": venue, "bars": rows(bars), "by_venue": {v: rows(b) for v, b in sorted(candidates)}}


def episode_durations(rows: Iterable[Dict[str, Any]], tolerance_ms: int) -> Dict[str, float]:
    """Row id -> how long its gap lasted (last minus first detection of the same pair and direction,
    no further apart than the tracker's tolerance). The fallback when the live tracker has no duration:
    rows reloaded from disk after a restart, or a recorded day."""
    open_by_key: Dict[tuple, Dict[str, Any]] = {}
    out: Dict[str, float] = {}
    for r in sorted(rows, key=lambda x: x.get("ts_ms") or 0):
        key = (r.get("pair"), r.get("buy_venue"), r.get("sell_venue"))
        ts = r.get("ts_ms")
        ep = open_by_key.get(key)
        if ep is None or ts - ep["end"] > tolerance_ms:
            ep = open_by_key[key] = {"start": ts, "end": ts, "ids": []}
        ep["end"] = ts
        ep["ids"].append(r.get("id"))
        for oid in ep["ids"]:
            out[oid] = float(ep["end"] - ep["start"])
    return out


def compact_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """The fields the dashboard draws, from a logged opportunity row (the row itself is untouched)."""
    applied = row.get("semantic_applied") or {}
    snapshot = row.get("semantic_snapshot") or {}
    risk = (snapshot.get("risk_channel") or {}) if isinstance(snapshot, dict) else {}
    inputs = risk.get("inputs") or {}
    symbol = (row.get("symbols") or [""])[0]
    final = _f(row.get("confidence_score")) or 0.0
    raw = _f(row.get("raw_confidence_score"))
    pair = pair_name(symbol)
    buy, sell = _f(row.get("buy_price")), _f(row.get("sell_price"))
    gap = _f(row.get("estimated_profit_pips")) or 0.0
    # The detector reports the gap net of the venues' usual offset, while the prices are the raw
    # quotes; the full difference = usual offset + detected gap, so the shown prices add up.
    full = round((sell - buy) / paper_ledger.pip_size(pair), 4) if (buy is not None and sell is not None) else None
    status = snapshot.get("currency_bias_status") if isinstance(snapshot, dict) else None
    age = _f(snapshot.get("currency_bias_age_seconds")) if isinstance(snapshot, dict) else None
    if risk.get("reason") == "no currency-bias data" or status not in (None, "live") or (age is not None and age > 300):
        news_state = "unavailable"        # the news service was down: "no deduction" is not "news calm"
    elif inputs.get("risk_ratio") is None:
        news_state = "learning"
    else:
        news_state = "ok"
    return {
        "id": row.get("id"),
        "ts_ms": int(row.get("timestamp_ms") or time.time() * 1000),
        "pair": pair,
        "buy_venue": venue_of(row.get("buy_source", "")),
        "sell_venue": venue_of(row.get("sell_source", "")),
        "buy_price": buy,
        "sell_price": sell,
        "gap_pips": gap,
        "full_diff_pips": full,
        "usual_gap_pips": round(full - gap, 4) if full is not None else None,
        "news_state": news_state,
        "confidence": final,
        "raw_confidence": raw if raw is not None else final,
        "risk_penalty": _f(applied.get("risk_penalty")) or 0.0,
        "stale_caution": _f(applied.get("stale_caution")) or 0.0,
        "older_leg_age_ms": _f(applied.get("older_leg_age_ms")),
        "applied": bool(applied),
        # what the risk channel saw when the gap appeared (recorded, applied or not)
        "risk_ratio": _f(inputs.get("risk_ratio")),
        "expected_move_bps": _f(inputs.get("expected_move_bps")),
        "release_proximity": inputs.get("release_proximity"),
        "risk_reason": risk.get("reason"),
        "shadow_penalty": _f(risk.get("penalty")) or 0.0,
    }


# ----------------------------------------------------------------------------------------------
# Router
# ----------------------------------------------------------------------------------------------

@dataclass
class UIContext:
    state: UIState
    symbols: Callable[[], Iterable[str]]
    last_ticks: Callable[[], Dict[str, Dict[str, Any]]]
    legs: Callable[[], List[Dict[str, Any]]]                       # same shape as /live/status legs
    feed_status: Callable[[], Dict[str, Any]]
    tick_buffers: Callable[[], Dict[str, Dict[str, Iterable[Dict[str, Any]]]]]
    currency_bias: Callable[[], Awaitable[Dict[str, Any]]]
    bridge: Any
    pairs: Callable[[], Iterable[str]]
    spot_file: Callable[[], Optional[Path]] = lambda: None
    to_pips: Callable[[float, str], float] = lambda diff, symbol: diff * (100 if symbol.endswith("JPY") else 10000)
    opportunities_file: Callable[[], Optional[Path]] = lambda: None
    recordings_root: Callable[[], Optional[Path]] = lambda: None       # one folder per UTC day
    # {"status": "live" | "unavailable" | "never_fetched" | ..., "age_s": seconds since the last good fetch}
    news_health: Callable[[], Dict[str, Any]] = lambda: {}
    episode_tolerance_ms: int = paper_ledger.DEFAULT_TOLERANCE_MS


class _Timer:
    def __init__(self) -> None:
        self.t0 = time.perf_counter()

    def header(self, response: Response, name: str = "app") -> None:
        response.headers["Server-Timing"] = f"{name};dur={(time.perf_counter() - self.t0) * 1000:.2f}"
        response.headers["Cache-Control"] = "no-store"


def build_router(ctx: UIContext) -> APIRouter:
    router = APIRouter(prefix="/ui", tags=["retail-ui"])
    calendar_cache: Dict[str, Any] = {"at": 0.0, "hours": None, "payload": None}
    news_cache: Dict[str, Any] = {"at": 0.0, "limit": None, "payload": None}
    ledger_cache: Dict[str, Any] = {"at": 0.0, "key": None, "episodes": []}
    durations_cache: Dict[str, Any] = {"key": None, "map": {}}
    seeded: Dict[str, Any] = {"task": None}
    folder: Dict[str, Any] = {"task": None}

    async def _fold_forever() -> None:
        while True:
            try:
                ctx.state.fold_ticks(ctx.tick_buffers())
            except Exception:          # display only; try again next round
                pass
            await asyncio.sleep(FOLD_EVERY_S)

    async def _seed() -> bool:
        """False while the feed has no recording yet (the first request can arrive before the live feed
        is set up, e.g. a launcher's readiness check): the next request tries again."""
        try:
            spot = ctx.spot_file()
            if spot is None:
                return False
            await asyncio.to_thread(ctx.state.seed_day_open, spot)
            await asyncio.to_thread(ctx.state.seed_bars, spot)
            await asyncio.to_thread(ctx.state.seed_rows, ctx.opportunities_file())
        except Exception:          # display only: an unreadable recording just means no history
            pass
        return True

    async def _ensure_started() -> None:
        """First /ui request: seed from today's recording (every caller waits for the same seed, so
        the first incremental fetch cannot miss the reloaded rows), then keep folding ticks into bars."""
        task = seeded.get("task")
        retry = task is not None and task.done() and not task.cancelled() and task.result() is False
        if task is None or retry or seeded.get("gen") != ctx.state.generation:
            seeded["gen"] = ctx.state.generation          # first request, or the feed was switched
            seeded["task"] = asyncio.create_task(_seed())
        await asyncio.shield(seeded["task"])
        if folder["task"] is None or folder["task"].done():
            folder["task"] = asyncio.create_task(_fold_forever())

    # -- snapshot -------------------------------------------------------------------------------
    @router.get("/snapshot")
    async def snapshot(response: Response) -> Dict[str, Any]:
        timer = _Timer()
        now_ms = int(time.time() * 1000)
        await _ensure_started()
        try:
            bias = await ctx.currency_bias()
        except Exception:      # the snapshot must not fail because the news side is down
            bias = {}
        bias_pairs = (bias or {}).get("pairs") or {}
        legs = ctx.legs()
        ticks = ctx.last_ticks()
        pairs = []
        next_release = None
        for symbol in ctx.symbols():
            name = pair_name(symbol)
            venues = [{
                "id": leg.get("id"), "venue": venue_of(leg.get("id", "")), "bid": leg.get("bid"), "ask": leg.get("ask"),
                "age_ms": leg.get("age_ms"), "healthy": leg.get("healthy"), "spread_pips": leg.get("spread_pips"),
            } for leg in legs if leg.get("symbol") == symbol]
            tick = ticks.get(symbol) or {}
            mid = reference_mid(venues, _f(tick.get("mid")))
            ctx.state.observe_mid(symbol, mid, now_ms)
            opened = ctx.state.day_open(symbol)
            change_pct = ((mid - opened["mid"]) / opened["mid"] * 100) if (mid and opened) else None
            er = (bias_pairs.get(name) or {}).get("event_risk") or {}
            ratio = _f(er.get("risk_ratio"))
            nr = er.get("next_release") or {}
            if nr.get("minutes") is not None and (next_release is None or nr["minutes"] < next_release["minutes"]):
                next_release = {"pair": name, **nr}
            pairs.append({
                "symbol": symbol, "pair": name, "mid": mid, "venues": venues,
                "open": opened, "change_pct": round(change_pct, 4) if change_pct is not None else None,
                "news": {
                    "ratio": ratio, "level": news_level(ratio),
                    "expected_move_bps": _f(er.get("expected_move_bps")),
                    "normal_move_bps": _f(er.get("baseline_move_bps")),
                    "baseline_items": er.get("baseline_items"), "recent_items": er.get("recent_scored_items"),
                    "release_window": er.get("release_proximity"),
                    "next_release": nr or None, "last_release": er.get("last_release"),
                },
                "spark": _spark(ctx.tick_buffers(), symbol, now_ms),
            })
        recent = [r for r in ctx.state.rows if now_ms - r["ts_ms"] <= 120_000]
        best = max(recent, key=lambda r: (r["confidence"], r["gap_pips"]), default=None)
        if best is not None:
            # the same lagging-venue check as the money view, so the card never values a stale price
            ctx.state.fold_ticks(ctx.tick_buffers())
            cached = ledger_cache.get("episodes") or []
            typical = statistics.median(e["gap_pips"] for e in cached) if cached else None
            one = paper_ledger.flag_lags(paper_ledger.build_episodes([best]), ctx.state.mid_at, typical_gap=typical)
            best = {**best, "lasted_ms": ctx.state.lasted_ms(best["id"]), "lag": one[0]["lag"] if one else None}
        try:
            health = ctx.news_health() or {}
        except Exception:
            health = {}
        out = {
            "as_of": now_ms, "feed": ctx.feed_status(), "pairs": pairs, "best_opportunity": best,
            "next_release": next_release, "news_status": (bias or {}).get("status"),
            "opportunities_today": sum(h["count"] for h in ctx.state.hourly(None)),
            # what the status chips show: real health, never a fixed "Live"
            "prices": {"healthy": sum(1 for leg in legs if leg.get("healthy")), "total": len(legs)},
            "news_service": {"status": health.get("status"),
                             "age_s": round(health["age_s"], 1) if health.get("age_s") is not None else None},
        }
        timer.header(response)
        return out

    # -- opportunities ----------------------------------------------------------------------------
    @router.get("/opportunities")
    async def opportunities(response: Response, pair: Optional[str] = None, limit: int = 1500,
                            minutes: int = 480, since_ms: Optional[int] = None) -> Dict[str, Any]:
        """All rows in the window, or with `since_ms` only the rows newer than that (incremental)."""
        timer = _Timer()
        await _ensure_started()
        want = pair_name(pair) if pair and pair.lower() != "all" else None
        since = int(time.time() * 1000) - max(1, minutes) * 60_000
        if since_ms is not None:
            since = max(since, since_ms + 1)
        rows = [r for r in ctx.state.rows if r["ts_ms"] >= since and (want is None or r["pair"] == want)]
        rows = rows[-max(1, min(limit, 5000)):]
        ring = ctx.state.rows
        key = (len(ring), ring[-1]["id"] if ring else None)
        if durations_cache.get("key") != key:
            durations_cache.update(key=key, map=episode_durations(list(ring), ctx.episode_tolerance_ms))
        fallback = durations_cache["map"]
        rows = [{**r, "lasted_ms": (lambda v: v if v is not None else fallback.get(r["id"]))(ctx.state.lasted_ms(r["id"]))}
                for r in rows]
        lasted = [r["lasted_ms"] for r in rows if r["lasted_ms"] is not None]
        gaps = [r["gap_pips"] for r in rows]
        summary = {
            "count": len(rows),
            "median_gap_pips": round(statistics.median(gaps), 2) if gaps else None,
            "share_lasted_over_1s": round(sum(1 for v in lasted if v >= 1000) / len(lasted), 3) if lasted else None,
            "share_penalised": round(sum(1 for r in rows if r["risk_penalty"] > 0) / len(rows), 3) if rows else None,
            "share_busy_news": round(sum(1 for r in rows if (r["risk_ratio"] or 0) >= BUSY_RATIO) / len(rows), 3) if rows else None,
        }
        out = {"pair": want or "all", "rows": rows, "hourly": ctx.state.hourly(want), "summary": summary}
        timer.header(response)
        return out

    # -- hypothetical P&L ---------------------------------------------------------------------------
    @router.get("/ledger")
    async def ledger(response: Response, minutes: int = 1440, since_ms: Optional[int] = None) -> Dict[str, Any]:
        """One hypothetical trade per gap episode (paper_ledger), per-unit values; fees are applied in
        the browser. With `since_ms`, only episodes still open or started after it (incremental)."""
        timer = _Timer()
        await _ensure_started()
        rows = ctx.state.rows
        key = (len(rows), rows[-1]["id"] if rows else None)
        if ledger_cache["key"] != key or time.time() - ledger_cache["at"] > 5.0:
            ctx.state.fold_ticks(ctx.tick_buffers())        # the last seconds of prices, for the lag check

            def build() -> List[Dict[str, Any]]:
                eps = paper_ledger.build_episodes(list(rows), ctx.episode_tolerance_ms)
                return paper_ledger.flag_lags(eps, ctx.state.mid_at)      # gaps that look like a lagging venue
            episodes = await asyncio.to_thread(build)
            ledger_cache.update(at=time.time(), key=key, episodes=episodes)
        now_ms = int(time.time() * 1000)
        since = now_ms - max(1, min(minutes, 2880)) * 60_000
        episodes = [e for e in ledger_cache["episodes"] if e["start_ms"] >= since]
        if since_ms is not None:
            episodes = [e for e in episodes if e["end_ms"] > since_ms]
        out = {
            "as_of": now_ms, "episodes": episodes, "tolerance_ms": ctx.episode_tolerance_ms,
            "defaults": {"notional": 100_000, "kraken_fee": paper_ledger.KRAKEN_TAKER_FEE,
                         "other_fee": paper_ledger.DEFAULT_OTHER_FEE},
            "detections": sum(1 for r in rows if r["ts_ms"] >= since),
        }
        timer.header(response)
        return out

    # -- a recorded day's hypothetical P&L (weekends and restarts: show the last trading session) --
    day_cache: Dict[str, Any] = {}
    past_quotes: Dict[str, Any] = {}          # one recorded day's quotes, loaded on first use

    def _recorded_days() -> List[Dict[str, Any]]:
        root = ctx.recordings_root()
        if root is None or not root.is_dir():
            return []
        out = []
        for d in root.iterdir():
            f = d / "opportunities.jsonl"
            if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name[7] == "-" and f.is_file():
                out.append({"day": d.name, "bytes": f.stat().st_size})
        return sorted(out, key=lambda x: x["day"], reverse=True)

    @router.get("/ledger/days")
    async def ledger_days(response: Response) -> Dict[str, Any]:
        timer = _Timer()
        out = {"days": await asyncio.to_thread(_recorded_days)}
        timer.header(response)
        return out

    def _load_day(path: Path) -> Dict[str, Any]:
        rows = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(compact_row(json.loads(line)))
                except (ValueError, TypeError, AttributeError):
                    continue
        rows.sort(key=lambda r: r["ts_ms"])
        lasted = episode_durations(rows, ctx.episode_tolerance_ms)
        for r in rows:
            r["lasted_ms"] = lasted.get(r["id"])
        episodes = paper_ledger.build_episodes(rows, ctx.episode_tolerance_ms)
        # the lag check needs that day's prices: loaded once per day (shared with the quotes route)
        if past_quotes.get("day") != path.parent.name:
            past = UIState()
            past.seed_bars(path.parent / "spot.jsonl")
            past_quotes.update(day=path.parent.name, state=past)
        paper_ledger.flag_lags(episodes, past_quotes["state"].mid_at)
        return {"episodes": episodes, "detections": len(rows), "rows": rows}

    async def _day_payload(day: str) -> Optional[Dict[str, Any]]:
        listed = {d["day"]: d for d in await asyncio.to_thread(_recorded_days)}
        if day not in listed:
            return None
        key = (day, listed[day]["bytes"])
        if day_cache.get("key") != key:
            try:
                day_cache.update(key=key, payload=await asyncio.to_thread(_load_day, ctx.recordings_root() / day / "opportunities.jsonl"))
            except OSError:
                day_cache.update(key=key, payload={"episodes": [], "detections": 0, "rows": []})
        return day_cache["payload"]

    @router.get("/opportunities/day/{day}")
    async def opportunities_day(day: str, response: Response, limit: int = 6000) -> Dict[str, Any]:
        """A recorded day's opportunity rows (newest `limit`) and hourly counts: the Opportunities screen
        shows the last trading session when today has no gaps (weekends)."""
        timer = _Timer()
        payload = await _day_payload(day)
        if payload is None:
            timer.header(response)
            return {"day": day, "available": False, "rows": [], "hourly": [], "count": 0}
        rows = payload["rows"]
        tmp = UIState()
        for r in rows:
            tmp._count(r)
        out = {"day": day, "available": True, "rows": rows[-max(1, min(limit, 20000)):], "hourly": tmp.hourly(None, day=day),
               "count": len(rows)}
        timer.header(response)
        return out

    @router.get("/ledger/day/{day}")
    async def ledger_day(day: str, response: Response) -> Dict[str, Any]:
        """Episodes for one recorded UTC day, from its opportunities.jsonl (only listed day names)."""
        timer = _Timer()
        listed = {d["day"]: d for d in await asyncio.to_thread(_recorded_days)}
        if day not in listed:
            timer.header(response)
            return {"day": day, "available": False, "episodes": [], "detections": 0}
        path = ctx.recordings_root() / day / "opportunities.jsonl"
        key = (day, listed[day]["bytes"])
        if day_cache.get("key") != key:
            try:
                day_cache.update(key=key, payload=await asyncio.to_thread(_load_day, path))
            except OSError:
                day_cache.update(key=key, payload={"episodes": [], "detections": 0, "rows": []})
        payload = day_cache["payload"]
        out = {"day": day, "available": True, "episodes": payload["episodes"], "detections": payload["detections"]}
        timer.header(response)
        return out

    # -- prices -----------------------------------------------------------------------------------
    @router.get("/prices/{symbol:path}")
    async def prices(symbol: str, response: Response, seconds: int = 120) -> Dict[str, Any]:
        timer = _Timer()
        sym = symbol.replace("/", "").upper()
        since = int(time.time() * 1000) - max(5, min(seconds, 900)) * 1000
        series = []
        for source_id, by_symbol in (ctx.tick_buffers() or {}).items():
            buf = by_symbol.get(sym)
            if not buf:
                continue
            pts = [[t["time_ms"], t["bid"], t["ask"]] for t in list(buf) if t.get("time_ms", 0) >= since]
            series.append({"source": source_id, "venue": venue_of(source_id), "points": pts})
        out = {"symbol": sym, "pair": pair_name(sym), "seconds": seconds, "series": series}
        timer.header(response)
        return out

    # -- one-minute bars ----------------------------------------------------------------------------
    @router.get("/bars/{symbol:path}")
    async def bars(symbol: str, response: Response, minutes: int = 480) -> Dict[str, Any]:
        timer = _Timer()
        await _ensure_started()
        ctx.state.fold_ticks(ctx.tick_buffers())       # include the last few seconds
        sym = symbol.replace("/", "").upper()
        out = {"symbol": sym, "pair": pair_name(sym), **ctx.state.bars(sym, max(1, min(minutes, 1440)))}
        timer.header(response)
        return out

    # -- both venues' quotes around a moment --------------------------------------------------------
    @router.get("/quotes/{symbol:path}")
    async def quotes(symbol: str, response: Response, from_ms: int, to_ms: int, day: Optional[str] = None) -> Dict[str, Any]:
        """Bid/ask of every venue for one pair between two times (at most 15 minutes), from today's
        recording and the live tick buffers, so any gap on screen can show its two prices crossing.
        With `day` (a listed recorded day), from that day's recording instead."""
        timer = _Timer()
        sym = symbol.replace("/", "").upper()
        to_ms = max(to_ms, from_ms)
        from_ms = max(from_ms, to_ms - 15 * 60_000)
        if day:
            listed = {d["day"] for d in await asyncio.to_thread(_recorded_days)}
            series = []
            if day in listed:
                if past_quotes.get("day") != day:
                    past = UIState()
                    await asyncio.to_thread(past.seed_bars, ctx.recordings_root() / day / "spot.jsonl")
                    past_quotes.update(day=day, state=past)
                series = past_quotes["state"].quotes(sym, from_ms, to_ms)
            out = {"symbol": sym, "pair": pair_name(sym), "day": day, "series": series}
            timer.header(response)
            return out
        await _ensure_started()
        ctx.state.fold_ticks(ctx.tick_buffers())
        out = {"symbol": sym, "pair": pair_name(sym), "series": ctx.state.quotes(sym, from_ms, to_ms)}
        timer.header(response)
        return out

    # -- calendar ---------------------------------------------------------------------------------
    @router.get("/calendar")
    async def calendar(response: Response, hours: int = 168, past_hours: int = 0) -> Dict[str, Any]:
        """Upcoming releases; with `past_hours`, also those already out (for "what happened")."""
        timer = _Timer()
        hours = max(1, min(hours, 168))
        past_hours = max(0, min(past_hours, 168))
        fresh = time.time() - calendar_cache["at"] < CALENDAR_TTL_S and calendar_cache["hours"] == (hours, past_hours)
        if not fresh:
            try:
                payload = await asyncio.to_thread(
                    ctx.bridge._fetch_json, "/calendar/upcoming",
                    {"currencies": ",".join(CURRENCIES), "hours": hours, "past_hours": past_hours}, record=False)
                calendar_cache.update(at=time.time(), hours=(hours, past_hours), payload={"available": True, **payload})
            except Exception as exc:     # never raise at the REST boundary
                stale = calendar_cache["payload"]
                calendar_cache.update(at=time.time(), hours=(hours, past_hours), payload=(
                    {**stale, "stale": True} if stale else
                    {"available": False, "releases": [], "detail": f"calendar unavailable: {exc}"}))
        out = calendar_cache["payload"]
        timer.header(response)
        return out

    # -- news -------------------------------------------------------------------------------------
    @router.get("/news")
    async def news(response: Response, limit: int = 80) -> Dict[str, Any]:
        timer = _Timer()
        # the heaviest /ui route (merges every pair's history and tags currencies); news changes
        # on a scale of minutes, so a short cache serves every open tab from one computation
        if time.time() - news_cache["at"] < NEWS_TTL_S and news_cache["limit"] == limit:
            timer.header(response, "cache")
            return news_cache["payload"]
        try:
            bias = await ctx.currency_bias()
        except Exception:
            bias = {}
        baselines = {p: _f(((v or {}).get("event_risk") or {}).get("baseline_move_bps"))
                     for p, v in ((bias or {}).get("pairs") or {}).items()}
        items = await asyncio.to_thread(_merged_news, ctx, max(10, min(limit, 300)), baselines)
        now_ms = int(time.time() * 1000)
        # FX headlines only: most of the feed is general business news (about 4 in 5 items). Counted at
        # publication time when the feed gives one: a restart re-delivers the feed's backlog, which
        # counted at arrival made a fake "much busier" spike.
        # Only headlines that carry a publication time: the rest are dated by arrival, and a start-up
        # reads every feed's backlog at once, which made a one-bar "much busier" spike.
        stamps = [it["published_ms"] for it in items if it.get("published_ms") and it.get("level") != "not_fx"]
        pulse = [0] * 24      # FX headlines per 5 minutes over the last 2 hours, oldest first
        for ts in stamps:
            age = now_ms - ts
            if 0 <= age < 7_200_000:
                pulse[23 - int(age // 300_000)] += 1
        out = {
            "items": items,
            "counts": {"last_5_min": sum(1 for t in stamps if now_ms - t < 300_000),
                       "last_30_min": sum(1 for t in stamps if now_ms - t < 1_800_000),
                       "pulse_5min_2h": pulse},
            "pairs": {p: {"ratio": _f(((v or {}).get("event_risk") or {}).get("risk_ratio")),
                          "level": news_level(_f(((v or {}).get("event_risk") or {}).get("risk_ratio")))}
                      for p, v in ((bias or {}).get("pairs") or {}).items()},
        }
        news_cache.update(at=time.time(), limit=limit, payload=out)
        timer.header(response)
        return out

    return router


def _spark(buffers: Dict[str, Dict[str, Iterable[Dict[str, Any]]]], symbol: str, now_ms: int,
           points: int = 40, window_ms: int = 480_000) -> List[float]:
    """Mid price, one value per bucket over the last 8 minutes (first venue with data)."""
    for by_symbol in (buffers or {}).values():
        buf = by_symbol.get(symbol)
        if not buf:
            continue
        ticks = [t for t in list(buf) if now_ms - t.get("time_ms", 0) <= window_ms]
        if len(ticks) < 2:
            continue
        step = max(1, len(ticks) // points)
        return [round(float(t["mid"]), 6) for t in ticks[::step]][-points:]
    return []


def _merged_news(ctx: UIContext, limit: int, baselines: Dict[str, Optional[float]]) -> List[Dict[str, Any]]:
    """One entry per headline across all pairs, newest first, with every pair's score."""
    merged: Dict[str, Dict[str, Any]] = {}
    for pair in ctx.pairs():
        try:
            history = ctx.bridge.get_analysis_history(pair, limit).get("items", [])
        except Exception:
            history = []
        for item in history:
            feed = item.get("feed") or {}
            # one entry per headline: feeds re-issue the same story under new ids
            key = " ".join(str(feed.get("headline") or item.get("event_id") or "").lower().split())
            entry = merged.get(key)
            if entry is None:
                entry = merged[key] = {
                    "id": item.get("event_id"), "headline": feed.get("headline"),
                    "source": str(feed.get("source") or "").replace("RSS (", "").rstrip(")"),
                    "url": feed.get("url"), "received_at": feed.get("timestamp"),
                    "received_ms": _iso_ms(feed.get("timestamp")),
                    "published_at": feed.get("publisher_time"), "published_ms": _iso_ms(feed.get("publisher_time")),
                    "sentiment": _f(item.get("sentiment_score")), "confidence": _f(item.get("confidence")),
                    "drivers": [d.get("label") for d in (item.get("key_drivers") or [])][:3],
                    "affected": item.get("affected_symbols") or [], "pairs": {}, "release": None,
                }
            for p, score in (item.get("pair_scores") or {}).items():
                if p in entry["pairs"]:
                    continue
                exp = _f(score.get("expected_move_bps"))
                if exp is None and _f(score.get("magnitude")) is not None:
                    exp = abs(_f(score.get("magnitude"))) * 1e4
                base = baselines.get(p)
                ratio = round(exp / base, 2) if (exp is not None and base) else None
                entry["pairs"][p] = {"expected_move_bps": round(exp, 2) if exp is not None else None,
                                     "ratio_to_normal": ratio, "basis": score.get("basis"),
                                     "priced_in": score.get("priced_in"),
                                     "post_arrival_move_bps": _f(score.get("post_arrival_move_bps"))}
                rel = score.get("release")
                if rel and entry["release"] is None:
                    entry["release"] = {**rel, "priced_in": score.get("priced_in")}
    items = sorted(merged.values(), key=lambda e: e.get("received_ms") or 0, reverse=True)[:limit]
    for it in items:
        # The text model scores every pair for every headline, so which currencies a headline is
        # about comes from the research tagger (the same one the study used), not from the scores.
        currencies = [c for c in _tag_currencies(it.get("headline") or "") if c in CURRENCIES]
        # macro-data headlines name a country, not a currency ("US Employers Unexpectedly Cut 6,000 Jobs,
        # Unemployment Falls" on 4 Dec): the news service already counts them for that currency's risk
        # (currency_bias_tracker.macro_currencies), so the labels use the same rule
        extra = macro_currencies(it.get("headline") or "")
        if it["release"] and it["release"].get("release_currency") in CURRENCIES:
            extra.add(it["release"]["release_currency"])
        if extra - set(currencies):
            currencies = sorted(set(currencies) | (extra & set(CURRENCIES)))
        it["currencies"] = currencies
        it["relevant_pairs"] = [p for p in it["pairs"] if set(p.split("/")) & set(currencies)]
        ratios = [it["pairs"][p]["ratio_to_normal"] for p in it["relevant_pairs"]
                  if it["pairs"][p]["ratio_to_normal"] is not None]
        top = max(ratios) if ratios else None
        it["top_ratio"] = top
        it["level"] = "release" if it["release"] else ("not_fx" if not currencies else news_level(top))
        it["delay_ms"] = (it["received_ms"] - it["published_ms"]) if (it["received_ms"] and it["published_ms"]) else None
    return items


# Mirror of services/semantic/src/market/currency_bias_tracker.py (MACRO_TERMS, COUNTRY_CURRENCY,
# macro_currencies): a macro indicator plus a country names that country's currency. Kept identical, so
# the labels on screen agree with what the risk channel counts.
_MACRO_TERMS = re.compile(
    r"\b(cpi|ppi|pmi|pce|gdp|inflation|payrolls?|non-farm|nonfarm|jobless claims|unemployment|employment change|"
    r"retail sales|trade balance|trade deficit|trade surplus|current account|industrial production|"
    r"consumer confidence|consumer sentiment|business confidence|ifo|zew|tankan|housing starts|durable goods|"
    r"international transactions|rate decision|interest rates?|rate cut|rate hike|monetary policy)\b",
    re.IGNORECASE)
_COUNTRY_CURRENCY = tuple((re.compile(pattern, flags), code) for pattern, flags, code in (
    (r"\bU\.?S\.?\b|\bUnited States\b|\bAmerican?\b", 0, "USD"),
    (r"\b(euro area|euro zone|germany|german|france|french|italy|italian|spain|spanish)\b", re.IGNORECASE, "EUR"),
    (r"\bU\.?K\.?\b|\b(britain|british|united kingdom)\b", re.IGNORECASE, "GBP"),
    (r"\b(japan|japanese|tokyo)\b", re.IGNORECASE, "JPY"),
    (r"\b(switzerland|swiss)\b", re.IGNORECASE, "CHF"),
    (r"\b(india|indian)\b", re.IGNORECASE, "INR"),
))


def macro_currencies(text: str) -> set:
    """Currencies of the countries a macro-data headline names (empty if it names no indicator)."""
    if not _MACRO_TERMS.search(text or ""):
        return set()
    return {code for pattern, code in _COUNTRY_CURRENCY if pattern.search(text)}


def _tag_currencies(text: str) -> List[str]:
    try:
        from research.data.tagging import tag_currencies
    except Exception:        # research package absent: no tagging rather than a failed route
        return []
    try:
        return tag_currencies(text)
    except Exception:
        return []
