"""Hypothetical arbitrage P&L for the retail dashboard (display only; nothing is traded or simulated).

The owner's specification (29 Nov 2026): measure the economic value of the detected gaps under IDEAL
execution, not execution performance.
  * Each gap is taken once, the moment it is first detected, at exactly the bid and ask observed then.
  * No latency, price movement, slippage, partial fills or order placement are modelled.
  * Gross P&L is (sell bid - buy ask) x notional; costs are configurable per-leg fees (Kraken's
    entry-tier fee on FX pairs is 0.20% of notional); net = gross - costs.
  * Every value is hypothetical and labelled so in the UI.

One trade per gap EPISODE. The live detector re-reports a continuing gap on every poll (~1.4 s apart);
taking each report as a new trade would multiply the totals by the gap's length. Consecutive detections
of the same pair and direction no further apart than the tracker's gap tolerance (3 poll intervals,
`opportunity_tracker.tracker_config_for_poll_interval`) are one episode, traded at its first detection.

The detector removes the usual Kraken-TrueFX offset from the gap it reports (`estimated_profit_pips`,
`arbitrage_engine._net_of_basis`), while the recorded buy and sell prices are the raw quotes. At the
exact quoted prices the full price difference is therefore the usual offset plus the detected
("unusual") gap; both are returned so the UI can show which part a figure rests on.

Fees and notional are applied in the browser (they are linear), so this module returns per-unit values.
`summarise` mirrors the browser's arithmetic for tests and offline checks.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

DEFAULT_TOLERANCE_MS = 3000
KRAKEN_TAKER_FEE = 0.0020          # 0.20% of notional per leg, Kraken entry tier on FX pairs
DEFAULT_OTHER_FEE = 0.000005       # 0.0005% (~$5 per $1M) per leg: an ASSUMED institutional cost


def pip_size(pair: str) -> float:
    return 0.01 if "JPY" in pair else 0.0001


def usd_per_quote(pair: str, price: float) -> float:
    """USD value of one unit of the pair's quote currency (EUR/USD: 1; USD/JPY: 1 / price)."""
    base, _, quote = pair.partition("/")
    if quote == "USD":
        return 1.0
    if base == "USD" and price:
        return 1.0 / price
    return float("nan")            # a cross without USD: not traded by the live stack


def notional_usd_per_unit(pair: str, price: float) -> float:
    """USD value of one unit of the base currency (EUR/USD: price; USD/JPY: 1)."""
    base, _, quote = pair.partition("/")
    if base == "USD":
        return 1.0
    if quote == "USD":
        return price
    return float("nan")


def _f(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def build_episodes(rows: Iterable[Mapping[str, Any]], tolerance_ms: int = DEFAULT_TOLERANCE_MS) -> List[Dict[str, Any]]:
    """Group compact opportunity rows (`ui_routes.compact_row`) into one hypothetical trade per gap.

    Rows must be in time order (the UI ring is). Returns episodes oldest first.
    """
    open_by_key: Dict[tuple, Dict[str, Any]] = {}
    out: List[Dict[str, Any]] = []
    for r in rows:
        buy, sell, ts = _f(r.get("buy_price")), _f(r.get("sell_price")), r.get("ts_ms")
        pair = str(r.get("pair") or "")
        if buy is None or sell is None or ts is None or "/" not in pair:
            continue
        key = (pair, r.get("buy_venue"), r.get("sell_venue"))
        ep = open_by_key.get(key)
        if ep is not None and int(ts) - ep["end_ms"] <= tolerance_ms:
            ep["end_ms"] = int(ts)
            ep["detections"] += 1
            ep["max_gap_pips"] = max(ep["max_gap_pips"], float(r.get("gap_pips") or 0.0))
            continue
        pip = pip_size(pair)
        mid = (buy + sell) / 2.0
        full_pips = round((sell - buy) / pip, 4)
        gap = float(r.get("gap_pips") or 0.0)
        upq = usd_per_quote(pair, mid)
        ep = {
            "id": r.get("id"), "pair": pair, "start_ms": int(ts), "end_ms": int(ts), "detections": 1,
            "buy_venue": r.get("buy_venue"), "sell_venue": r.get("sell_venue"),
            "buy_price": buy, "sell_price": sell,
            "full_diff_pips": full_pips, "usual_gap_pips": round(full_pips - gap, 4), "gap_pips": gap,
            "max_gap_pips": gap,
            "gross_usd_per_unit": (sell - buy) * upq,                 # at the exact quoted prices
            "unusual_usd_per_unit": gap * pip * upq,                  # the detected gap only
            "notional_usd_per_unit": notional_usd_per_unit(pair, mid),
            "confidence": _f(r.get("confidence")), "risk_penalty": _f(r.get("risk_penalty")) or 0.0,
            "risk_ratio": _f(r.get("risk_ratio")), "release": r.get("release_proximity") is not None,
            "release_window": r.get("release_proximity") if isinstance(r.get("release_proximity"), dict) else None,
            "lag": None,
        }
        open_by_key[key] = ep
        out.append(ep)
    return out


# A gap that looks like one venue LAGGING the other, not a price anyone could trade (owner's choice, 4 Dec
# 2026: money view only; detection and confidence are unchanged). On 4 Dec at 19:00:02, the US jobs report,
# Kraken still showed its pre-release price for a few seconds: a 21.95-pip GBP/USD "gap" worth $2,182 and an
# 18.15-pip USD/CHF one worth $2,118, out of $12,599 for the whole release window. The rules were fixed that
# night, after looking at that night's data; they are labelled rules, not validated research.
LAG_LOOKBACK_MS = 3_000          # one venue moved at least LAG_MIN_MOVE_PIPS in these 3 s ...
LAG_MIN_MOVE_PIPS = 3.0
LAG_MAX_SHARE = 0.2              # ... while the other moved at most a fifth of that
LAG_RELEASE_MINUTES = 1.0        # within a minute of a high-impact release
LAG_OVERSIZE_FACTOR = 10.0       # at least 10x the typical gap of the set ...
LAG_OVERSIZE_MIN_PIPS = 2.5      # ... and at least 2.5 pips

MidAt = Callable[[str, str, int], Optional[float]]     # (symbol "EURUSD", venue, ms) -> mid in force, or None


def _venue_name(v: Optional[str]) -> str:
    return "TrueFX" if v == "truefx" else str(v or "?").capitalize()


def flag_lags(episodes: List[Dict[str, Any]], mid_at: Optional[MidAt] = None,
              typical_gap: Optional[float] = None) -> List[Dict[str, Any]]:
    """Set `lag` on each episode: why it looks like a lagging venue (reasons joined by "; "), or None.

    * one-sided jump (needs `mid_at`): one venue's price moved >= 3 pips in the 3 s before the gap while
      the other's moved at most a fifth of that, so the slower venue was still showing an old price;
    * release minute: the gap was found within a minute of a high-impact release (the row's release window);
    * oversized: the gap is >= 10x the typical gap of these episodes and >= 2.5 pips.
    Display only: the money view leaves these gaps out unless asked to count them. `typical_gap` (pips)
    replaces the median of `episodes` when they are too few to have one (a single gap on a card)."""
    gaps = sorted(float(e.get("gap_pips") or 0.0) for e in episodes)
    typical = typical_gap if typical_gap is not None else (gaps[len(gaps) // 2] if gaps else 0.0)
    oversize = max(LAG_OVERSIZE_MIN_PIPS, LAG_OVERSIZE_FACTOR * typical)
    for e in episodes:
        reasons: List[str] = []
        pair, t0 = str(e.get("pair") or ""), int(e.get("start_ms") or 0)
        if mid_at is not None and "/" in pair:
            sym, pip = pair.replace("/", ""), pip_size(pair)
            moves: Dict[str, float] = {}
            for v in (e.get("buy_venue"), e.get("sell_venue")):
                a, b = mid_at(sym, str(v), t0 - LAG_LOOKBACK_MS), mid_at(sym, str(v), t0)
                if a is not None and b is not None:
                    moves[str(v)] = abs(b - a) / pip
            if len(moves) == 2:
                fast = max(moves, key=lambda v: moves[v])
                slow = min(moves, key=lambda v: moves[v])
                if moves[fast] >= LAG_MIN_MOVE_PIPS and moves[slow] <= moves[fast] * LAG_MAX_SHARE:
                    reasons.append(f"{_venue_name(fast)} moved {moves[fast]:.1f} pips in 3 s while {_venue_name(slow)} "
                                   f"moved {moves[slow]:.1f}: {_venue_name(slow)} was lagging")
        w = e.get("release_window")
        if isinstance(w, dict) and w.get("minutes") is not None and float(w["minutes"]) <= LAG_RELEASE_MINUTES:
            what = " ".join(str(x) for x in (w.get("currency"), w.get("event")) if x)
            reasons.append(f"found within a minute of a big release{f' ({what})' if what else ''}")
        if float(e.get("gap_pips") or 0.0) >= oversize:
            reasons.append(f"{float(e['gap_pips']):.1f} pips, over {oversize:.1f} (10x the typical gap)")
        e["lag"] = "; ".join(reasons) or None
    return episodes


def leg_fee(venue: Optional[str], kraken_fee: float, other_fee: float) -> float:
    return kraken_fee if str(venue or "").lower() == "kraken" else other_fee


def trade_value(ep: Mapping[str, Any], *, notional: float, kraken_fee: float = KRAKEN_TAKER_FEE,
                other_fee: float = DEFAULT_OTHER_FEE, basis: str = "quoted") -> Dict[str, float]:
    """Gross, costs and net in USD for one episode (the browser's `ledger.ts` does the same)."""
    per_unit = ep["gross_usd_per_unit"] if basis == "quoted" else ep["unusual_usd_per_unit"]
    gross = per_unit * notional
    leg_usd = ep["notional_usd_per_unit"] * notional
    costs = leg_usd * (leg_fee(ep.get("buy_venue"), kraken_fee, other_fee)
                       + leg_fee(ep.get("sell_venue"), kraken_fee, other_fee))
    return {"gross": gross, "costs": costs, "net": gross - costs}


def summarise(episodes: Iterable[Mapping[str, Any]], *, take_only_profitable: bool = True, include_lagged: bool = False,
              **kwargs: Any) -> Dict[str, Any]:
    """Totals over the gaps taken. By default a gap is taken only if it is worth more than its fees (decided at
    detection: its first-detection size and the fee are both known then); smaller gaps are counted as skipped.
    Gaps flagged as a lagging venue (`flag_lags`) are left out and counted separately unless `include_lagged`."""
    totals = {"trades": 0, "skipped": 0, "lagged": 0, "lagged_net": 0.0, "gross": 0.0, "costs": 0.0, "net": 0.0, "profitable": 0}
    for ep in episodes:
        v = trade_value(ep, **kwargs)
        if ep.get("lag") and not include_lagged:
            totals["lagged"] += 1
            totals["lagged_net"] += max(0.0, v["net"])
            continue
        if take_only_profitable and v["net"] <= 0:
            totals["skipped"] += 1
            continue
        totals["trades"] += 1
        for k in ("gross", "costs", "net"):
            totals[k] += v[k]
        totals["profitable"] += 1 if v["net"] > 0 else 0
    return totals
