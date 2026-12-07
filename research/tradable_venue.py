"""Tradable cross-venue gaps: Kraken vs Dukascopy (or Bitstamp), net of published fees (offline).

The paper's existing "arbitrage" numbers compare Kraken with TrueFX, an indicative feed whose prices
cannot be traded. This module replaces the TrueFX leg with Dukascopy ticks (bid and ask, downloadable
.bi5 files) or with live Bitstamp quotes, and measures only crosses that are executable on both venues:

  * clocks are aligned per session and pair by maximising the correlation of 1-second mid changes
    (Dukascopy only; Kraken and Bitstamp share the local clock, so lag 0 is applied and the lag search
    is only reported);
  * a cross exists when one venue's bid exceeds the other venue's ask and both quotes are younger than
    --max-age-ms (250, 1000 and 3000 are run);
  * crosses are grouped into episodes (same pair and direction, at most 3000 ms apart) and valued at the
    first observation under three published-fee scenarios (see FEE_SCENARIOS);
  * the break-even fee (independent of any fee assumption), the share of episodes profitable at each of
    Kraken's eight FX tiers, and the depth-limited value (Kraken top-of-book size) are reported;
  * persistence is checked at +1 s, +2 s and +5 s; and every old TrueFX-based "gap" is checked against
    an executable cross within +/-1 s in the same direction;
  * a TrueFX control (TrueFX vs Dukascopy basis and lag, Kraken vs TrueFX basis) validates the Dukascopy
    data and the clock alignment.

The report also prints per-venue spread quality and the mean Kraken-minus-other mid (the venue basis):
a near-constant offset explains most "crosses" and is not the same thing as a fleeting dislocation.

Bitstamp fees are NOT verified, so --venue-b bitstamp reports gross and break-even figures only.

Run:
    python -m research.tradable_venue --session research/recordings/2026-11-17
    python -m research.tradable_venue --replay arbex-web/public/replays/busy-eurusd-2026-11-26.json
    python -m research.tradable_venue --session <dir> --venue-b bitstamp --bitstamp-dir research/recordings_bitstamp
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
# Fees and notional. Published fee schedules, verified on 2026-12-07 from the official pages below.
# ----------------------------------------------------------------------------------------------------
NOTIONAL_BASE = 1_000_000.0          # 1M units of the base currency, as in backend/server/paper_ledger.py
FEES_VERIFIED_ON = "2026-12-07"

# Kraken FX-pair taker fee per leg, by 30-day volume tier.
# Sources: https://www.kraken.com/pro/fees
#          https://support.kraken.com/articles/360039299431-how-do-stablecoin-fx-fees-work
# Kraken states that trades on fiat/fiat pairs do NOT count toward the 30-day volume, which is based on
# crypto volume only. An account that trades only FX therefore stays at the first tier (0.20%); any lower
# tier needs that much crypto trading volume.
# Each row: (label, minimum 30-day crypto volume in USD, taker fee per leg as a fraction of notional).
KRAKEN_FX_TAKER_TIERS: tuple[tuple[str, float, float], ...] = (
    ("$0+", 0.0, 0.0020),
    ("$50K+", 50_000.0, 0.0016),
    ("$100K+", 100_000.0, 0.0012),
    ("$250K+", 250_000.0, 0.0008),
    ("$500K+", 500_000.0, 0.0004),
    ("$1M+", 1_000_000.0, 0.0002),
    ("$10M+", 10_000_000.0, 0.0001),
    ("$100M+", 100_000_000.0, 0.00001),
)
KRAKEN_FX_ENTRY_FEE = KRAKEN_FX_TAKER_TIERS[0][2]          # 0.20%
KRAKEN_FX_1M_CRYPTO_FEE = KRAKEN_FX_TAKER_TIERS[5][2]      # 0.02%
KRAKEN_FX_BEST_FEE = KRAKEN_FX_TAKER_TIERS[-1][2]          # 0.001%

# Dukascopy SWFX commission per side, USD per $1M traded, by deposit or 30-day volume.
# Source: https://www.dukascopy.com/swiss/english/about/fee-schedule/
# Entry tier first, lowest tier (volume of $3B or more) last.
DUKASCOPY_SWFX_USD_PER_MILLION: tuple[float, ...] = (35, 33, 30, 25, 18, 16, 15, 14, 10, 5)
DUKASCOPY_ENTRY_FEE = DUKASCOPY_SWFX_USD_PER_MILLION[0] / 1_000_000.0     # $35 per $1M = 0.0035%
DUKASCOPY_LOWEST_FEE = DUKASCOPY_SWFX_USD_PER_MILLION[-1] / 1_000_000.0   # $5 per $1M = 0.0005%

# Scenario name -> per-leg fee on Kraken ("kraken") and on the other venue ("other", Dukascopy).
FEE_SCENARIOS: dict[str, dict[str, float]] = {
    "fx_only_account": {"kraken": KRAKEN_FX_ENTRY_FEE, "other": DUKASCOPY_ENTRY_FEE},
    "kraken_1m_crypto": {"kraken": KRAKEN_FX_1M_CRYPTO_FEE, "other": DUKASCOPY_ENTRY_FEE},
    "kraken_best_tier": {"kraken": KRAKEN_FX_BEST_FEE, "other": DUKASCOPY_LOWEST_FEE},
}
FEE_SCENARIO_LABELS: dict[str, str] = {
    "fx_only_account": "FX-only account: Kraken 0.20% per leg, Dukascopy $35 per $1M",
    "kraken_1m_crypto": "Kraken $1M+ crypto tier: Kraken 0.02% per leg, Dukascopy $35 per $1M",
    "kraken_best_tier": "Kraken best tier ($100M+): Kraken 0.001% per leg, Dukascopy $5 per $1M",
}
DEFAULT_SCENARIO = "fx_only_account"
FEE_SOURCES = {
    "kraken": ["https://www.kraken.com/pro/fees",
               "https://support.kraken.com/articles/360039299431-how-do-stablecoin-fx-fees-work"],
    "dukascopy": ["https://www.dukascopy.com/swiss/english/about/fee-schedule/"],
}
BITSTAMP_FEE_NOTE = "unverified: Bitstamp fees were not checked, so no fee scenario is applied to Bitstamp legs"

VENUE_B_CHOICES = ("dukascopy", "bitstamp")

MAX_AGE_VALUES = (250, 1000, 3000)
LAG_RANGE_MS = 5000
LAG_STEP_MS = 10
LAG_SENSITIVITY_MS = 250
GRID_MS = 1000
OLD_GAP_WINDOW_MS = 1000
PERSISTENCE_HORIZONS_MS = (1000, 2000, 5000)
MIN_LAG_POINTS = 30

# Direction labels are fixed strings; for --venue-b bitstamp "dukascopy" in a label means "leg B" (Bitstamp).
BUY_KRAKEN = "buy_kraken_sell_dukascopy"
BUY_DUKA = "buy_dukascopy_sell_kraken"

class HourNotPublished(RuntimeError):
    """Dukascopy answered 404 for an hour file: not published yet (or no ticks that hour)."""


_BI5_RECORD = struct.Struct(">IIIff")    # ms offset from the hour, ask points, bid points, ask vol, bid vol

_REQUEST_LOCK = threading.Lock()
_LAST_REQUEST = 0.0
_MIN_REQUEST_INTERVAL_S = 1.5
PUBLISH_GRACE_MS = 10 * 60_000   # an hour file is not expected until ~10 minutes after the hour ends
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
            if exc.code == 404:
                raise HourNotPublished(f"dukascopy HTTP 404 for {url}") from exc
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
        if hour_ms + 3_600_000 + PUBLISH_GRACE_MS > time.time() * 1000:
            raise HourNotPublished(f"dukascopy hour {hour_ms} has not finished yet; not requested")
        hour = datetime.fromtimestamp(hour_ms / 1000, UTC)
        url = DUKASCOPY_URL.format(pair=pair.replace("/", "").upper(), year=hour.year,
                                   month0=hour.month - 1, day=hour.day, hour=hour.hour)
        raw = _download(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    if not raw:
        return []
    return parse_bi5_ticks(raw, hour_ms, point=dukascopy_point(pair))


def load_dukascopy(pair: str, start_ms: int, end_ms: int, *, margin_ms: int = 60_000,
                   missing_hours: list[int] | None = None) -> list[Quote]:
    """All cached/downloaded Dukascopy ticks covering [start, end] with a margin, sorted by time.

    With `missing_hours` given, hours Dukascopy has not published (HTTP 404) are skipped and their start
    time (ms) is appended to that list; without it a missing hour raises HourNotPublished.
    """
    first = hour_start_ms(start_ms - margin_ms)
    last = hour_start_ms(end_ms + margin_ms)
    hours = list(range(first, last + 1, 3_600_000))

    def one(hour_ms: int) -> tuple[int, list[Quote] | None]:
        try:
            return hour_ms, fetch_hour(pair, hour_ms)
        except HourNotPublished:
            if missing_hours is None:
                raise
            return hour_ms, None

    ticks: list[Quote] = []
    # Individual hour files are independent; four downloads at a time keeps the public feed polite.
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(hours)))) as pool:
        for hour_ms, part in pool.map(one, hours):
            if part is None:
                assert missing_hours is not None
                missing_hours.append(hour_ms)
            else:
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
    """Lag (ms) added to the second series' timestamps to put them on the first series' clock.

    Used with (Kraken, Dukascopy): the lag put on Dukascopy to reach the Kraken (local receive) clock.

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
                   max_age_ms: int = 1000, venue_b: str = "dukascopy") -> list[Cross]:
    """Every quote update at which a two-sided, executable Kraken-vs-leg-B cross exists.

    Leg-B (`duka`, named `venue_b` on the Cross) timestamps are shifted by `lag_ms`; both quotes must be
    strictly younger than `max_age_ms`. The returned list is in time order.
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
            crosses.append(Cross(t, pair, BUY_DUKA, venue_b, "kraken", d.ask, k.bid,
                                 (k.bid - d.ask) / pip, k.bid_qty))
        elif d.bid > k.ask:
            # Buy Kraken at its ask, sell Dukascopy at its bid.
            crosses.append(Cross(t, pair, BUY_KRAKEN, "kraken", venue_b, k.ask, d.bid,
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
    fees = fees or FEE_SCENARIOS[DEFAULT_SCENARIO]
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
    """First-series minus second-series mid, in pips, for lag-adjusted joins within `tolerance_ms`.

    Called as (Kraken, Dukascopy) for the venue basis; the same function gives TrueFX minus Dukascopy,
    Kraken minus TrueFX and so on. Each quote of the first series is joined as-of to the second series
    at its own time minus `lag_ms`.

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


def _quantiles(values: Sequence[float], places: int = 6) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p90": None}
    array = np.array(values, dtype=float)
    return {"n": int(len(array)), "median": round(float(np.median(array)), places),
            "p90": round(float(np.quantile(array, 0.90)), places)}


def episode_gross_usd(episode: Episode, *, notional: float = NOTIONAL_BASE) -> float:
    """Gross USD of an episode at its first observation, before any fee."""
    return episode_pnl(episode, notional=notional, fees={"kraken": 0.0, "other": 0.0})["gross"]


def _gross_fraction(episode: Episode) -> float:
    """Gross as a fraction of leg notional: the total per-leg fee (both legs summed) that nets zero."""
    first = episode.first
    mid = (first.buy_price + first.sell_price) / 2.0
    return ((first.sell_price - first.buy_price) * usd_per_quote(episode.pair, mid)
            / notional_usd_per_unit(episode.pair, mid))


def _fee_summary(episodes: Sequence[Episode], scenario: str,
                 fees: Mapping[str, float] | None = None) -> dict[str, Any]:
    fees = fees if fees is not None else FEE_SCENARIOS[scenario]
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


def breakeven_summary(episodes: Sequence[Episode], *, other_fee: float | None = DUKASCOPY_ENTRY_FEE,
                      tiers: Sequence[tuple[str, float, float]] = KRAKEN_FX_TAKER_TIERS) -> dict[str, Any]:
    """Fee break-even figures that do not depend on any fee assumption (except the stated Dukascopy fee).

    (a) total_fee_pips: median and p90 of episode gross in pips, i.e. the total fee in pips (both legs
        together) at which that episode nets zero.
    (b) kraken_fee_per_leg_pct: with the other leg at `other_fee`, the per-leg Kraken fee (percent of
        notional) at which the episode nets zero, per episode, then its median and p90. Negative means
        the episode is unprofitable even with free Kraken trades. None when `other_fee` is None.
    (c) tiers: how many episodes net above zero at each Kraken tier, with the other leg at `other_fee`.
    `total_fee_pct_of_notional` is (a) expressed as a percentage of leg notional.
    """
    pips = [e.first.size_pips for e in episodes]
    fractions = [_gross_fraction(e) for e in episodes]
    out: dict[str, Any] = {
        "episodes": len(episodes),
        "total_fee_pips": _quantiles(pips, 4),
        "total_fee_pct_of_notional": _quantiles([100.0 * f for f in fractions], 6),
        "other_fee_per_leg": other_fee,
        "kraken_fee_per_leg_pct": None,
        "tiers": None,
    }
    if other_fee is None:
        return out
    out["kraken_fee_per_leg_pct"] = _quantiles([100.0 * (f - other_fee) for f in fractions], 6)
    rows = []
    for label, minimum_volume, fee in tiers:
        profitable = sum(1 for f in fractions if f - fee - other_fee > 0)
        rows.append({"tier": label, "min_30d_crypto_volume_usd": minimum_volume, "kraken_fee_per_leg": fee,
                     "profitable": profitable, "episodes": len(fractions),
                     "share": round(profitable / len(fractions), 4) if fractions else None})
    out["tiers"] = rows
    return out


def depth_summary(episodes: Sequence[Episode]) -> dict[str, Any]:
    """Kraken top-of-book size on the side taken: median and p90 in base units and in USD.

    Only episodes with a recorded top-of-book quantity count (sessions have it; replays do not).
    """
    base: list[float] = []
    usd: list[float] = []
    below_notional = 0
    for episode in episodes:
        qty = episode.first.kraken_top_qty
        if qty is None or not math.isfinite(qty) or qty <= 0:
            continue
        first = episode.first
        mid = (first.buy_price + first.sell_price) / 2.0
        base.append(float(qty))
        usd.append(float(qty) * notional_usd_per_unit(episode.pair, mid))
        if qty < NOTIONAL_BASE:
            below_notional += 1
    return {"episodes": len(episodes), "with_depth": len(base),
            "qty_base": _quantiles(base, 2), "qty_usd": _quantiles(usd, 2),
            "below_notional": below_notional}


def truefx_control(pair: str, kraken: Sequence[Quote], truefx: Sequence[Quote],
                   duka: Sequence[Quote]) -> dict[str, Any]:
    """Validate the Dukascopy data and the clocks against TrueFX, which shares Kraken's local clock.

    TrueFX minus Dukascopy mid should be near zero with a tiny spread if Dukascopy's prices and the clock
    alignment are sound; whatever offset Kraken shows then belongs to Kraken. The TrueFX-vs-Dukascopy lag
    uses the same estimator as Kraken-vs-Dukascopy.
    """
    lag = estimate_lag(truefx, duka)
    return {
        "truefx_quotes": len(truefx),
        "truefx_vs_dukascopy_lag": lag,
        "kraken_vs_truefx_lag": estimate_lag(kraken, truefx),
        "truefx_minus_dukascopy": venue_basis(pair, truefx, duka, lag_ms=lag["lag_ms"]),
        "kraken_minus_truefx": venue_basis(pair, kraken, truefx, lag_ms=0),
    }


def three_way_basis(pair: str, kraken: Sequence[Quote], bitstamp: Sequence[Quote],
                    duka: Sequence[Quote]) -> dict[str, Any]:
    """Kraken vs Bitstamp vs Dukascopy mid basis, in pips.

    Kraken and Bitstamp share the local clock (lag 0 between them). Each is aligned to Dukascopy with its
    own estimated lag, both reported.
    """
    lag_k = estimate_lag(kraken, duka)
    lag_b = estimate_lag(bitstamp, duka)
    return {
        "kraken_vs_dukascopy_lag": lag_k,
        "bitstamp_vs_dukascopy_lag": lag_b,
        "kraken_minus_bitstamp": venue_basis(pair, kraken, bitstamp, lag_ms=0),
        "kraken_minus_dukascopy": venue_basis(pair, kraken, duka, lag_ms=lag_k["lag_ms"]),
        "bitstamp_minus_dukascopy": venue_basis(pair, bitstamp, duka, lag_ms=lag_b["lag_ms"]),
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

def _fee_block(episodes: Sequence[Episode], scenarios: Mapping[str, Mapping[str, float]]) -> dict[str, Any]:
    return {scenario: _fee_summary(episodes, scenario, fees) for scenario, fees in scenarios.items()}


def _row_valuation(episodes: Sequence[Episode], scenarios: Mapping[str, Mapping[str, float]],
                   other_fee: float | None) -> dict[str, Any]:
    return {
        "gross_usd": round(sum(episode_gross_usd(e) for e in episodes), 2),
        "fee_scenarios": _fee_block(episodes, scenarios),
        "breakeven": breakeven_summary(episodes, other_fee=other_fee),
        "depth": depth_summary(episodes),
    }


def analyse_window(kraken_by_pair: Mapping[str, Sequence[Quote]], duka_by_pair: Mapping[str, Sequence[Quote]],
                   old_gaps: Sequence[Mapping[str, Any]], lags: Mapping[str, int],
                   *, max_ages: Sequence[int] = MAX_AGE_VALUES, venue_b: str = "dukascopy",
                   scenarios: Mapping[str, Mapping[str, float]] | None = None,
                   exclude_pairs: Iterable[str] = ()) -> dict[str, Any]:
    """Crosses, episodes, persistence, old-gap overlap, P&L and break-even for every max-age setting.

    `scenarios` are the fee scenarios to value (default: the published-fee FEE_SCENARIOS; pass {} for a
    venue whose fees are unverified, which leaves gross and break-even figures only). Pooled rows leave
    out `exclude_pairs` (feed-defect pairs); per-pair rows still show them.
    """
    scenarios = FEE_SCENARIOS if scenarios is None else scenarios
    other_fee = DUKASCOPY_ENTRY_FEE if venue_b == "dukascopy" else None
    excluded = set(exclude_pairs)
    results: dict[str, Any] = {}
    for max_age in max_ages:
        crosses_by_pair: dict[str, list[Cross]] = {}
        episodes_by_pair: dict[str, list[Episode]] = {}
        crosses_by_key: dict[tuple[str, str], list[Cross]] = {}
        for pair, kraken in kraken_by_pair.items():
            duka = duka_by_pair.get(pair) or []
            crosses = detect_crosses(pair, kraken, duka, lag_ms=lags.get(pair, 0), max_age_ms=max_age,
                                     venue_b=venue_b)
            episodes = group_episodes(crosses)
            crosses_by_pair[pair] = crosses
            episodes_by_pair[pair] = episodes
            for cross in crosses:
                crosses_by_key.setdefault((pair, cross.direction), []).append(cross)

        included = [pair for pair in kraken_by_pair if pair not in excluded]
        all_episodes = [e for pair in included for e in episodes_by_pair[pair]]
        by_pair: dict[str, Any] = {}
        persist_by_pair: dict[str, dict[str, Any]] = {}
        for pair in kraken_by_pair:
            eps = episodes_by_pair[pair]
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
                **_row_valuation(eps, scenarios, other_fee),
            }
        results[str(max_age)] = {
            "max_age_ms": max_age,
            "excluded_pairs": sorted(excluded & set(kraken_by_pair)),
            "crosses": sum(len(crosses_by_pair[pair]) for pair in included),
            "episodes": len(all_episodes),
            "size_pips": _pips_summary([e.first.size_pips for e in all_episodes]),
            "persistence": _merge_persistence({pair: persist_by_pair[pair] for pair in included}),
            "old_detector": old_gap_overlap(
                [g for g in old_gaps if g.get("pair") in included],
                {k: v for k, v in crosses_by_key.items() if k[0] in included},
                analysed_pairs=included),
            **_row_valuation(all_episodes, scenarios, other_fee),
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
            "gross_usd": result["gross_usd"],
            "fee_scenarios": result["fee_scenarios"],
            "by_pair": {
                pair: {
                    "crosses": row["crosses"], "episodes": row["episodes"], "gross_usd": row["gross_usd"],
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


def _defective_from_quality(quality: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return [pair for pair, row in quality.items()
            if (row.get("kraken_share_over_10x_dukascopy") or 0.0) > 0.5]


def analyse(kraken_by_pair: Mapping[str, Sequence[Quote]], duka_by_pair: Mapping[str, Sequence[Quote]],
            old_gaps: Sequence[Mapping[str, Any]], *, name: str, kind: str, path: str,
            primary_max_age_ms: int = 1000, venue_b: str = "dukascopy",
            truefx_by_pair: Mapping[str, Sequence[Quote]] | None = None,
            dukascopy_by_pair: Mapping[str, Sequence[Quote]] | None = None,
            dukascopy_missing_hours: Sequence[int] = ()) -> dict[str, Any]:
    """Full analysis of one input.

    `duka_by_pair` is the leg-B series (Dukascopy, or Bitstamp when venue_b == "bitstamp"). In bitstamp
    mode lag 0 is applied (same local clock) and the lag search is only reported; no fee scenario is
    applied (Bitstamp fees are unverified). `truefx_by_pair` enables the TrueFX control and, in bitstamp
    mode, `dukascopy_by_pair` enables the Kraken/Bitstamp/Dukascopy three-way basis.
    """
    if venue_b not in VENUE_B_CHOICES:
        raise ValueError(f"venue_b must be one of {VENUE_B_CHOICES}")
    bitstamp = venue_b == "bitstamp"
    scenarios: dict[str, dict[str, float]] = {} if bitstamp else dict(FEE_SCENARIOS)

    lags: dict[str, int] = {}
    clock: dict[str, Any] = {}
    for pair in kraken_by_pair:
        estimate = estimate_lag(kraken_by_pair[pair], duka_by_pair.get(pair) or [])
        clock[pair] = dict(estimate)
        lags[pair] = 0 if bitstamp else estimate["lag_ms"]
        if bitstamp:
            clock[pair]["applied_lag_ms"] = 0
    quality = {pair: quote_quality(pair, quotes, duka_by_pair.get(pair) or [])
               for pair, quotes in kraken_by_pair.items()}
    defective = _defective_from_quality(quality)

    max_ages = sorted(set(MAX_AGE_VALUES) | {primary_max_age_ms})
    base = analyse_window(kraken_by_pair, duka_by_pair, old_gaps, lags, max_ages=max_ages, venue_b=venue_b,
                          scenarios=scenarios, exclude_pairs=defective)

    sensitivity: dict[str, Any] = {}
    if not bitstamp:
        for label, shift in (("minus_250ms", -LAG_SENSITIVITY_MS), ("plus_250ms", LAG_SENSITIVITY_MS)):
            shifted = {pair: lag + shift for pair, lag in lags.items()}
            sensitivity[label] = {
                "lag_shift_ms": shift,
                "lags_ms": shifted,
                "results": _summarise_lag_sensitivity(
                    analyse_window(kraken_by_pair, duka_by_pair, old_gaps, shifted, max_ages=max_ages,
                                   venue_b=venue_b, scenarios=scenarios, exclude_pairs=defective)),
            }

    all_ts = [q.ts_ms for quotes in kraken_by_pair.values() for q in quotes]
    out: dict[str, Any] = {
        "input": {
            "kind": kind, "name": name, "path": path,
            "venue_b": venue_b,
            "pairs": sorted(kraken_by_pair),
            "start_ms": min(all_ts) if all_ts else None,
            "end_ms": max(all_ts) if all_ts else None,
            "quotes": {pair: {"kraken": len(quotes), venue_b: len(duka_by_pair.get(pair) or [])}
                       for pair, quotes in kraken_by_pair.items()},
        },
        "config": {
            "venue_b": venue_b,
            "primary_max_age_ms": primary_max_age_ms,
            "max_age_values_ms": max_ages,
            "episode_tolerance_ms": DEFAULT_TOLERANCE_MS,
            "notional_base_units": NOTIONAL_BASE,
            "fee_scenarios": {scenario: {"kraken_per_leg": f["kraken"], "dukascopy_per_leg": f["other"]}
                              for scenario, f in scenarios.items()},
            "fee_labels": {scenario: FEE_SCENARIO_LABELS.get(scenario, scenario) for scenario in scenarios},
            "fees_verified_on": FEES_VERIFIED_ON,
            "fee_sources": FEE_SOURCES,
            "kraken_fx_taker_tiers": [{"tier": label, "min_30d_crypto_volume_usd": volume,
                                       "kraken_fee_per_leg": fee}
                                      for label, volume, fee in KRAKEN_FX_TAKER_TIERS],
            "dukascopy_swfx_usd_per_million": list(DUKASCOPY_SWFX_USD_PER_MILLION),
            "breakeven_dukascopy_fee_per_leg": None if bitstamp else DUKASCOPY_ENTRY_FEE,
            "fee_note": (BITSTAMP_FEE_NOTE if bitstamp else
                         "Published fees verified on 2026-12-07 (Kraken fee page, Kraken stablecoin FX fee "
                         "article, Dukascopy SWFX fee schedule). Fiat/fiat trades do not count toward "
                         "Kraken's 30-day volume, so an FX-only account stays at the 0.20% tier."),
            "lag_search_ms": LAG_RANGE_MS, "lag_step_ms": LAG_STEP_MS,
            "lag_sensitivity_ms": None if bitstamp else LAG_SENSITIVITY_MS,
            "old_gap_window_ms": OLD_GAP_WINDOW_MS,
            "persistence_horizons_ms": list(PERSISTENCE_HORIZONS_MS),
            "excluded_pairs": sorted(set(defective)),
        },
        "clock_alignment": {
            "definition": (f"lag_ms is added to {venue_b.capitalize()} timestamps to put them on the Kraken "
                           "(local receive) clock" + ("; Kraken and Bitstamp share the local clock, so "
                                                     "the search is reported only and lag 0 is applied"
                                                     if bitstamp else "")),
            "per_pair": clock,
        },
        "quote_quality": quality,
        "venue_basis": {pair: venue_basis(pair, quotes, duka_by_pair.get(pair) or [], lag_ms=lags[pair])
                        for pair, quotes in kraken_by_pair.items()},
        "results": base,
        "lag_sensitivity": sensitivity,
        "notes": [
            "Only executable crosses count: one venue's bid must exceed the other venue's ask.",
            "Episodes are one hypothetical trade each, valued at the first observation, as in paper_ledger.",
            "The capped net uses Kraken's recorded top-of-book quantity where depth exists (sessions only).",
            "Dukascopy and Bitstamp volume fields do not cap size; no latency, slippage or rejection is modelled.",
        ],
    }
    if truefx_by_pair:
        duka_for_control = duka_by_pair if not bitstamp else (dukascopy_by_pair or {})
        control = {pair: truefx_control(pair, kraken_by_pair[pair], truefx_by_pair[pair],
                                        duka_for_control.get(pair) or [])
                   for pair in kraken_by_pair
                   if truefx_by_pair.get(pair) and duka_for_control.get(pair)}
        if control:
            out["truefx_control"] = control
    if bitstamp:
        out["dukascopy_missing_hours_ms"] = list(dukascopy_missing_hours)
        if dukascopy_by_pair:
            three = {pair: three_way_basis(pair, kraken_by_pair[pair], duka_by_pair[pair],
                                           dukascopy_by_pair[pair])
                     for pair in kraken_by_pair
                     if duka_by_pair.get(pair) and dukascopy_by_pair.get(pair)}
            if three:
                out["three_way"] = three
    else:
        out["dukascopy_missing_hours_ms"] = list(dukascopy_missing_hours)
    return out


# ----------------------------------------------------------------------------------------------------
# Input loaders
# ----------------------------------------------------------------------------------------------------

def _pair_from_symbol(symbol: str) -> str:
    symbol = symbol.upper().replace("/", "")
    return f"{symbol[:3]}/{symbol[3:]}" if len(symbol) == 6 else symbol


def _quote_from_row(row: Mapping[str, Any]) -> Quote:
    """A Quote on the local receive clock from a spot.jsonl-style row, with top-of-book depth if present."""
    depth = row.get("depth") or {}
    bids, asks = depth.get("bids") or [], depth.get("asks") or []
    bid_qty = float(bids[0]["qty"]) if bids else row.get("bid_qty")
    ask_qty = float(asks[0]["qty"]) if asks else row.get("ask_qty")
    return Quote(int(row["recv_ts_ms"]), float(row["bid"]), float(row["ask"]), bid_qty, ask_qty)


def read_quote_rows(path: Path, providers: Iterable[str]) -> dict[str, dict[str, list[Quote]]]:
    """provider -> pair -> time-sorted quotes from a spot.jsonl-style file."""
    wanted = set(providers)
    out: dict[str, dict[str, list[Quote]]] = {provider: {} for provider in wanted}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            provider = row.get("provider")
            if provider not in wanted:
                continue
            pair = _pair_from_symbol(str(row["symbol"]))
            out[provider].setdefault(pair, []).append(_quote_from_row(row))
    for by_pair in out.values():
        for quotes in by_pair.values():
            quotes.sort(key=lambda q: q.ts_ms)
    return out


def load_session(directory: Path) -> tuple[dict[str, list[Quote]], list[dict[str, Any]], dict[str, Any],
                                            dict[str, list[Quote]]]:
    """Kraken quotes, old Kraken-vs-TrueFX gaps, source paths and the session's TrueFX quotes."""
    spot_path = directory / "spot.jsonl"
    opportunities_path = directory / "opportunities.jsonl"
    if not spot_path.exists():
        raise FileNotFoundError(f"missing {spot_path}")
    rows = read_quote_rows(spot_path, ("kraken", "truefx"))
    kraken, truefx = rows["kraken"], rows["truefx"]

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
    return kraken, old_gaps, {"spot": str(spot_path), "opportunities": str(opportunities_path)}, truefx


def load_replay(path: Path) -> tuple[dict[str, list[Quote]], list[dict[str, Any]], dict[str, Any],
                                      dict[str, list[Quote]]]:
    """Kraken quotes, old gaps, source info and the replay's TrueFX quotes (quotes.truefx)."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    pair = str(payload.get("pair") or _pair_from_symbol(str(payload.get("symbol") or "")))
    pair = pair if "/" in pair else _pair_from_symbol(pair)
    kraken = [Quote(int(ts), float(bid), float(ask)) for ts, bid, ask in payload["quotes"]["kraken"]]
    kraken.sort(key=lambda q: q.ts_ms)
    truefx = [Quote(int(ts), float(bid), float(ask)) for ts, bid, ask in payload["quotes"].get("truefx") or []]
    truefx.sort(key=lambda q: q.ts_ms)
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
    return ({pair: kraken}, old_gaps, {"replay": str(path), "pair": pair},
            {pair: truefx} if truefx else {})


def utc_dates(start_ms: int, end_ms: int) -> list[str]:
    """UTC calendar dates (YYYY-MM-DD) touched by [start_ms, end_ms]."""
    first = datetime.fromtimestamp(start_ms / 1000, UTC).date()
    last = datetime.fromtimestamp(end_ms / 1000, UTC).date()
    days = (last - first).days
    return [(first.fromordinal(first.toordinal() + i)).isoformat() for i in range(days + 1)]


def load_bitstamp(directory: Path, start_ms: int, end_ms: int, *, margin_ms: int = 60_000
                  ) -> tuple[dict[str, list[Quote]], list[str]]:
    """Bitstamp quotes for the UTC date(s) covering [start, end] (+/- margin) from <dir>/<date>/bitstamp.jsonl.

    Bitstamp rows use the same schema and the same local receive clock as the Kraken recording. Returns
    (pair -> quotes, list of date files read).
    """
    by_pair: dict[str, list[Quote]] = {}
    read: list[str] = []
    for date in utc_dates(start_ms - margin_ms, end_ms + margin_ms):
        path = directory / date / "bitstamp.jsonl"
        if not path.exists():
            continue
        read.append(str(path))
        for pair, quotes in read_quote_rows(path, ("bitstamp",))["bitstamp"].items():
            by_pair.setdefault(pair, []).extend(
                q for q in quotes if start_ms - margin_ms <= q.ts_ms <= end_ms + margin_ms)
    for quotes in by_pair.values():
        quotes.sort(key=lambda q: q.ts_ms)
    return by_pair, read


DEFAULT_BITSTAMP_DIR = Path(__file__).resolve().parent / "recordings_bitstamp"


def run_input(*, session: Path | None, replay: Path | None, primary_max_age_ms: int = 1000,
              venue_b: str = "dukascopy", bitstamp_dir: Path | None = None) -> tuple[dict[str, Any], str]:
    if bool(session) == bool(replay):
        raise SystemExit("give exactly one of --session or --replay")
    if venue_b not in VENUE_B_CHOICES:
        raise SystemExit(f"--venue-b must be one of {', '.join(VENUE_B_CHOICES)}")
    if session:
        kraken, old_gaps, paths, truefx = load_session(session)
        name, kind, path = session.name, "session", str(session)
    else:
        assert replay is not None
        kraken, old_gaps, paths, truefx = load_replay(replay)
        name, kind, path = replay.stem, "replay", str(replay)
    if not kraken:
        raise SystemExit(f"no Kraken quotes found in {path}")
    start = min(q.ts_ms for quotes in kraken.values() for q in quotes)
    end = max(q.ts_ms for quotes in kraken.values() for q in quotes)

    def fetch_dukascopy(pairs: Iterable[str]) -> tuple[dict[str, list[Quote]], list[int]]:
        ticks: dict[str, list[Quote]] = {}
        missing: set[int] = set()
        for pair in pairs:
            gone: list[int] = []
            ticks[pair] = load_dukascopy(pair, start, end, missing_hours=gone)
            missing.update(gone)
            print(f"{name} {pair}: {len(ticks[pair])} Dukascopy ticks"
                  + (f", {len(gone)} hour(s) not published" if gone else ""), file=sys.stderr)
        return ticks, sorted(missing)

    if venue_b == "dukascopy":
        duka, missing = fetch_dukascopy(kraken)
        if not any(duka.values()):
            raise SystemExit(f"no Dukascopy ticks published yet for {name}: skipped")
        for pair in kraken:
            print(f"{name} {pair}: {len(kraken[pair])} Kraken quotes", file=sys.stderr)
        result = analyse(kraken, duka, old_gaps, name=name, kind=kind, path=path,
                         primary_max_age_ms=primary_max_age_ms, venue_b="dukascopy",
                         truefx_by_pair=truefx, dukascopy_missing_hours=missing)
        result["source"] = paths
        return result, name

    directory = bitstamp_dir or DEFAULT_BITSTAMP_DIR
    bitstamp, files = load_bitstamp(directory, start, end)
    pairs = [pair for pair in kraken if bitstamp.get(pair)]
    if not pairs:
        raise SystemExit(f"no Bitstamp quotes for {name} under {directory} (dates {', '.join(utc_dates(start, end))})")
    kraken = {pair: kraken[pair] for pair in pairs}
    bitstamp = {pair: bitstamp[pair] for pair in pairs}
    # Dukascopy is optional here: it only adds the three-way basis and the TrueFX control.
    try:
        duka, missing = fetch_dukascopy(pairs)
    except RuntimeError as exc:
        print(f"{name}: Dukascopy unavailable ({exc}); three-way comparison skipped", file=sys.stderr)
        duka, missing = {}, []
    duka = {pair: ticks for pair, ticks in duka.items() if ticks}
    for pair in pairs:
        print(f"{name} {pair}: {len(kraken[pair])} Kraken quotes, {len(bitstamp[pair])} Bitstamp quotes",
              file=sys.stderr)
    result = analyse(kraken, bitstamp, old_gaps, name=f"{name}_bitstamp", kind=kind, path=path,
                     primary_max_age_ms=primary_max_age_ms, venue_b="bitstamp",
                     truefx_by_pair={p: truefx[p] for p in pairs if p in truefx},
                     dukascopy_by_pair=duka, dukascopy_missing_hours=missing)
    result["source"] = {**paths, "bitstamp_files": files}
    return result, f"{name}_bitstamp"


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


def _fee_str(fraction: float) -> str:
    """A fee fraction as a percent string: 0.002 -> 0.20%, 0.00001 -> 0.001%."""
    text = f"{100.0 * fraction:.3f}"
    whole, _, decimals = text.partition(".")
    decimals = decimals.rstrip("0").ljust(2, "0")
    return f"{whole}.{decimals}%"


def _pct_value(value: Any, places: int = 4) -> str:
    """A value that is already a percentage (e.g. 0.0372 means 0.0372%)."""
    return "n/a" if value is None else f"{float(value):.{places}f}%"


def _venue_b(result: Mapping[str, Any]) -> str:
    return str((result.get("config") or {}).get("venue_b") or "dukascopy")


def _venue_label(result: Mapping[str, Any]) -> str:
    return _venue_b(result).capitalize()


def _scenarios(result: Mapping[str, Any]) -> list[str]:
    return list((result.get("config") or {}).get("fee_scenarios") or {})


def _primary(result: Mapping[str, Any]) -> Mapping[str, Any]:
    return result["results"][str(result["config"]["primary_max_age_ms"])]


def _clock_table(result: Mapping[str, Any]) -> list[str]:
    if _venue_b(result) == "bitstamp":
        lines = ["| Pair | Estimated lag (ms, reported only) | Correlation | 1-s grid points | Lag applied (ms) |",
                 "|---|---:|---:|---:|---:|"]
        for pair, row in result["clock_alignment"]["per_pair"].items():
            lines.append(f"| {pair} | {row['lag_ms']:+d} | {row['correlation']:.4f} | {row['points']} | "
                         f"{row.get('applied_lag_ms', 0):+d} |")
        return lines
    lines = ["| Pair | Lag applied (ms) | Correlation | 1-s grid points |", "|---|---:|---:|---:|"]
    for pair, row in result["clock_alignment"]["per_pair"].items():
        lines.append(f"| {pair} | {row['lag_ms']:+d} | {row['correlation']:.4f} | {row['points']} |")
    return lines


def _persistence_cell(row: Mapping[str, Any]) -> str:
    return " / ".join(_pct(row.get(key, {}).get("share")) for key in ("1s", "2s", "5s"))


def _quality_table(result: Mapping[str, Any]) -> list[str]:
    other = _venue_label(result)
    lines = [f"| Pair | Kraken median spread (pips) | Kraken p10-p90 | {other} median spread (pips) | "
             f"Kraken quotes over 10x {other} |",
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
    other = _venue_label(result)
    lines = [f"| Pair | Joins | Mean Kraken - {other} (pips) | Std dev | First half | Second half |",
             "|---|---:|---:|---:|---:|---:|"]
    for pair, row in (result.get("venue_basis") or {}).items():
        lines.append(f"| {pair} | {row['n']} | {_num(row['mean_pips'], 2)} | {_num(row['sd_pips'], 2)} | "
                     f"{_num(row['first_half_mean_pips'], 2)} | {_num(row['second_half_mean_pips'], 2)} |")
    return lines


def _defective_pairs(result: Mapping[str, Any]) -> list[str]:
    return _defective_from_quality(result.get("quote_quality") or {})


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


def _rows_for(row: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """Per-pair rows followed by the pooled row (which leaves out feed-defect pairs)."""
    excluded = set(row.get("excluded_pairs") or [])
    out = [(f"{pair} (defective feed, not pooled)" if pair in excluded else pair, pair_row)
           for pair, pair_row in row["by_pair"].items()]
    label = "All pairs" + (f" (excl. {', '.join(row['excluded_pairs'])})" if row.get("excluded_pairs") else "")
    out.append((label, row))
    return out


def _fee_table(result: Mapping[str, Any]) -> list[str]:
    scenarios = _scenarios(result)
    if not scenarios:
        lines = ["| Max age | Pair | Episodes | Gross |", "|---:|---|---:|---:|"]
        for max_age in sorted(result["results"], key=int):
            for pair, pair_row in _rows_for(result["results"][max_age]):
                lines.append(f"| {max_age} | {pair} | {pair_row['episodes']} | {_usd(pair_row['gross_usd'])} |")
        return lines
    lines = ["| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |",
             "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for max_age in sorted(result["results"], key=int):
        for pair, pair_row in _rows_for(result["results"][max_age]):
            for scenario, fee in pair_row["fee_scenarios"].items():
                capped = _usd(fee["capped_net_usd"]) if fee["capped_episodes"] else "n/a"
                lines.append(
                    f"| {max_age} | {pair} | {scenario} | {fee['episodes']} | {_usd(fee['gross_usd'])} | "
                    f"{_usd(fee['costs_usd'])} | {_usd(fee['net_usd'])} | {fee['profitable_episodes']} | "
                    f"{_usd(fee['profitable_net_usd'])} | {capped} |")
    return lines


def _breakeven_table(result: Mapping[str, Any]) -> list[str]:
    bitstamp = _venue_b(result) == "bitstamp"
    if bitstamp:
        lines = ["| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | "
                 "Median (% of notional, both legs) | p90 (% of notional) |",
                 "|---:|---|---:|---:|---:|---:|---:|"]
    else:
        lines = ["| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | "
                 "Break-even Kraken fee per leg, median (% of notional) | p90 (% of notional) |",
                 "|---:|---|---:|---:|---:|---:|---:|"]
    for max_age in sorted(result["results"], key=int):
        for pair, pair_row in _rows_for(result["results"][max_age]):
            be = pair_row["breakeven"]
            pips = be["total_fee_pips"]
            if bitstamp:
                total = be["total_fee_pct_of_notional"]
                lines.append(f"| {max_age} | {pair} | {be['episodes']} | {_num(pips['median'], 2)} | "
                             f"{_num(pips['p90'], 2)} | {_pct_value(total['median'])} | "
                             f"{_pct_value(total['p90'])} |")
            else:
                kraken = be["kraken_fee_per_leg_pct"] or {}
                lines.append(f"| {max_age} | {pair} | {be['episodes']} | {_num(pips['median'], 2)} | "
                             f"{_num(pips['p90'], 2)} | {_pct_value(kraken.get('median'))} | "
                             f"{_pct_value(kraken.get('p90'))} |")
    return lines


def _tier_table(result: Mapping[str, Any]) -> list[str]:
    tiers = [(t["tier"], t["kraken_fee_per_leg"]) for t in result["config"]["kraken_fx_taker_tiers"]]
    head = " | ".join(f"{label} ({_fee_str(fee)})" for label, fee in tiers)
    lines = [f"| Max age | Pair | Episodes | {head} |", "|---:|---|---:|" + "---:|" * len(tiers)]
    for max_age in sorted(result["results"], key=int):
        for pair, pair_row in _rows_for(result["results"][max_age]):
            be = pair_row["breakeven"]
            cells = " | ".join(_pct(t["share"]) for t in (be["tiers"] or []))
            lines.append(f"| {max_age} | {pair} | {be['episodes']} | {cells} |")
    return lines


def _depth_table(result: Mapping[str, Any]) -> list[str]:
    scenarios = _scenarios(result)
    head = "".join(f" Capped net {s} |" for s in scenarios)
    lines = ["| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | "
             f"Median (USD) | p90 (USD) |{head}",
             "|---:|---|---:|---:|---:|---:|---:|---:|" + "---:|" * len(scenarios)]
    for max_age in sorted(result["results"], key=int):
        for pair, pair_row in _rows_for(result["results"][max_age]):
            d = pair_row["depth"]
            capped = "".join(
                f" {_usd(fee['capped_net_usd']) if fee['capped_episodes'] else 'n/a'} |"
                for fee in pair_row["fee_scenarios"].values())
            lines.append(f"| {max_age} | {pair} | {d['episodes']} | {d['with_depth']} | "
                         f"{_num(d['qty_base']['median'], 0)} | {_num(d['qty_base']['p90'], 0)} | "
                         f"{_usd(d['qty_usd']['median'])} | {_usd(d['qty_usd']['p90'])} |{capped}")
    return lines


def _sensitivity_table(result: Mapping[str, Any]) -> list[str]:
    scenarios = _scenarios(result)
    head = "".join(f" {s} net |" for s in scenarios)
    lines = [f"| Clock shift | Max age (ms) | Crosses | Episodes | Gross |{head}",
             "|---|---:|---:|---:|---:|" + "---:|" * len(scenarios)]
    for label in ("minus_250ms", "plus_250ms"):
        block = result["lag_sensitivity"][label]
        for max_age in sorted(block["results"], key=int):
            row = block["results"][max_age]
            nets = "".join(f" {_usd(row['fee_scenarios'][s]['net_usd'])} |" for s in scenarios)
            lines.append(f"| {block['lag_shift_ms']:+d} ms | {max_age} | {row['crosses']} | "
                         f"{row['episodes']} | {_usd(row['gross_usd'])} |{nets}")
    return lines


def _control_tables(control: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = ["| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | "
             "Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |",
             "|---|---:|---|---:|---:|---:|---:|---:|"]
    for pair, row in control.items():
        b, lag = row["truefx_minus_dukascopy"], row["truefx_vs_dukascopy_lag"]
        lines.append(f"| {pair} | {row['truefx_quotes']} | {lag['lag_ms']:+d} / {lag['correlation']:.4f} | "
                     f"{b['n']} | {_num(b['mean_pips'], 2)} | {_num(b['sd_pips'], 2)} | "
                     f"{_num(b['first_half_mean_pips'], 2)} | {_num(b['second_half_mean_pips'], 2)} |")
    lines += ["", "| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | "
              "Kraken vs TrueFX lag (ms) / corr. |",
              "|---|---:|---:|---:|---:|---:|---|"]
    for pair, row in control.items():
        b, lag = row["kraken_minus_truefx"], row.get("kraken_vs_truefx_lag") or {"lag_ms": 0, "correlation": 0.0}
        lines.append(f"| {pair} | {b['n']} | {_num(b['mean_pips'], 2)} | {_num(b['sd_pips'], 2)} | "
                     f"{_num(b['first_half_mean_pips'], 2)} | {_num(b['second_half_mean_pips'], 2)} | "
                     f"{lag['lag_ms']:+d} / {lag['correlation']:.4f} |")
    return lines


def _control_sentence(result: Mapping[str, Any]) -> str:
    control = result.get("truefx_control") or {}
    bad = set(_defective_pairs(result))
    usable = {pair: row for pair, row in control.items() if pair not in bad}
    means = [abs(row["truefx_minus_dukascopy"]["mean_pips"]) for row in usable.values()
             if row["truefx_minus_dukascopy"]["mean_pips"] is not None]
    sds = [row["truefx_minus_dukascopy"]["sd_pips"] for row in usable.values()
           if row["truefx_minus_dukascopy"]["sd_pips"] is not None]
    if not means:
        return "TrueFX and Dukascopy could not be joined, so the control gives no evidence either way."
    names = ", ".join(usable)
    skipped = f" ({', '.join(sorted(bad))} left out: Kraken's recorded book is defective there.)" if bad else ""
    if max(means) <= 0.25 and max(sds) <= 0.5:
        return (f"On {names}, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is "
                f"{max(means):.2f} pip and the largest standard deviation is {max(sds):.2f} pip. Two "
                f"independent feeds sitting on top of each other means the Dukascopy data and the clock "
                f"alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the "
                f"Kraken - TrueFX table shows the same offset).{skipped}")
    return (f"On {names}, TrueFX and Dukascopy differ by up to {max(means):.2f} pip on average (standard "
            f"deviation up to {max(sds):.2f} pip). That is larger than expected for two good feeds, so the "
            f"Dukascopy data or the clock alignment may be at fault and the Kraken offset cannot be "
            f"attributed to Kraken alone.{skipped}")


def _three_way_table(three: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = ["| Pair | Kraken - Bitstamp (pips) | Std dev | Kraken - Dukascopy | Std dev | "
             "Bitstamp - Dukascopy | Std dev | Kraken / Bitstamp lag vs Dukascopy (ms) |",
             "|---|---:|---:|---:|---:|---:|---:|---|"]
    for pair, row in three.items():
        kb, kd, bd = row["kraken_minus_bitstamp"], row["kraken_minus_dukascopy"], row["bitstamp_minus_dukascopy"]
        lines.append(f"| {pair} | {_num(kb['mean_pips'], 2)} | {_num(kb['sd_pips'], 2)} | "
                     f"{_num(kd['mean_pips'], 2)} | {_num(kd['sd_pips'], 2)} | "
                     f"{_num(bd['mean_pips'], 2)} | {_num(bd['sd_pips'], 2)} | "
                     f"{row['kraken_vs_dukascopy_lag']['lag_ms']:+d} / "
                     f"{row['bitstamp_vs_dukascopy_lag']['lag_ms']:+d} |")
    return lines


def _hour_text(hours_ms: Sequence[int]) -> str:
    return ", ".join(datetime.fromtimestamp(h / 1000, UTC).strftime("%Y-%m-%d %H:00 UTC") for h in hours_ms)


def _first_tier(tier_rows: Sequence[Mapping[str, Any]], *, majority: bool) -> Mapping[str, Any] | None:
    for row in tier_rows:
        profitable = row["profitable"] * 2 > row["episodes"] if majority else row["profitable"] > 0
        if row["episodes"] and profitable:
            return row
    return None


def _pooled_tiers(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    pooled: dict[str, dict[str, Any]] = {}
    for result in results:
        for tier in _primary(result)["breakeven"]["tiers"] or []:
            row = pooled.setdefault(tier["tier"], dict(tier, profitable=0, episodes=0))
            row["profitable"] += tier["profitable"]
            row["episodes"] += tier["episodes"]
    return list(pooled.values())


def _tier_phrase(row: Mapping[str, Any] | None) -> str:
    if row is None:
        return "none of Kraken's tiers"
    volume = row["min_30d_crypto_volume_usd"]
    need = "no crypto volume" if volume <= 0 else f"${volume:,.0f} of 30-day crypto volume"
    return f"the {row['tier']} tier ({_fee_str(row['kraken_fee_per_leg'])} per leg, which needs {need})"


def _headline(results: Sequence[Mapping[str, Any]]) -> list[str]:
    duka = [r for r in results if _venue_b(r) == "dukascopy"]
    bitstamp = [r for r in results if _venue_b(r) == "bitstamp"]
    lines: list[str] = ["## Headline", ""]
    if duka:
        scenarios = list(FEE_SCENARIOS)
        lines += ["All figures use each input's primary max age and one hypothetical $1M trade per episode "
                  "(\"per unit traded\"); pooled rows leave out feed-defect pairs (USD/JPY).", "",
                  "### Value per episode at $1M, three published-fee scenarios", "",
                  "| Input | Max age | Episodes | Gross | " + " | ".join(f"Net {s}" for s in scenarios)
                  + " | Profitable (" + " / ".join(scenarios) + ") |",
                  "|---|---:|---:|---:|" + "---:|" * len(scenarios) + "---|"]
        for r in duka:
            row = _primary(r)
            fees = row["fee_scenarios"]
            lines.append(f"| {r['input']['name']} | {r['config']['primary_max_age_ms']} | {row['episodes']} | "
                         f"{_usd(row['gross_usd'])} | " + " | ".join(_usd(fees[s]["net_usd"]) for s in scenarios)
                         + " | " + " / ".join(str(fees[s]["profitable_episodes"]) for s in scenarios) + " |")
        lines += ["", "### Depth-limited value: Kraken's quoted size on the side taken", "",
                  "| Input | Episodes with depth | Median top-of-book (base units) | p90 | Median (USD) | p90 (USD) | "
                  + " | ".join(f"Capped net {s}" for s in scenarios) + " |",
                  "|---|---:|---:|---:|---:|---:|" + "---:|" * len(scenarios)]
        for r in duka:
            row = _primary(r)
            d = row["depth"]
            fees = row["fee_scenarios"]
            capped = " | ".join(_usd(fees[s]["capped_net_usd"]) if fees[s]["capped_episodes"] else "n/a"
                                for s in scenarios)
            lines.append(f"| {r['input']['name']} | {d['with_depth']} of {d['episodes']} | "
                         f"{_num(d['qty_base']['median'], 0)} | {_num(d['qty_base']['p90'], 0)} | "
                         f"{_usd(d['qty_usd']['median'])} | {_usd(d['qty_usd']['p90'])} | {capped} |")
        lines += ["", "### Break-even fee (no fee assumption except Dukascopy at $35 per $1M)", "",
                  "| Input | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median | "
                  "p90 | First tier with a profitable episode | First tier where most episodes are profitable |",
                  "|---|---:|---:|---:|---:|---|---|"]
        for r in duka:
            be = _primary(r)["breakeven"]
            kraken = be["kraken_fee_per_leg_pct"] or {}
            tiers = be["tiers"] or []
            any_t, most_t = _first_tier(tiers, majority=False), _first_tier(tiers, majority=True)
            lines.append(f"| {r['input']['name']} | {_num(be['total_fee_pips']['median'], 2)} | "
                         f"{_num(be['total_fee_pips']['p90'], 2)} | {_pct_value(kraken.get('median'))} | "
                         f"{_pct_value(kraken.get('p90'))} | {any_t['tier'] if any_t else 'none'} | "
                         f"{most_t['tier'] if most_t else 'none'} |")
        lines.append("")

        total_eps = sum(_primary(r)["episodes"] for r in duka)
        fx_profitable = sum(_primary(r)["fee_scenarios"]["fx_only_account"]["profitable_episodes"] for r in duka)
        medians = [_primary(r)["breakeven"]["kraken_fee_per_leg_pct"]["median"] for r in duka
                   if _primary(r)["breakeven"]["episodes"]]
        pooled = _pooled_tiers(duka)
        any_t, most_t = _first_tier(pooled, majority=False), _first_tier(pooled, majority=True)
        capped_totals = {s: sum(_primary(r)["fee_scenarios"][s]["capped_net_usd"] for r in duka)
                         for s in scenarios}
        capped_n = sum(_primary(r)["depth"]["with_depth"] for r in duka)
        fx_text = ("no episode is profitable" if fx_profitable == 0 else
                   f"{fx_profitable} of {total_eps} episodes are profitable")
        lines += [
            f"- **FX-only account (Kraken 0.20% per leg):** {fx_text} ({fx_profitable} of {total_eps} episodes "
            f"across the inputs above). Kraken does not count fiat/fiat trades toward its 30-day volume, so an "
            f"account that only trades FX stays at 0.20%.",
            (f"- **Break-even Kraken fee:** with Dukascopy at $35 per $1M, the median episode nets zero at a "
             f"Kraken fee of {_pct_value(min(medians), 3)} to {_pct_value(max(medians), 3)} per leg "
             f"(depending on the input), against Kraken's 0.20% entry tier." if medians else
             "- **Break-even Kraken fee:** no episodes."),
            f"- **Tiers:** per unit traded, episodes first become profitable at {_tier_phrase(any_t)}. "
            f"Most episodes become profitable at {_tier_phrase(most_t)}. Those tiers are set by crypto "
            f"volume only, so an FX-only account cannot reach them.",
            (f"- **At Kraken's quoted depth** ({capped_n} episodes with a recorded book): total capped profit is "
             + ", ".join(f"{_usd(capped_totals[s])} for {s}" for s in scenarios)
             + ". The quoted size is thin, so this is far below the $1M-per-episode figures."),
            "",
        ]
    if bitstamp:
        lines += ["### Bitstamp as the second leg (fees unverified: gross and break-even only)", "",
                  "| Input | Max age | Episodes | Gross | Break-even total fee, median (pips) | p90 (pips) | "
                  "Median (% of notional, both legs) | Median top-of-book taken (base units) |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for r in bitstamp:
            row = _primary(r)
            be = row["breakeven"]
            lines.append(f"| {r['input']['name']} | {r['config']['primary_max_age_ms']} | {row['episodes']} | "
                         f"{_usd(row['gross_usd'])} | {_num(be['total_fee_pips']['median'], 2)} | "
                         f"{_num(be['total_fee_pips']['p90'], 2)} | "
                         f"{_pct_value(be['total_fee_pct_of_notional']['median'])} | "
                         f"{_num(row['depth']['qty_base']['median'], 0)} |")
        lines += ["", "Bitstamp's fee schedule was not verified, so no fee scenario is applied to it. The "
                      "break-even figures are the total fee, both legs together, at which the median episode "
                      "nets zero.", ""]
        for r in bitstamp:
            three = r.get("three_way") or {}
            if three:
                lines += ["Three-way mid basis in pips (Kraken - Bitstamp / Kraken - Dukascopy / "
                          "Bitstamp - Dukascopy): " + "; ".join(
                              f"{pair} {_num(row['kraken_minus_bitstamp']['mean_pips'], 2)} / "
                              f"{_num(row['kraken_minus_dukascopy']['mean_pips'], 2)} / "
                              f"{_num(row['bitstamp_minus_dukascopy']['mean_pips'], 2)}"
                              for pair, row in three.items()) + ".", ""]
    return lines


def _input_section(result: Mapping[str, Any]) -> list[str]:
    inp = result["input"]
    other = _venue_label(result)
    bitstamp = _venue_b(result) == "bitstamp"
    primary = str(result["config"]["primary_max_age_ms"])
    shown = str(inp["path"]).replace("\\", "/")
    flag = "--session" if inp["kind"] == "session" else "--replay"
    extra = " --venue-b bitstamp --bitstamp-dir research/recordings_bitstamp" if bitstamp else ""
    lines = [f"## {inp['name']}", "",
             f"Input: `{shown}` ({inp['kind']}, pairs {', '.join(inp['pairs'])}; second leg: {other}).", "",
             "Command:", "", "```",
             f"python -m research.tradable_venue {flag} \"{shown}\" --max-age-ms {primary}{extra} "
             f"--out research/artifacts/tradable_venue_{inp['name']}.json",
             "```", ""]
    missing = result.get("dukascopy_missing_hours_ms") or []
    if missing:
        lines += [f"Dukascopy had not published these hours when this was run, so they were skipped: "
                  f"{_hour_text(missing)}. Crosses cannot appear where Dukascopy has no quote.", ""]
    if bitstamp:
        lines += ["**Fees are unverified for Bitstamp**, so no fee scenario is applied here; gross and "
                  "break-even figures only. Kraken and Bitstamp are recorded on the same local clock, so the "
                  "lag search below is reported but lag 0 is applied.", ""]
    lines += ["### Clock alignment", ""]
    lines += _clock_table(result)
    lines += ["", "### Quote quality", ""]
    lines += _quality_table(result)
    defective = _defective_pairs(result)
    if defective:
        lines += ["", f"Kraken's recorded book is defective for {', '.join(defective)}: its quoted spread "
                      f"exceeds ten times {other}'s for more than half the quotes, so that pair's lag "
                      f"estimate and cross counts describe the feed, not the market, and are excluded from "
                      f"any conclusion and from every pooled row."]
    lines += ["", f"### Venue basis (Kraken mid minus {other} mid)", ""]
    lines += _basis_table(result)
    stable = [pair for pair, row in (result.get("venue_basis") or {}).items()
              if row.get("mean_pips") is not None and abs(row["mean_pips"]) >= 2.0
              and (row.get("sd_pips") or 0.0) <= 1.0]
    if stable:
        lines += ["", f"{', '.join(stable)} sit on a near-constant offset from {other} (mean of at least "
                      f"two pips, standard deviation of at most one pip) through the whole sample. The "
                      f"crosses below are that offset, not repeated fleeting dislocations. An offset this "
                      f"stable is more consistent with a venue markup or a feed/recording artifact than with "
                      f"a price that could be picked off, and it needs live simultaneous books to confirm."]
    if result.get("truefx_control"):
        lines += ["", "### TrueFX control", "",
                  "TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock "
                  "alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.", ""]
        lines += _control_tables(result["truefx_control"])
        lines += ["", _control_sentence(result)]
    if result.get("three_way"):
        lines += ["", "### Three-way basis: Kraken vs Bitstamp vs Dukascopy", ""]
        lines += _three_way_table(result["three_way"])
    elif bitstamp:
        lines += ["", "Dukascopy ticks were not available for this input, so the three-way comparison was skipped."]
    lines += ["", "### Executable crosses and episodes", ""]
    lines += _overview_table(result)
    lines += ["", "### Break-even fee by pair and max age", ""]
    if bitstamp:
        lines += ["Total fee in pips (both legs together) at which the episode nets zero, from its gross; "
                  "the percentage columns are the same figure as a share of leg notional. No fee scenario "
                  "(Bitstamp fees unverified).", ""]
    else:
        lines += ["Total fee in pips is the episode's gross; the Kraken fee per leg is the fee at which the "
                  "episode nets zero with Dukascopy at $35 per $1M (0.0035%). Negative means unprofitable "
                  "even with free Kraken trades.", ""]
    lines += _breakeven_table(result)
    if not bitstamp:
        lines += ["", "### Share of episodes profitable at each Kraken FX tier (Dukascopy at $35 per $1M)", ""]
        lines += _tier_table(result)
    lines += ["", "### Depth: Kraken top-of-book quantity on the side taken", ""]
    lines += _depth_table(result)
    lines += ["", ("### Gross by pair and max age" if bitstamp else
                   "### Gross, costs and net by pair, fee scenario and max age"), ""]
    lines += _fee_table(result)
    if result.get("lag_sensitivity"):
        lines += ["", "### Clock sensitivity (applied lag +/-250 ms)", ""]
        lines += _sensitivity_table(result)
    lines += [""]
    return lines


def render_markdown(results: Sequence[Mapping[str, Any]]) -> str:
    lines: list[str] = [
        "# Tradable-venue cross analysis: Kraken vs Dukascopy (and Bitstamp)",
        "",
        "This replaces the paper's Kraken-vs-TrueFX comparison. TrueFX is an indicative feed, so its "
        "\"gaps\" are not executable. Here the second leg is Dukascopy (or, where recorded, Bitstamp), whose "
        "bid/ask can be traded, and a cross exists only when one venue's bid exceeds the other venue's ask.",
        "",
        "**Method.** Kraken timestamps are local receive times and Dukascopy timestamps are server times. "
        "The per-pair clock lag is the shift applied to Dukascopy that maximises the correlation of "
        "1-second mid changes (search -5000..+5000 ms, 10 ms steps), with a +/-250 ms sensitivity run. "
        "Bitstamp is recorded on the same local clock as Kraken, so lag 0 is applied there and the search is "
        "only reported. Quotes are joined as-of every quote update and both must be younger than the max age "
        "(250, 1000 and 3000 ms are run). Crosses are grouped into episodes of the same pair and "
        "direction no more than 3000 ms apart, and each episode is valued once at its first observation. "
        "Persistence at +1, +2 and +5 s re-joins with a fixed 3 s window, so it measures whether the cross "
        "is still there rather than whether a quote happened to arrive just before the horizon.",
        "",
        f"**Fees are the published schedules, verified on {FEES_VERIFIED_ON}.** Kraken FX pairs, taker per leg "
        f"by 30-day volume tier ({FEE_SOURCES['kraken'][0]}; {FEE_SOURCES['kraken'][1]}): "
        + ", ".join(f"{label} {_fee_str(fee)}" for label, _, fee in KRAKEN_FX_TAKER_TIERS)
        + ". Kraken states that fiat/fiat trades do not count toward the 30-day volume, which is based on "
        "crypto volume only, so an account that trades only FX stays at 0.20%. Dukascopy SWFX commission per "
        f"side, USD per $1M traded ({FEE_SOURCES['dukascopy'][0]}): "
        + ", ".join(f"{v:g}" for v in DUKASCOPY_SWFX_USD_PER_MILLION)
        + " from the entry tier to $3B or more of volume. Scenarios: "
        + "; ".join(f"`{name}` ({FEE_SCENARIO_LABELS[name]})" for name in FEE_SCENARIOS)
        + ". Bitstamp fees were **not** verified, so no scenario is applied to Bitstamp. Notional is $1M of the "
        "base currency. The capped net uses Kraken's recorded top-of-book quantity, where depth exists. No "
        "latency, slippage or fill rejection is modelled.",
        "",
    ]
    lines += _headline(results)
    for result in results:
        lines += _input_section(result)
    lines += [
        "## Caveats", "",
        "- Totals treat every episode as a separate $1M trade. They are not a portfolio return: episodes can "
        "overlap in time, and the same capital cannot fund all of them.",
        "- A persistent one-sided cross is a venue basis, not a fleeting dislocation. Harvesting it assumes "
        "balances on both venues and ignores capital-transfer, withdrawal and counterparty frictions, which "
        "are outside this measurement.",
        "- The session's Kraken recording carries one book level per side, sometimes only tens of units, so "
        "the capped net values that thin recorded size (typically a few hundred dollars, not $1M). Read it as "
        "a direction check only; it is not a fill estimate. Dukascopy and Bitstamp volumes are carried but never "
        "cap size.",
        "- Kraken's lower FX tiers need crypto trading volume (fiat/fiat trades do not count), so the tier "
        "results say what an account with that volume would pay, not that such volume is easy to reach.",
        "- Dukascopy ticks are aggregated quote updates rather than every order-book change, so a 250 ms "
        "max age rejects most joins by construction. One-second and three-second ages are the meaningful "
        "settings for this feed.",
        "- The clock lag is estimated, not observed. The +/-250 ms rerun shows how sensitive the counts "
        "are; a larger true offset would change them further.",
        "- The old-detector overlap maps each Kraken-vs-TrueFX gap to the Kraken side and asks whether an "
        "executable cross existed within +/-1 s in the same direction. It is a share of old detections, not "
        "of old episodes or their P&L.",
        "- Bitstamp fees are unverified; the Bitstamp sections report gross and break-even figures only.",
        "",
        "## Reproduction", "",
        "This markdown is rendered from the per-input JSON artifacts, which are written by the "
        "commands printed in each section. Regenerate it with:", "",
        "```",
        "python -m research.tradable_venue --summary --out research/paper/TRADABLE_VENUE_RESULTS.md",
        "```", "",
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------------------------------

# The first three are required for --summary; the 2026-12-07 pair is included when present.
DEFAULT_ARTIFACTS = {
    "2026-11-17": ARTIFACTS / "tradable_venue_2026-11-17.json",
    "busy-eurusd-2026-11-26": ARTIFACTS / "tradable_venue_busy-eurusd-2026-11-26.json",
    "us-jobs-report-2026-12-04": ARTIFACTS / "tradable_venue_us-jobs-report-2026-12-04.json",
}
OPTIONAL_ARTIFACTS = {
    "2026-12-07": ARTIFACTS / "tradable_venue_2026-12-07.json",
    "2026-12-07_bitstamp": ARTIFACTS / "tradable_venue_2026-12-07_bitstamp.json",
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--session", type=Path, help="recorded session directory with spot.jsonl and opportunities.jsonl")
    source.add_argument("--replay", type=Path, help="committed replay JSON with quotes.kraken and gaps")
    parser.add_argument("--venue-b", choices=VENUE_B_CHOICES, default="dukascopy",
                        help="second tradable leg: Dukascopy ticks (default) or recorded Bitstamp quotes")
    parser.add_argument("--bitstamp-dir", type=Path, default=DEFAULT_BITSTAMP_DIR,
                        help="folder with <UTC date>/bitstamp.jsonl recordings (used with --venue-b bitstamp)")
    parser.add_argument("--max-age-ms", type=int, default=1000,
                        help="primary maximum quote age in ms (250, 1000 and 3000 are always run)")
    parser.add_argument("--out", type=Path, default=None,
                        help="artifact JSON path (or results markdown path with --summary)")
    parser.add_argument("--summary", action="store_true",
                        help="render research/paper/TRADABLE_VENUE_RESULTS.md from the default artifacts")
    args = parser.parse_args(argv)

    if args.summary:
        missing = [str(path) for path in DEFAULT_ARTIFACTS.values() if not path.exists()]
        if missing:
            raise SystemExit(f"missing artifacts: {', '.join(missing)}")
        artifacts = list(DEFAULT_ARTIFACTS.values()) + [p for p in OPTIONAL_ARTIFACTS.values() if p.exists()]
        results = [json.loads(path.read_text(encoding="utf-8")) for path in artifacts]
        out = args.out or PAPER / "TRADABLE_VENUE_RESULTS.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_markdown(results), encoding="utf-8")
        print(f"wrote {out}")
        return 0

    result, name = run_input(session=args.session, replay=args.replay,
                             primary_max_age_ms=args.max_age_ms, venue_b=args.venue_b,
                             bitstamp_dir=args.bitstamp_dir)
    out = args.out or ARTIFACTS / f"tradable_venue_{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    primary = result["results"][str(args.max_age_ms)]
    print(json.dumps({
        "input": name,
        "venue_b": args.venue_b,
        "clock": {pair: row["lag_ms"] for pair, row in result["clock_alignment"]["per_pair"].items()},
        "primary_max_age_ms": args.max_age_ms,
        "crosses": primary["crosses"], "episodes": primary["episodes"],
        "old_gap_overlap": primary["old_detector"],
        "gross_usd": primary["gross_usd"],
        "net_usd": {scenario: fee["net_usd"] for scenario, fee in primary["fee_scenarios"].items()},
        "out": str(out),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
