"""Tradable cross-venue gaps: Kraken vs Dukascopy, net of fees (offline; no live behaviour changes).

The paper's existing "arbitrage" numbers compare Kraken with TrueFX, an indicative feed whose prices
cannot be traded. This module replaces the TrueFX leg with Dukascopy ticks (bid and ask, downloadable
.bi5 files) and measures only crosses that are executable on both venues:

  * clocks are aligned per session and pair by maximising the correlation of 1-second mid changes;
  * a cross exists when one venue's bid exceeds the other venue's ask and both quotes are younger than
    --max-age-ms (250, 1000 and 3000 are run);
  * crosses are grouped into episodes (same pair and direction, at most 3000 ms apart) and valued at the
    first observation, with two fee scenarios (retail and institutional, marked ASSUMED below);
  * persistence is checked at +1 s, +2 s and +5 s; and every old TrueFX-based "gap" is checked against
    an executable Kraken-Dukascopy cross within +/-1 s in the same direction.

The report also prints per-venue spread quality and the mean Kraken-minus-Dukascopy mid (the venue basis):
a near-constant offset explains most "crosses" and is not the same thing as a fleeting dislocation.

Run:
    python -m research.tradable_venue --session C:\\dev\\Forex-Arbitrage\\research\\recordings\\2026-11-17
    python -m research.tradable_venue --replay arbex-web/public/replays/busy-eurusd-2026-11-26.json
    python -m research.tradable_venue --summary --out research/paper/TRADABLE_VENUE_RESULTS.md
"""
from __future__ import annotations

import argparse
import bisect
import json
import lzma
import math
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Sequence

import numpy as np

from backend.server.paper_ledger import (
    DEFAULT_TOLERANCE_MS,
    notional_usd_per_unit,
    pip_size,
    trade_value,
    usd_per_quote,
)

ARTIFACTS = Path(__file__).resolve().parent / "artifacts"
CACHE = Path(__file__).resolve().parent / "cache" / "dukascopy"
PAPER = Path(__file__).resolve().parent / "paper"

POINT = 1e-5
JPY_POINT = 1e-3
DUKASCOPY_URL = ("https://datafeed.dukascopy.com/datafeed/{pair}/{year:04d}/{month0:02d}/{day:02d}/"
                 "{hour:02d}h_ticks.bi5")

# ----------------------------------------------------------------------------------------------------
# Fees and notional. Both fee sets are ASSUMED (from the task brief) and must be verified by the
# authors before any number here is quoted as a cost estimate.
# ----------------------------------------------------------------------------------------------------
NOTIONAL_BASE = 1_000_000.0          # 1M units of the base currency, as in backend/server/paper_ledger.py
RETAIL_KRAKEN_FEE = 0.0020           # ASSUMED: 0.20% of notional per leg (Kraken entry tier on FX)
RETAIL_DUKASCOPY_FEE = 0.000035      # ASSUMED: 0.0035% per leg (~$35 per $1M)
INSTITUTIONAL_FEE = 0.000005         # ASSUMED: 0.0005% per leg (~$5 per $1M), both venues

FEE_SCENARIOS: dict[str, dict[str, float]] = {
    "retail": {"kraken": RETAIL_KRAKEN_FEE, "other": RETAIL_DUKASCOPY_FEE},
    "institutional": {"kraken": INSTITUTIONAL_FEE, "other": INSTITUTIONAL_FEE},
}

MAX_AGE_VALUES = (250, 1000, 3000)
LAG_RANGE_MS = 5000
LAG_STEP_MS = 10
LAG_SENSITIVITY_MS = 250
GRID_MS = 1000
OLD_GAP_WINDOW_MS = 1000
PERSISTENCE_HORIZONS_MS = (1000, 2000, 5000)
MIN_LAG_POINTS = 30

BUY_KRAKEN = "buy_kraken_sell_dukascopy"
BUY_DUKA = "buy_dukascopy_sell_kraken"

_BI5_RECORD = struct.Struct(">IIIff")    # ms offset from the hour, ask points, bid points, ask vol, bid vol

_REQUEST_LOCK = threading.Lock()
_LAST_REQUEST = 0.0
_MIN_REQUEST_INTERVAL_S = 1.5
_DOWNLOAD_UA = "Mozilla/5.0"     # Dukascopy sheds load on unknown user agents (see intraday_pipeline)


class _ThrottleGate:
    """Shared pause: a 429/503/connection reset pauses every worker, not just the failing one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._resume_at = 0.0

    def hold(self, seconds: float) -> None:
        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + seconds)

    def wait(self) -> None:
        while True:
            with self._lock:
                remaining = self._resume_at - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 5.0))


_GATE = _ThrottleGate()


# ----------------------------------------------------------------------------------------------------
# Dukascopy ticks
# ----------------------------------------------------------------------------------------------------

class Quote(NamedTuple):
    """One two-sided quote on the analysis clock (ms UTC epoch)."""
    ts_ms: int
    bid: float
    ask: float
    bid_qty: float | None = None
    ask_qty: float | None = None


class Cross(NamedTuple):
    ts_ms: int
    pair: str
    direction: str
    buy_venue: str
    sell_venue: str
    buy_price: float
    sell_price: float
    size_pips: float
    kraken_top_qty: float | None


@dataclass
class Episode:
    pair: str
    direction: str
    buy_venue: str
    sell_venue: str
    start_ms: int
    end_ms: int
    first: Cross
    detections: int = 1
    observations: list[Cross] = field(default_factory=list)


def dukascopy_point(pair: str) -> float:
    return JPY_POINT if "JPY" in pair else POINT


def parse_bi5_ticks(raw: bytes, hour_start_ms: int, *, point: float = POINT) -> list[Quote]:
    """Decode a Dukascopy .bi5 hour into full (ts, bid, ask, bid_vol, ask_vol) ticks.

    Every record is big-endian: uint32 ms offset from the hour, uint32 ask points, uint32 bid points,
    float32 ask volume, float32 bid volume. `bid_qty`/`ask_qty` carry the raw Dukascopy volumes.
    """
    payload = lzma.decompress(raw)
    ticks: list[Quote] = []
    for offset in range(0, len(payload) - _BI5_RECORD.size + 1, _BI5_RECORD.size):
        ms, ask_points, bid_points, ask_vol, bid_vol = _BI5_RECORD.unpack_from(payload, offset)
        ticks.append(Quote(hour_start_ms + ms, bid_points * point, ask_points * point,
                           float(bid_vol), float(ask_vol)))
    return ticks


def hour_start_ms(when_ms: int) -> int:
    return (when_ms // 3_600_000) * 3_600_000


def _throttle() -> None:
    """Space request starts at least _MIN_REQUEST_INTERVAL_S apart (polite, <=4 workers)."""
    global _LAST_REQUEST
    with _REQUEST_LOCK:
        wait = _MIN_REQUEST_INTERVAL_S - (time.monotonic() - _LAST_REQUEST)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST = time.monotonic()


def _download(url: str, *, attempts: int = 10) -> bytes:
    """Politely download one file; 429/503/connection failures pause every worker and back off."""
    last: Exception | None = None
    for attempt in range(attempts):
        _GATE.wait()
        _throttle()
        try:
            request = urllib.request.Request(url, headers={"user-agent": _DOWNLOAD_UA})
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"dukascopy HTTP {exc.code} for {url}") from exc
            retry_after = (exc.headers or {}).get("Retry-After")
            delay = float(retry_after) if retry_after else min(60.0, 5.0 * (2 ** min(attempt, 4)))
            _GATE.hold(delay)
            print(f"dukascopy HTTP {exc.code} for {url}; pausing downloads {delay:.0f}s", file=sys.stderr)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            delay = min(60.0, 5.0 * (2 ** min(attempt, 4)))
            _GATE.hold(delay)
            print(f"dukascopy error for {url}: {exc}; pausing downloads {delay:.0f}s", file=sys.stderr)
    raise RuntimeError(f"dukascopy download failed after {attempts} attempts: {url}: {last}")


def cache_path(pair: str, hour_ms: int) -> Path:
    hour = datetime.fromtimestamp(hour_ms / 1000, UTC)
    return (CACHE / pair.replace("/", "").upper() / f"{hour.year:04d}" / f"{hour.month - 1:02d}"
            / f"{hour.day:02d}" / f"{hour.hour:02d}h_ticks.bi5")


def fetch_hour(pair: str, hour_ms: int) -> list[Quote]:
    """One cached hour of Dukascopy ticks. Network only on a cache miss."""
    path = cache_path(pair, hour_ms)
    if path.exists():
        raw = path.read_bytes()
    else:
        hour = datetime.fromtimestamp(hour_ms / 1000, UTC)
        url = DUKASCOPY_URL.format(pair=pair.replace("/", "").upper(), year=hour.year,
                                   month0=hour.month - 1, day=hour.day, hour=hour.hour)
        raw = _download(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    if not raw:
        return []
    return parse_bi5_ticks(raw, hour_ms, point=dukascopy_point(pair))


def load_dukascopy(pair: str, start_ms: int, end_ms: int, *, margin_ms: int = 60_000) -> list[Quote]:
    """All cached/downloaded Dukascopy ticks covering [start, end] with a margin, sorted by time."""
    first = hour_start_ms(start_ms - margin_ms)
    last = hour_start_ms(end_ms + margin_ms)
    hours = list(range(first, last + 1, 3_600_000))
    ticks: list[Quote] = []
    # Individual hour files are independent; four downloads at a time keeps the public feed polite.
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(hours)))) as pool:
        for part in pool.map(lambda h: fetch_hour(pair, h), hours):
            ticks.extend(part)
    ticks.sort(key=lambda q: q.ts_ms)
    return ticks


# ----------------------------------------------------------------------------------------------------
# Clock alignment
# ----------------------------------------------------------------------------------------------------

def _mids(quotes: Sequence[Quote]) -> np.ndarray:
    return np.array([(q.bid + q.ask) / 2.0 for q in quotes], dtype=float)


def estimate_lag(kraken: Sequence[Quote], duka: Sequence[Quote], *, max_lag_ms: int = LAG_RANGE_MS,
                 step_ms: int = LAG_STEP_MS, grid_ms: int = GRID_MS,
                 min_points: int = MIN_LAG_POINTS) -> dict[str, Any]:
    """Lag (ms) added to Dukascopy timestamps to put them on the Kraken (local receive) clock.

    Searches -max_lag..+max_lag in `step_ms` steps and returns the lag that maximises the Pearson
    correlation of 1-second mid-price changes on the shared grid, with that correlation and the
    number of grid points used.
    """
    if len(kraken) < 2 or len(duka) < 2:
        return {"lag_ms": 0, "correlation": 0.0, "points": 0}
    k_ts = np.array([q.ts_ms for q in kraken], dtype=np.int64)
    d_ts = np.array([q.ts_ms for q in duka], dtype=np.int64)
    k_mid, d_mid = _mids(kraken), _mids(duka)

    lo = max(int(k_ts[0]), int(d_ts[0]) + max_lag_ms)
    hi = min(int(k_ts[-1]), int(d_ts[-1]) - max_lag_ms)
    if hi - lo < min_points * grid_ms:
        lo = max(int(k_ts[0]), int(d_ts[0]))
        hi = min(int(k_ts[-1]), int(d_ts[-1]))
    if hi <= lo:
        return {"lag_ms": 0, "correlation": 0.0, "points": 0}
    grid = np.arange(lo, hi + 1, grid_ms, dtype=np.int64)

    def asof_mid(ts: np.ndarray, mid: np.ndarray, at: np.ndarray) -> np.ndarray:
        idx = np.searchsorted(ts, at, side="right") - 1
        valid = idx >= 0
        out = np.full(at.shape, np.nan, dtype=float)
        out[valid] = mid[idx[valid]]
        return out

    k_now = asof_mid(k_ts, k_mid, grid)
    k_prev = asof_mid(k_ts, k_mid, grid - grid_ms)
    k_change = k_now - k_prev

    best_lag, best_corr, best_points = 0, -math.inf, 0
    for lag in range(-max_lag_ms, max_lag_ms + 1, step_ms):
        # A Dukascopy tick stamped t_d is aligned at t_d + lag, so at Kraken time t we look up t - lag.
        d_now = asof_mid(d_ts, d_mid, grid - lag)
        d_prev = asof_mid(d_ts, d_mid, grid - lag - grid_ms)
        d_change = d_now - d_prev
        mask = np.isfinite(k_change) & np.isfinite(d_change)
        n = int(mask.sum())
        if n < min_points:
            continue
        a, b = k_change[mask], d_change[mask]
        if a.std() == 0 or b.std() == 0:
            continue
        corr = float(np.corrcoef(a, b)[0, 1])
        if math.isfinite(corr) and (corr > best_corr or
                                    (corr == best_corr and abs(lag) < abs(best_lag))):
            best_lag, best_corr, best_points = int(lag), corr, n
    if not math.isfinite(best_corr):
        return {"lag_ms": 0, "correlation": 0.0, "points": 0}
    return {"lag_ms": best_lag, "correlation": round(best_corr, 6), "points": best_points}


# ----------------------------------------------------------------------------------------------------
# Executable crosses and episodes
# ----------------------------------------------------------------------------------------------------

def _asof_fast(ts_list: Sequence[int], quotes: Sequence[Quote], ts: int) -> Quote | None:
    idx = bisect.bisect_right(ts_list, ts) - 1
    return quotes[idx] if idx >= 0 else None


def detect_crosses(pair: str, kraken: Sequence[Quote], duka: Sequence[Quote], *, lag_ms: int = 0,
                   max_age_ms: int = 1000) -> list[Cross]:
    """Every quote update at which a two-sided, executable Kraken-Dukascopy cross exists.

    Dukascopy timestamps are shifted by `lag_ms`; both quotes must be strictly younger than
    `max_age_ms`. The returned list is in time order.
    """
    if not kraken or not duka:
        return []
    k_ts = [q.ts_ms for q in kraken]
    d_ts = [q.ts_ms for q in duka]
    pip = pip_size(pair)
    events = sorted(set(k_ts) | {t + lag_ms for t in d_ts})
    crosses: list[Cross] = []
    for t in events:
        k = _asof_fast(k_ts, kraken, t)
        d = _asof_fast(d_ts, duka, t - lag_ms)
        if k is None or d is None:
            continue
        d_aligned = d.ts_ms + lag_ms
        if t - k.ts_ms >= max_age_ms or t - d_aligned >= max_age_ms:
            continue
        if k.bid > d.ask:
            # Buy Dukascopy at its ask, sell Kraken at its bid.
            crosses.append(Cross(t, pair, BUY_DUKA, "dukascopy", "kraken", d.ask, k.bid,
                                 (k.bid - d.ask) / pip, k.bid_qty))
        elif d.bid > k.ask:
            # Buy Kraken at its ask, sell Dukascopy at its bid.
            crosses.append(Cross(t, pair, BUY_KRAKEN, "kraken", "dukascopy", k.ask, d.bid,
                                 (d.bid - k.ask) / pip, k.ask_qty))
    return crosses


def group_episodes(crosses: Iterable[Cross], tolerance_ms: int = DEFAULT_TOLERANCE_MS) -> list[Episode]:
    """One episode per run of same pair/direction crosses no more than `tolerance_ms` apart."""
    open_by_key: dict[tuple[str, str], Episode] = {}
    episodes: list[Episode] = []
    for cross in crosses:
        key = (cross.pair, cross.direction)
        episode = open_by_key.get(key)
        if episode is not None and cross.ts_ms - episode.end_ms <= tolerance_ms:
            episode.end_ms = cross.ts_ms
            episode.detections += 1
            episode.observations.append(cross)
            continue
        episode = Episode(cross.pair, cross.direction, cross.buy_venue, cross.sell_venue,
                          cross.ts_ms, cross.ts_ms, cross, 1, [cross])
        open_by_key[key] = episode
        episodes.append(episode)
    return episodes


# ----------------------------------------------------------------------------------------------------
# Valuation
# ----------------------------------------------------------------------------------------------------

def episode_pnl(episode: Episode, *, notional: float = NOTIONAL_BASE,
                fees: Mapping[str, float] | None = None) -> dict[str, float]:
    """Gross, costs and net in USD for an episode valued at its first observation."""
    first = episode.first
    buy, sell = first.buy_price, first.sell_price
    mid = (buy + sell) / 2.0
    row = {
        "buy_venue": episode.buy_venue,
        "sell_venue": episode.sell_venue,
        "gross_usd_per_unit": (sell - buy) * usd_per_quote(episode.pair, mid),
        "notional_usd_per_unit": notional_usd_per_unit(episode.pair, mid),
    }
    fees = fees or FEE_SCENARIOS["retail"]
    return trade_value(row, notional=notional, kraken_fee=fees["kraken"], other_fee=fees["other"])


def capped_notional(episode: Episode) -> float | None:
    """Fillable base-currency size: the $1M notional capped by Kraken's top-of-book quantity."""
    qty = episode.first.kraken_top_qty
    if qty is None or not math.isfinite(qty) or qty <= 0:
        return None
    return min(NOTIONAL_BASE, float(qty))


def _pips_summary(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p90": None, "max": None}
    array = np.array(values, dtype=float)
    return {"n": int(len(array)), "median": round(float(np.median(array)), 6),
            "p90": round(float(np.quantile(array, 0.90)), 6), "max": round(float(array.max()), 6)}


def _spread_summary(quotes: Sequence[Quote], pip: float) -> dict[str, Any] | None:
    spreads = sorted((q.ask - q.bid) / pip for q in quotes if q.ask > q.bid)
    if not spreads:
        return None
    array = np.array(spreads, dtype=float)
    return {"n": int(len(array)), "median": round(float(np.median(array)), 2),
            "p10": round(float(np.quantile(array, 0.10)), 2),
            "p90": round(float(np.quantile(array, 0.90)), 2)}


def quote_quality(pair: str, kraken: Sequence[Quote], duka: Sequence[Quote]) -> dict[str, Any]:
    """Median quoted spreads per venue, plus how often Kraken's book is implausibly wide.

    A recorded Kraken book that is far wider than Dukascopy's for most quotes is a feed defect, not
    market structure; the crosses and lag estimate for that pair cannot be read.
    """
    pip = pip_size(pair)
    kraken_spreads = _spread_summary(kraken, pip)
    duka_spreads = _spread_summary(duka, pip)
    wide_share = None
    if kraken and duka_spreads and duka_spreads["median"] > 0:
        threshold = 10.0 * duka_spreads["median"]
        wide_share = round(sum(1 for q in kraken if (q.ask - q.bid) / pip > threshold) / len(kraken), 4)
    return {"kraken": kraken_spreads, "dukascopy": duka_spreads,
            "kraken_share_over_10x_dukascopy": wide_share}


def venue_basis(pair: str, kraken: Sequence[Quote], duka: Sequence[Quote], *, lag_ms: int,
                tolerance_ms: int = 1000) -> dict[str, Any]:
    """Kraken minus Dukascopy mid, in pips, for lag-adjusted joins within `tolerance_ms`.

    A small standard deviation around a non-zero mean is a stable level offset (a venue basis or a
    feed/markup artifact), not a series of fleeting dislocations.
    """
    if not kraken or not duka:
        return {"n": 0, "mean_pips": None, "sd_pips": None,
                "first_half_mean_pips": None, "second_half_mean_pips": None}
    pip = pip_size(pair)
    duka_ts = [q.ts_ms for q in duka]
    duka_mid = [(q.bid + q.ask) / 2.0 for q in duka]
    diffs: list[float] = []
    for quote in kraken:
        target = quote.ts_ms - lag_ms
        index = bisect.bisect_right(duka_ts, target) - 1
        if index >= 0 and target - duka_ts[index] <= tolerance_ms:
            diffs.append(((quote.bid + quote.ask) / 2.0 - duka_mid[index]) / pip)
    if not diffs:
        return {"n": 0, "mean_pips": None, "sd_pips": None,
                "first_half_mean_pips": None, "second_half_mean_pips": None}
    array = np.array(diffs, dtype=float)
    half = max(1, len(array) // 2)
    return {"n": int(len(array)),
            "mean_pips": round(float(array.mean()), 2),
            "sd_pips": round(float(array.std()), 2),
            "first_half_mean_pips": round(float(array[:half].mean()), 2),
            "second_half_mean_pips": round(float(array[half:].mean()), 2)}


def _fee_summary(episodes: Sequence[Episode], scenario: str) -> dict[str, Any]:
    fees = FEE_SCENARIOS[scenario]
    gross = costs = net = profitable_net = capped_net = 0.0
    profitable = capped_episodes = 0
    for episode in episodes:
        value = episode_pnl(episode, fees=fees)
        gross += value["gross"]
        costs += value["costs"]
        net += value["net"]
        if value["net"] > 0:
            profitable += 1
            profitable_net += value["net"]
        capped = capped_notional(episode)
        if capped is not None:
            capped_episodes += 1
            capped_net += episode_pnl(episode, notional=capped, fees=fees)["net"]
    return {
        "scenario": scenario,
        "fees_per_leg": {"kraken": fees["kraken"], "dukascopy": fees["other"]},
        "episodes": len(episodes),
        "gross_usd": round(gross, 2),
        "costs_usd": round(costs, 2),
        "net_usd": round(net, 2),
        "profitable_episodes": profitable,
        "profitable_net_usd": round(profitable_net, 2),
        "capped_episodes": capped_episodes,
        "capped_net_usd": round(capped_net, 2),
    }


def persistence(episodes: Sequence[Episode], kraken: Sequence[Quote], duka: Sequence[Quote], *,
                lag_ms: int, join_window_ms: int = DEFAULT_TOLERANCE_MS,
                horizons_ms: Sequence[int] = PERSISTENCE_HORIZONS_MS) -> dict[str, dict[str, Any]]:
    """Share of episodes whose cross still exists +1 s, +2 s, +5 s after first observation.

    The re-join uses a fixed `join_window_ms` (the episode tolerance), not the cross-age setting: the
    question is whether the cross is still there, not whether a quote happened to arrive just before
    the horizon.
    """
    if not kraken or not duka:
        return {f"{h // 1000}s": {"share": None, "persisted": 0, "available": 0} for h in horizons_ms}
    k_ts = [q.ts_ms for q in kraken]
    d_ts = [q.ts_ms for q in duka]
    data_end = max(k_ts[-1], d_ts[-1] + lag_ms)
    out: dict[str, dict[str, Any]] = {}
    for horizon in horizons_ms:
        available = persisted = 0
        for episode in episodes:
            at = episode.start_ms + horizon
            if at > data_end:
                continue
            available += 1
            k = _asof_fast(k_ts, kraken, at)
            d = _asof_fast(d_ts, duka, at - lag_ms)
            if k is None or d is None:
                continue
            if at - k.ts_ms >= join_window_ms or at - (d.ts_ms + lag_ms) >= join_window_ms:
                continue
            if episode.direction == BUY_DUKA and k.bid > d.ask:
                persisted += 1
            elif episode.direction == BUY_KRAKEN and d.bid > k.ask:
                persisted += 1
        out[f"{horizon // 1000}s"] = {
            "share": round(persisted / available, 4) if available else None,
            "persisted": persisted, "available": available,
        }
    return out


def old_gap_overlap(old_gaps: Sequence[Mapping[str, Any]], crosses_by_key: Mapping[tuple[str, str], Sequence[Cross]],
                    *, analysed_pairs: Iterable[str] = (), window_ms: int = OLD_GAP_WINDOW_MS) -> dict[str, Any]:
    """Share of old TrueFX gaps with an executable Kraken-Dukascopy cross within +/-window_ms.

    Direction is the side Kraken is on: an old gap buying Kraken maps to buying Kraken and selling
    Dukascopy; one selling Kraken maps to buying Dukascopy and selling Kraken.
    """
    arrays: dict[tuple[str, str], list[int]] = {}
    for key, crosses in crosses_by_key.items():
        arrays[key] = sorted(c.ts_ms for c in crosses)
    pairs = set(analysed_pairs) or {pair for pair, _ in arrays}
    matched = skipped = 0
    for gap in old_gaps:
        pair = str(gap.get("pair") or "")
        if pair not in pairs:
            skipped += 1
            continue
        times = arrays.get((pair, str(gap.get("direction") or "")), [])
        ts = int(gap["ts_ms"])
        lo = bisect.bisect_left(times, ts - window_ms)
        hi = bisect.bisect_right(times, ts + window_ms)
        if hi > lo:
            matched += 1
    total = len(old_gaps)
    return {"gaps": total, "matched": matched, "skipped_pairs": skipped,
            "share": round(matched / total, 4) if total else None}


def _merge_persistence(per_pair: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """Pool per-pair persistence counts (never pool the prices themselves across pairs)."""
    merged: dict[str, Any] = {}
    horizons = sorted({horizon for row in per_pair.values() for horizon in row}, key=lambda h: int(h[:-1]))
    for horizon in horizons:
        persisted = sum(row.get(horizon, {}).get("persisted", 0) for row in per_pair.values())
        available = sum(row.get(horizon, {}).get("available", 0) for row in per_pair.values())
        merged[horizon] = {"share": round(persisted / available, 4) if available else None,
                           "persisted": persisted, "available": available}
    return merged


# ----------------------------------------------------------------------------------------------------
# Window analysis
# ----------------------------------------------------------------------------------------------------

def analyse_window(kraken_by_pair: Mapping[str, Sequence[Quote]], duka_by_pair: Mapping[str, Sequence[Quote]],
                   old_gaps: Sequence[Mapping[str, Any]], lags: Mapping[str, int],
                   *, max_ages: Sequence[int] = MAX_AGE_VALUES) -> dict[str, Any]:
    """Crosses, episodes, persistence, old-gap overlap and P&L for every max-age setting."""
    results: dict[str, Any] = {}
    for max_age in max_ages:
        crosses_by_pair: dict[str, list[Cross]] = {}
        episodes_by_pair: dict[str, list[Episode]] = {}
        crosses_by_key: dict[tuple[str, str], list[Cross]] = {}
        for pair, kraken in kraken_by_pair.items():
            duka = duka_by_pair.get(pair) or []
            crosses = detect_crosses(pair, kraken, duka, lag_ms=lags.get(pair, 0), max_age_ms=max_age)
            episodes = group_episodes(crosses)
            crosses_by_pair[pair] = crosses
            episodes_by_pair[pair] = episodes
            for cross in crosses:
                crosses_by_key.setdefault((pair, cross.direction), []).append(cross)

        all_episodes = [e for pair in episodes_by_pair for e in episodes_by_pair[pair]]
        by_pair: dict[str, Any] = {}
        persist_by_pair: dict[str, dict[str, Any]] = {}
        for pair in kraken_by_pair:
            eps = episodes_by_pair[pair]
            pair_fees = {scenario: _fee_summary(eps, scenario) for scenario in FEE_SCENARIOS}
            persist_by_pair[pair] = persistence(eps, kraken_by_pair[pair], duka_by_pair.get(pair) or [],
                                                lag_ms=lags.get(pair, 0))
            by_pair[pair] = {
                "kraken_quotes": len(kraken_by_pair[pair]),
                "dukascopy_quotes": len(duka_by_pair.get(pair) or []),
                "crosses": len(crosses_by_pair[pair]),
                "episodes": len(eps),
                "size_pips": _pips_summary([e.first.size_pips for e in eps]),
                "persistence": persist_by_pair[pair],
                "old_detector": old_gap_overlap(
                    [g for g in old_gaps if g.get("pair") == pair],
                    {k: v for k, v in crosses_by_key.items() if k[0] == pair},
                    analysed_pairs=(pair,)),
                "fee_scenarios": pair_fees,
            }
        results[str(max_age)] = {
            "max_age_ms": max_age,
            "crosses": sum(len(c) for c in crosses_by_pair.values()),
            "episodes": len(all_episodes),
            "size_pips": _pips_summary([e.first.size_pips for e in all_episodes]),
            "persistence": _merge_persistence(persist_by_pair),
            "old_detector": old_gap_overlap(old_gaps, crosses_by_key,
                                            analysed_pairs=kraken_by_pair.keys()),
            "fee_scenarios": {scenario: _fee_summary(all_episodes, scenario) for scenario in FEE_SCENARIOS},
            "by_pair": by_pair,
        }
    return results


def _summarise_lag_sensitivity(results: Mapping[str, Any]) -> dict[str, Any]:
    """Compact rerun output for the +/-250 ms clock sensitivity check."""
    out: dict[str, Any] = {}
    for max_age, result in results.items():
        out[max_age] = {
            "crosses": result["crosses"], "episodes": result["episodes"],
            "size_pips": result["size_pips"],
            "persistence": result["persistence"],
            "old_detector": result["old_detector"],
            "fee_scenarios": {
                scenario: {key: value for key, value in summary.items() if key != "by_pair"}
                for scenario, summary in result["fee_scenarios"].items()
            },
            "by_pair": {
                pair: {
                    "crosses": row["crosses"], "episodes": row["episodes"],
                    "fee_scenarios": {
                        scenario: {"gross_usd": fee["gross_usd"], "costs_usd": fee["costs_usd"],
                                   "net_usd": fee["net_usd"],
                                   "profitable_episodes": fee["profitable_episodes"]}
                        for scenario, fee in row["fee_scenarios"].items()
                    },
                }
                for pair, row in result["by_pair"].items()
            },
        }
    return out


def analyse(kraken_by_pair: Mapping[str, Sequence[Quote]], duka_by_pair: Mapping[str, Sequence[Quote]],
            old_gaps: Sequence[Mapping[str, Any]], *, name: str, kind: str, path: str,
            primary_max_age_ms: int = 1000) -> dict[str, Any]:
    lags: dict[str, int] = {}
    clock: dict[str, Any] = {}
    for pair in kraken_by_pair:
        estimate = estimate_lag(kraken_by_pair[pair], duka_by_pair.get(pair) or [])
        lags[pair] = estimate["lag_ms"]
        clock[pair] = estimate

    max_ages = sorted(set(MAX_AGE_VALUES) | {primary_max_age_ms})
    base = analyse_window(kraken_by_pair, duka_by_pair, old_gaps, lags, max_ages=max_ages)

    sensitivity: dict[str, Any] = {}
    for label, shift in (("minus_250ms", -LAG_SENSITIVITY_MS), ("plus_250ms", LAG_SENSITIVITY_MS)):
        shifted = {pair: lag + shift for pair, lag in lags.items()}
        sensitivity[label] = {
            "lag_shift_ms": shift,
            "lags_ms": shifted,
            "results": _summarise_lag_sensitivity(
                analyse_window(kraken_by_pair, duka_by_pair, old_gaps, shifted, max_ages=max_ages)),
        }

    all_ts = [q.ts_ms for quotes in kraken_by_pair.values() for q in quotes]
    return {
        "input": {
            "kind": kind, "name": name, "path": path,
            "pairs": sorted(kraken_by_pair),
            "start_ms": min(all_ts) if all_ts else None,
            "end_ms": max(all_ts) if all_ts else None,
            "quotes": {pair: {"kraken": len(quotes), "dukascopy": len(duka_by_pair.get(pair) or [])}
                       for pair, quotes in kraken_by_pair.items()},
        },
        "config": {
            "primary_max_age_ms": primary_max_age_ms,
            "max_age_values_ms": max_ages,
            "episode_tolerance_ms": DEFAULT_TOLERANCE_MS,
            "notional_base_units": NOTIONAL_BASE,
            "fee_scenarios": {name: {"kraken_per_leg": f["kraken"], "dukascopy_per_leg": f["other"]}
                              for name, f in FEE_SCENARIOS.items()},
            "fee_note": ("Both fee sets are ASSUMED (task brief, 2026-12-07) and must be verified by the "
                         "authors: retail Kraken 0.20%/leg, retail Dukascopy 0.0035%/leg (~$35/$1M), "
                         "institutional both 0.0005%/leg (~$5/$1M)."),
            "lag_search_ms": LAG_RANGE_MS, "lag_step_ms": LAG_STEP_MS,
            "lag_sensitivity_ms": LAG_SENSITIVITY_MS,
            "old_gap_window_ms": OLD_GAP_WINDOW_MS,
            "persistence_horizons_ms": list(PERSISTENCE_HORIZONS_MS),
        },
        "clock_alignment": {
            "definition": "lag_ms is added to Dukascopy timestamps to put them on the Kraken (local receive) clock",
            "per_pair": clock,
        },
        "quote_quality": {pair: quote_quality(pair, quotes, duka_by_pair.get(pair) or [])
                          for pair, quotes in kraken_by_pair.items()},
        "venue_basis": {pair: venue_basis(pair, quotes, duka_by_pair.get(pair) or [],
                                          lag_ms=lags[pair])
                        for pair, quotes in kraken_by_pair.items()},
        "results": base,
        "lag_sensitivity": sensitivity,
        "notes": [
            "Only executable crosses count: one venue's bid must exceed the other venue's ask.",
            "Episodes are one hypothetical trade each, valued at the first observation, as in paper_ledger.",
            "The capped net uses Kraken's recorded top-of-book quantity where depth exists (sessions only).",
            "Dukascopy volume fields are carried but do not cap size; no latency, slippage or rejection is modelled.",
        ],
    }


# ----------------------------------------------------------------------------------------------------
# Input loaders
# ----------------------------------------------------------------------------------------------------

def _pair_from_symbol(symbol: str) -> str:
    symbol = symbol.upper().replace("/", "")
    return f"{symbol[:3]}/{symbol[3:]}" if len(symbol) == 6 else symbol


def load_session(directory: Path) -> tuple[dict[str, list[Quote]], list[dict[str, Any]], dict[str, Any]]:
    spot_path = directory / "spot.jsonl"
    opportunities_path = directory / "opportunities.jsonl"
    if not spot_path.exists():
        raise FileNotFoundError(f"missing {spot_path}")
    kraken: dict[str, list[Quote]] = {}
    for line in spot_path.open(encoding="utf-8"):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("provider") != "kraken":
            continue
        pair = _pair_from_symbol(str(row["symbol"]))
        depth = row.get("depth") or {}
        bids, asks = depth.get("bids") or [], depth.get("asks") or []
        bid_qty = float(bids[0]["qty"]) if bids else row.get("bid_qty")
        ask_qty = float(asks[0]["qty"]) if asks else row.get("ask_qty")
        kraken.setdefault(pair, []).append(Quote(int(row["recv_ts_ms"]), float(row["bid"]),
                                                 float(row["ask"]), bid_qty, ask_qty))
    for quotes in kraken.values():
        quotes.sort(key=lambda q: q.ts_ms)

    old_gaps: list[dict[str, Any]] = []
    if opportunities_path.exists():
        for line in opportunities_path.open(encoding="utf-8"):
            if not line.strip():
                continue
            row = json.loads(line)
            buy_source, sell_source = str(row.get("buy_source") or ""), str(row.get("sell_source") or "")
            if "kraken" in buy_source:
                direction = BUY_KRAKEN
            elif "kraken" in sell_source:
                direction = BUY_DUKA
            else:
                continue
            symbols = row.get("symbols") or []
            pair = _pair_from_symbol(str(symbols[0])) if symbols else ""
            old_gaps.append({"ts_ms": int(row["timestamp_ms"]), "pair": pair, "direction": direction})
    return kraken, old_gaps, {"spot": str(spot_path), "opportunities": str(opportunities_path)}


def load_replay(path: Path) -> tuple[dict[str, list[Quote]], list[dict[str, Any]], dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    pair = str(payload.get("pair") or _pair_from_symbol(str(payload.get("symbol") or "")))
    pair = pair if "/" in pair else _pair_from_symbol(pair)
    kraken = [Quote(int(ts), float(bid), float(ask)) for ts, bid, ask in payload["quotes"]["kraken"]]
    kraken.sort(key=lambda q: q.ts_ms)
    old_gaps: list[dict[str, Any]] = []
    for gap in payload.get("gaps") or []:
        buy, sell = str(gap.get("buy_venue") or ""), str(gap.get("sell_venue") or "")
        if buy.lower() == "kraken":
            direction = BUY_KRAKEN
        elif sell.lower() == "kraken":
            direction = BUY_DUKA
        else:
            continue
        old_gaps.append({"ts_ms": int(gap["ts_ms"]), "pair": pair, "direction": direction})
    return {pair: kraken}, old_gaps, {"replay": str(path), "pair": pair}


def run_input(*, session: Path | None, replay: Path | None, primary_max_age_ms: int = 1000) -> tuple[dict[str, Any], str]:
    if bool(session) == bool(replay):
        raise SystemExit("give exactly one of --session or --replay")
    if session:
        kraken, old_gaps, paths = load_session(session)
        name, kind, path = session.name, "session", str(session)
    else:
        assert replay is not None
        kraken, old_gaps, paths = load_replay(replay)
        name, kind, path = replay.stem, "replay", str(replay)
    if not kraken:
        raise SystemExit(f"no Kraken quotes found in {path}")
    start = min(q.ts_ms for quotes in kraken.values() for q in quotes)
    end = max(q.ts_ms for quotes in kraken.values() for q in quotes)
    duka: dict[str, list[Quote]] = {}
    for pair in kraken:
        duka[pair] = load_dukascopy(pair, start, end)
        print(f"{name} {pair}: {len(kraken[pair])} Kraken quotes, {len(duka[pair])} Dukascopy ticks",
              file=sys.stderr)
    result = analyse(kraken, duka, old_gaps, name=name, kind=kind, path=path,
                     primary_max_age_ms=primary_max_age_ms)
    result["source"] = paths
    return result, name


# ----------------------------------------------------------------------------------------------------
# Markdown summary
# ----------------------------------------------------------------------------------------------------

def _pct(value: Any) -> str:
    return "n/a" if value is None else f"{100.0 * float(value):.1f}%"


def _usd(value: Any) -> str:
    if value is None:
        return "n/a"
    amount = float(value)
    return f"-${abs(amount):,.0f}" if amount < 0 else f"${amount:,.0f}"


def _num(value: Any, places: int = 1) -> str:
    return "n/a" if value is None else f"{float(value):,.{places}f}"


def _clock_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Pair | Lag applied (ms) | Correlation | 1-s grid points |", "|---|---:|---:|---:|"]
    for pair, row in result["clock_alignment"]["per_pair"].items():
        lines.append(f"| {pair} | {row['lag_ms']:+d} | {row['correlation']:.4f} | {row['points']} |")
    return lines


def _persistence_cell(row: Mapping[str, Any]) -> str:
    return " / ".join(_pct(row.get(key, {}).get("share")) for key in ("1s", "2s", "5s"))


def _quality_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Pair | Kraken median spread (pips) | Kraken p10-p90 | Dukascopy median spread (pips) | Kraken quotes over 10x Dukascopy |",
             "|---|---:|---|---:|---:|"]
    for pair, row in (result.get("quote_quality") or {}).items():
        kraken = row["kraken"] or {}
        duka = row["dukascopy"] or {}
        wide = _pct(row["kraken_share_over_10x_dukascopy"])
        lines.append(
            f"| {pair} | {_num(kraken.get('median'), 2)} | "
            f"{_num(kraken.get('p10'), 2)} - {_num(kraken.get('p90'), 2)} | "
            f"{_num(duka.get('median'), 2)} | {wide} |")
    return lines


def _basis_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |",
             "|---|---:|---:|---:|---:|---:|"]
    for pair, row in (result.get("venue_basis") or {}).items():
        lines.append(f"| {pair} | {row['n']} | {_num(row['mean_pips'], 2)} | {_num(row['sd_pips'], 2)} | "
                     f"{_num(row['first_half_mean_pips'], 2)} | {_num(row['second_half_mean_pips'], 2)} |")
    return lines


def _defective_pairs(result: Mapping[str, Any]) -> list[str]:
    return [pair for pair, row in (result.get("quote_quality") or {}).items()
            if (row.get("kraken_share_over_10x_dukascopy") or 0.0) > 0.5]


def _overview_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |",
             "|---:|---:|---:|---:|---:|---:|---|---:|"]
    for max_age in sorted(result["results"], key=int):
        row = result["results"][max_age]
        size = row["size_pips"]
        old = row["old_detector"]
        lines.append(
            f"| {max_age} | {row['crosses']} | {row['episodes']} | {_num(size['median'], 2)} | "
            f"{_num(size['p90'], 2)} | {_num(size['max'], 2)} | {_persistence_cell(row['persistence'])} | "
            f"{old['matched']}/{old['gaps']} ({_pct(old['share'])}) |")
    return lines


def _fee_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |",
             "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for max_age in sorted(result["results"], key=int):
        row = result["results"][max_age]
        for pair, pair_row in row["by_pair"].items():
            for scenario, fee in pair_row["fee_scenarios"].items():
                capped = _usd(fee["capped_net_usd"]) if fee["capped_episodes"] else "n/a"
                lines.append(
                    f"| {max_age} | {pair} | {scenario} | {fee['episodes']} | {_usd(fee['gross_usd'])} | "
                    f"{_usd(fee['costs_usd'])} | {_usd(fee['net_usd'])} | {fee['profitable_episodes']} | "
                    f"{_usd(fee['profitable_net_usd'])} | {capped} |")
    return lines


def _sensitivity_table(result: Mapping[str, Any]) -> list[str]:
    lines = ["| Clock shift | Max age (ms) | Crosses | Episodes | Retail net | Institutional net |",
             "|---|---:|---:|---:|---:|---:|"]
    for label in ("minus_250ms", "plus_250ms"):
        block = result["lag_sensitivity"][label]
        for max_age in sorted(block["results"], key=int):
            row = block["results"][max_age]
            retail = row["fee_scenarios"]["retail"]["net_usd"]
            inst = row["fee_scenarios"]["institutional"]["net_usd"]
            lines.append(f"| {block['lag_shift_ms']:+d} ms | {max_age} | {row['crosses']} | "
                         f"{row['episodes']} | {_usd(retail)} | {_usd(inst)} |")
    return lines


def render_markdown(results: Sequence[Mapping[str, Any]]) -> str:
    lines: list[str] = [
        "# Tradable-venue cross analysis: Kraken vs Dukascopy",
        "",
        "This replaces the paper's Kraken-vs-TrueFX comparison. TrueFX is an indicative feed, so its "
        "\"gaps\" are not executable. Here the second leg is Dukascopy, whose bid/ask can be traded, and "
        "a cross exists only when one venue's bid exceeds the other venue's ask.",
        "",
        "**Method.** Kraken timestamps are local receive times and Dukascopy timestamps are server times. "
        "The per-pair clock lag is the shift applied to Dukascopy that maximises the correlation of "
        "1-second mid changes (search -5000..+5000 ms, 10 ms steps), with a +/-250 ms sensitivity run. "
        "Quotes are joined as-of every quote update and both must be younger than the max age "
        "(250, 1000 and 3000 ms are run). Crosses are grouped into episodes of the same pair and "
        "direction no more than 3000 ms apart, and each episode is valued once at its first observation. "
        "Persistence at +1, +2 and +5 s re-joins with a fixed 3 s window, so it measures whether the cross "
        "is still there rather than whether a quote happened to arrive just before the horizon.",
        "",
        "**Fees are ASSUMED and must be verified by the authors.** Retail: Kraken 0.20% per leg, "
        "Dukascopy 0.0035% per leg (~$35 per $1M). Institutional: both 0.0005% per leg (~$5 per $1M). "
        "Notional is $1M of the base currency. The capped net uses Kraken's recorded top-of-book "
        "quantity, where depth exists. No latency, slippage or fill rejection is modelled.",
        "",
        "## Headline",
        "",
    ]
    for result in results:
        primary = str(result["config"]["primary_max_age_ms"])
        row = result["results"][primary]
        fees = row["fee_scenarios"]
        lines.append(
            f"- **{result['input']['name']}** (max age {primary} ms): {row['episodes']} episodes, gross "
            f"{_usd(fees['retail']['gross_usd'])}, retail net {_usd(fees['retail']['net_usd'])}, institutional "
            f"net {_usd(fees['institutional']['net_usd'])}.")
    lines += [
        "",
        "Retail fees (0.20% per leg on Kraken) exceed the measured gap on every input, so nothing here is "
        "profitable at retail. Institutional fees leave a positive gross-minus-fee figure, but the crosses "
        "come from a near-constant venue basis rather than repeated fleeting dislocations (see the venue-basis "
        "section for each input), so that figure is not evidence of a harvestable retail arbitrage.",
        "",
    ]
    for result in results:
        inp = result["input"]
        primary = str(result["config"]["primary_max_age_ms"])
        shown = str(inp["path"]).replace("\\", "/")
        lines += [f"## {inp['name']}", "",
                  f"Input: `{inp['path']}` ({inp['kind']}, pairs {', '.join(inp['pairs'])}).", "",
                  "Command:", "", "```",
                  (f"python -m research.tradable_venue --session \"{shown}\" "
                   f"--max-age-ms {primary} --out research/artifacts/tradable_venue_{inp['name']}.json"
                   if inp["kind"] == "session" else
                   f"python -m research.tradable_venue --replay \"{shown}\" "
                   f"--max-age-ms {primary} --out research/artifacts/tradable_venue_{inp['name']}.json"),
                  "```", "",
                  "### Clock alignment", ""]
        lines += _clock_table(result)
        lines += ["", "### Quote quality", ""]
        lines += _quality_table(result)
        defective = _defective_pairs(result)
        if defective:
            lines += ["", f"Kraken's recorded book is defective for {', '.join(defective)}: its quoted spread "
                          f"exceeds ten times Dukascopy's for more than half the quotes, so that pair's lag "
                          f"estimate and cross counts describe the feed, not the market, and are excluded from "
                          f"any conclusion."]
        lines += ["", "### Venue basis (Kraken mid minus Dukascopy mid)", ""]
        lines += _basis_table(result)
        stable = [pair for pair, row in (result.get("venue_basis") or {}).items()
                  if row.get("mean_pips") is not None and abs(row["mean_pips"]) >= 2.0
                  and (row.get("sd_pips") or 0.0) <= 1.0]
        if stable:
            lines += ["", f"{', '.join(stable)} sit on a near-constant offset from Dukascopy (mean of at least "
                          f"two pips, standard deviation of at most one pip) through the whole sample. The "
                          f"crosses below are that offset, not repeated fleeting dislocations. An offset this "
                          f"stable is more consistent with a venue markup or a feed/recording artifact than with "
                          f"a price that could be picked off, and it needs live simultaneous books to confirm."]
        lines += ["", "### Executable crosses and episodes", ""]
        lines += _overview_table(result)
        lines += ["", "### Gross, costs and net by pair, fee scenario and max age", ""]
        lines += _fee_table(result)
        lines += ["", "### Clock sensitivity (applied lag +/-250 ms)", ""]
        lines += _sensitivity_table(result)
        lines += [""]
    lines += [
        "## Caveats", "",
        "- Totals treat every episode as a separate $1M trade. They are not a portfolio return: episodes can "
        "overlap in time, and the same capital cannot fund all of them.",
        "- A persistent one-sided cross is a venue basis, not a fleeting dislocation. Harvesting it assumes "
        "balances on both venues and ignores capital-transfer, withdrawal and counterparty frictions, which "
        "are outside this measurement.",
        "- The session's Kraken recording carries one book level per side, sometimes only tens of units, so "
        "the capped net values that thin recorded size (typically a few hundred dollars, not $1M). Read it as "
        "a direction check only; it is not a fill estimate. Dukascopy volumes are carried but never cap size.",
        "- Dukascopy ticks are aggregated quote updates rather than every order-book change, so a 250 ms "
        "max age rejects most joins by construction. One-second and three-second ages are the meaningful "
        "settings for this feed.",
        "- The clock lag is estimated, not observed. The +/-250 ms rerun shows how sensitive the counts "
        "are; a larger true offset would change them further.",
        "- The old-detector overlap maps each Kraken-vs-TrueFX gap to the Kraken side and asks whether an "
        "executable Kraken-vs-Dukascopy cross existed within +/-1 s in the same direction. It is a share of "
        "old detections, not of old episodes or their P&L.",
        "- Fee figures are assumptions from the task brief and have not been checked against live schedules.",
        "",
        "## Reproduction", "",
        "This markdown is rendered from the three per-input JSON artifacts above, which are written by the "
        "commands printed in each section. Regenerate it with:", "",
        "```",
        "python -m research.tradable_venue --summary --out research/paper/TRADABLE_VENUE_RESULTS.md",
        "```", "",
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------------------------------

DEFAULT_ARTIFACTS = {
    "2026-11-17": ARTIFACTS / "tradable_venue_2026-11-17.json",
    "busy-eurusd-2026-11-26": ARTIFACTS / "tradable_venue_busy-eurusd-2026-11-26.json",
    "us-jobs-report-2026-12-04": ARTIFACTS / "tradable_venue_us-jobs-report-2026-12-04.json",
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--session", type=Path, help="recorded session directory with spot.jsonl and opportunities.jsonl")
    source.add_argument("--replay", type=Path, help="committed replay JSON with quotes.kraken and gaps")
    parser.add_argument("--max-age-ms", type=int, default=1000,
                        help="primary maximum quote age in ms (250, 1000 and 3000 are always run)")
    parser.add_argument("--out", type=Path, default=None,
                        help="artifact JSON path (or results markdown path with --summary)")
    parser.add_argument("--summary", action="store_true",
                        help="render research/paper/TRADABLE_VENUE_RESULTS.md from the three default artifacts")
    args = parser.parse_args(argv)

    if args.summary:
        artifacts = [path for path in DEFAULT_ARTIFACTS.values() if path.exists()]
        missing = [str(path) for path in DEFAULT_ARTIFACTS.values() if not path.exists()]
        if missing:
            raise SystemExit(f"missing artifacts: {', '.join(missing)}")
        results = [json.loads(path.read_text(encoding="utf-8")) for path in artifacts]
        out = args.out or PAPER / "TRADABLE_VENUE_RESULTS.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_markdown(results), encoding="utf-8")
        print(f"wrote {out}")
        return 0

    result, name = run_input(session=args.session, replay=args.replay,
                             primary_max_age_ms=args.max_age_ms)
    out = args.out or ARTIFACTS / f"tradable_venue_{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    primary = result["results"][str(args.max_age_ms)]
    print(json.dumps({
        "input": name,
        "clock": {pair: row["lag_ms"] for pair, row in result["clock_alignment"]["per_pair"].items()},
        "primary_max_age_ms": args.max_age_ms,
        "crosses": primary["crosses"], "episodes": primary["episodes"],
        "old_gap_overlap": primary["old_detector"],
        "retail_net_usd": primary["fee_scenarios"]["retail"]["net_usd"],
        "institutional_net_usd": primary["fee_scenarios"]["institutional"]["net_usd"],
        "out": str(out),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
