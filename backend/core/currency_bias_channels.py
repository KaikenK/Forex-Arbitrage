"""Two separate semantic channels for the opportunity ranker, behind ARBEX_CURRENCY_BIAS.

The per-currency market bias (semantic service /v1/currency-index, the H6 formula) is an
ADDITIONAL weighting factor for detected opportunities. It never creates, removes or
reverses an opportunity, and never acts as a trading signal on its own. Event risk is kept
apart from direction, because a currency can carry a strong directional bias while the
market is too jumpy to execute in:

  risk channel       expected volatility around news for the pair, RELATIVE to that pair's
                     normal level: risk_ratio = mean expected move per relevant, fresh
                     headline in the last 60 min / the same mean over the last 7 days (the
                     service computes both; before 2026-11-27 it was the hour's largest move
                     over the 24 h median, which sat above 1 on ordinary news). An absolute
                     threshold saturated on ordinary news (2026-10-25
                     end-to-end test: 47 bps against a 17 bps cap point), so it ranked nothing.
                     Plus a high-impact release scheduled within minutes or just out (the
                     service's live calendar sets release_proximity only inside its window:
                     15 min before, 10 min after). Penalty in confidence units:
                       RISK_CAP x clip((risk_ratio - RISK_RATIO_START) / RISK_RATIO_SPAN, 0, 1)
                     It starts where the screens start calling news "busy" (1.5x normal) and is full at 3x
                     ("very busy"). Until 2026-12-03 it started at 1x, so on calm days (ratios 1.1-1.4x) almost
                     every gap lost a point while the same screen said "Calm".
                       + RELEASE_PENALTY when release_proximity is known (capped as a whole).
                     No magnitude penalty while the baseline is warming up (unknown risk is
                     not treated as high risk).
  direction channel  the detector finds cross-venue crossed books, which are market-neutral
                     once both legs fill. The only directional exposure is legging: the
                     execution engine submits the BUY leg first, so if the second leg fails
                     the book is left long the pair. The penalty applies only when the pair
                     bias OPPOSES that residual exposure:
                       min(DIRECTION_CAP, DIRECTION_SLOPE x |relative bias| x confidence)
                     and is 0 when the bias is neutral, aligned, missing or its confidence
                     is below MIN_DIRECTION_CONFIDENCE. Opportunity types without a defined
                     legging exposure get 0.

Both channels only ever LOWER confidence, like the existing window-bias penalty (cap 0.08),
which stays in place unchanged. The constants are live-ranking engineering defaults, not
research results; H6b evaluates them prospectively on the recorder data.

With ARBEX_CURRENCY_BIAS off (default) nothing here is applied to scores; the channels are
still computed in shadow from cached values for the opportunity log, so H6b can compare
rankings with and without them.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

RISK_CAP = 0.06
RISK_RATIO_START = 1.5                # no magnitude penalty below 1.5x normal (calm news)
RISK_RATIO_SPAN = 1.5                 # full magnitude penalty at 3x the pair's normal expected move
RELEASE_PENALTY = 0.03
DIRECTION_CAP = 0.03
DIRECTION_SLOPE = 0.01
MIN_DIRECTION_CONFIDENCE = 0.3
CROSSED_BOOK_RESIDUAL = +1            # buy leg first (ExecutionEngine) -> residual long the pair
DEFAULT_CACHE_TTL_SECONDS = 30.0


def currency_bias_enabled() -> bool:
    raw = os.environ.get("ARBEX_CURRENCY_BIAS")
    return raw is not None and raw.strip().lower() not in {"", "0", "false", "no", "off"}


@dataclass(frozen=True)
class ChannelResult:
    name: str
    penalty: float                    # >= 0, subtracted from confidence
    reason: str
    inputs: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "penalty": round(self.penalty, 6), "reason": self.reason, "inputs": self.inputs}


def residual_exposure(opportunity_type: str) -> int:
    """+1 (long the pair) for a crossed book; 0 where no legging exposure is defined."""
    return CROSSED_BOOK_RESIDUAL if str(opportunity_type) == "cross_source" else 0


def risk_channel(pair_payload: Optional[Dict[str, Any]]) -> ChannelResult:
    if not pair_payload:
        return ChannelResult("risk", 0.0, "no currency-bias data", {})
    risk = pair_payload.get("event_risk") or {}
    expected = float(risk.get("expected_move_bps") or 0.0)
    ratio = risk.get("risk_ratio")
    if ratio is None:
        penalty = 0.0
        reason = f"expected move {expected:.1f} bps (baseline warming up)"
    else:
        ratio = float(ratio)
        penalty = RISK_CAP * min(1.0, max(0.0, (ratio - RISK_RATIO_START) / RISK_RATIO_SPAN))
        reason = f"expected move {expected:.1f} bps, {ratio:.1f}x normal"
    proximity = risk.get("release_proximity")
    if proximity is not None:
        penalty += RELEASE_PENALTY
        reason += f", release {_describe(proximity)}"
    penalty = min(RISK_CAP, penalty)
    return ChannelResult("risk", penalty, reason, {"expected_move_bps": expected, "risk_ratio": ratio,
                                                   "release_proximity": proximity})


def _describe(proximity: Any) -> str:
    """'in 4.0 min: USD Advance GDP q/q' / '2.0 min ago: ...'; other values as-is."""
    if not isinstance(proximity, dict):
        return str(proximity)
    minutes, event = proximity.get("minutes"), f"{proximity.get('currency', '')} {proximity.get('event', '')}".strip()
    if proximity.get("phase") == "pre_release":
        return f"in {minutes} min: {event}"
    if proximity.get("phase") == "post_release":
        return f"{minutes} min ago: {event}"
    return str(proximity)


def direction_channel(pair_payload: Optional[Dict[str, Any]], residual: int) -> ChannelResult:
    if not pair_payload or residual == 0:
        return ChannelResult("direction", 0.0, "no legging exposure" if residual == 0 else "no currency-bias data", {})
    bias = pair_payload.get("relative_bias")
    confidence = float(pair_payload.get("confidence") or 0.0)
    label = str(pair_payload.get("label") or "neutral")
    inputs = {"relative_bias": bias, "label": label, "confidence": confidence, "residual_exposure": residual}
    if bias is None or label == "neutral" or confidence < MIN_DIRECTION_CONFIDENCE:
        return ChannelResult("direction", 0.0, "bias neutral or low confidence", inputs)
    if (bias > 0) == (residual > 0):
        return ChannelResult("direction", 0.0, "bias aligned with residual exposure", inputs)
    penalty = min(DIRECTION_CAP, DIRECTION_SLOPE * abs(float(bias)) * confidence)
    return ChannelResult("direction", penalty, f"{label} bias opposes a {'long' if residual > 0 else 'short'} residual", inputs)


def release_channel(release: Optional[Dict[str, Any]], residual: int) -> ChannelResult:
    """Matched economic release for the pair (semantic service SEMANTIC_REACTION_V2). SHADOW ONLY.

    The research walk-forward (RESEARCH_TRACKER section 6, RQ results 2026-11-02) found the
    release's direction is right 68% of the time over the 15 min after the release but carries
    no signal from 15 min on (49%), and post-arrival volatility is predicted no better than by
    the pair's same-clock baseline. An article reports the release after the move, so neither
    its direction nor its surprise size is used to penalise; the release window itself is
    already priced by the risk channel's release_proximity. Recorded so RQ5 can test it.
    """
    if not release:
        return ChannelResult("release", 0.0, "no matched release", {})
    direction = int(release.get("direction") or 0)
    inputs = {k: release.get(k) for k in ("event", "currency", "minutes_since_release", "standardized_surprise",
                                          "direction", "p_direction", "expected_move_bps", "priced_in")}
    inputs["residual_exposure"] = residual
    inputs["exposure_with_release_move"] = (None if residual == 0 or direction == 0
                                            else (direction > 0) == (residual > 0))
    reason = f"{release.get('currency')} {release.get('event')} {release.get('minutes_since_release')} min ago (shadow)"
    return ChannelResult("release", 0.0, reason, inputs)


class CurrencyBiasClient:
    """Cached /currency-index lookups. `cached()` never touches the network."""

    def __init__(self, bridge, *, ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
                 clock: Callable[[], float] | None = None) -> None:
        self._bridge = bridge
        self._ttl = ttl_seconds
        self._clock = clock or time.time
        self._payload: Optional[Dict[str, Any]] = None
        self._fetched_at: Optional[float] = None
        self._failed_at: Optional[float] = None
        self.status = "never_fetched"

    def refresh(self) -> Optional[Dict[str, Any]]:
        try:
            payload = self._bridge.fetch_currency_index()
        except Exception as exc:                     # service down: keep the last value
            logger.warning("currency index fetch failed: %s", exc)
            self.status = "unavailable"
            self._failed_at = self._clock()
            return self._payload
        self._payload = payload
        self._fetched_at = self._clock()
        self._failed_at = None
        self.status = "live" if payload is not None else "disabled_on_service"
        return payload

    def due(self) -> bool:
        """A refresh is due once the TTL has passed, but not within a TTL of a failure: a failing
        service used to be retried (and waited on, up to the timeout) for every opportunity."""
        now = self._clock()
        if self._failed_at is not None and now - self._failed_at <= self._ttl:
            return False
        return self._fetched_at is None or now - self._fetched_at > self._ttl

    async def pair(self, pair: str) -> Optional[Dict[str, Any]]:
        if self.due():
            await asyncio.to_thread(self.refresh)
        return self.cached(pair)

    def latest(self) -> Optional[Dict[str, Any]]:
        return self._payload

    def cached(self, pair: str) -> Optional[Dict[str, Any]]:
        if not self._payload:
            return None
        return (self._payload.get("pairs") or {}).get(pair)

    def age_seconds(self) -> Optional[float]:
        return None if self._fetched_at is None else self._clock() - self._fetched_at


def channel_snapshot(pair: str, opportunity_type: str, *, window_bias: Optional[Dict[str, Any]],
                     client: Optional[CurrencyBiasClient], applied: bool,
                     release: Optional[Dict[str, Any]] = None,
                     window_bias_v2: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What the log records per opportunity: both channels + window bias, cached values only.
    `window_bias_v2` (C35) is shadow: recorded with the residual exposure RQ5 needs, never applied."""
    payload = client.cached(pair) if client is not None else None
    risk = risk_channel(payload)
    direction = direction_channel(payload, residual_exposure(opportunity_type))
    return {
        "window_bias_v2": (None if window_bias_v2 is None else
                           {**window_bias_v2, "residual_exposure": residual_exposure(opportunity_type)}),
        "snapshot_at": time.time(),
        "applied": applied,
        "currency_bias_status": client.status if client is not None else "no_client",
        "currency_bias_age_seconds": None if client is None else client.age_seconds(),
        "window_bias": window_bias,
        "currency_bias": None if payload is None else {
            k: payload.get(k) for k in ("relative_bias", "label", "confidence", "components")},
        "risk_channel": risk.to_dict() if payload is not None else None,
        "direction_channel": direction.to_dict() if payload is not None else None,
        "release_channel": (release_channel(release, residual_exposure(opportunity_type)).to_dict()
                            if release else None),
    }
