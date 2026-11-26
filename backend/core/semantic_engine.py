import asyncio
import logging
import os
import time
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Protocol

from backend.core.redis_client import redis_client
from backend.core.sentiment_bridge import (
    ACTIVITY_SATURATION_COUNT,
    MARKET_DIRECTION_THRESHOLD,
    SentimentBridge,
    normalize_pair,
)
from backend.core.arbitrage.arbitrage_engine import ArbitrageOpportunity, ArbitrageType
from backend.core.currency_bias_channels import (
    MIN_DIRECTION_CONFIDENCE,
    CurrencyBiasClient,
    currency_bias_enabled,
    direction_channel,
    residual_exposure,
    risk_channel,
)
from backend.core.semantic_apply import currency_index_direction, direction_source
from backend.core.arbitrage.opportunity_ranker import OpportunityRanker
from backend.core.arbitrage.opportunity_tracker import OpportunityTracker, TrackerConfig
from backend.core.execution.execution_filter import SimulatedExecutionFilter

logger = logging.getLogger(__name__)

# Direction thresholds are scale-specific. FinBERT sentiment is a saturating
# classifier score that routinely reaches +/-0.9. A normalized reaction-model score
# is a rescaled return that tops out near +/-0.18 for USD/INR, so it needs its own,
# much tighter band or it would read as permanently neutral.
SENTIMENT_DIRECTION_THRESHOLD = 0.12
# The artifact's own direction_neutral_threshold (0.0005) x MARKET_SCORE_NORMALIZER:
# the reaction model itself calls anything above this directional rather than flat.
# Aliased to the bridge's constant so the REST payload, this engine and the
# dashboard cannot drift to different notions of "directional".
REACTION_DIRECTION_THRESHOLD = MARKET_DIRECTION_THRESHOLD
HIGH_CONVICTION_MULTIPLE = 3.0


class NewsBiasProvider(Protocol):
    async def get_bias(self, symbol: str) -> "NewsBias":
        """Return the current windowed news bias for a symbol."""


Publisher = Callable[[str, Dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class NewsBias:
    pair: str
    status: str
    window_minutes: int
    overall_sentiment: float
    semantic_score: float
    confidence: float
    confidence_adjustment: float
    direction: str
    regime: str
    item_count: int
    bullish_count: int
    bearish_count: int
    neutral_count: int
    freshness_seconds: float
    service_updated_at: str | None = None
    top_drivers: list[dict[str, str]] = field(default_factory=list)
    reason: str = ""
    # Set only under SEMANTIC_DIRECTION_SOURCE=currency_index (Phase 2), so the recorded
    # window snapshot keeps its exact keys while the switch is off.
    direction_detail: Dict[str, Any] | None = None

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "pair": self.pair,
            "status": self.status,
            "window_minutes": self.window_minutes,
            "overall_sentiment": round(self.overall_sentiment, 4),
            "semantic_score": round(self.semantic_score, 4),
            "confidence": round(self.confidence, 4),
            "confidence_adjustment": round(self.confidence_adjustment, 4),
            "direction": self.direction,
            "regime": self.regime,
            "item_count": self.item_count,
            "bullish_count": self.bullish_count,
            "bearish_count": self.bearish_count,
            "neutral_count": self.neutral_count,
            "freshness_seconds": round(self.freshness_seconds, 1),
            "service_updated_at": self.service_updated_at,
            "top_drivers": self.top_drivers,
            "reason": self.reason,
        }
        if self.direction_detail is not None:
            out["direction_detail"] = self.direction_detail
        return out

    @classmethod
    def neutral(
        cls,
        pair: str,
        *,
        window_minutes: int,
        status: str,
        reason: str,
        freshness_seconds: float = 0.0,
    ) -> "NewsBias":
        return cls(
            pair=pair,
            status=status,
            window_minutes=window_minutes,
            overall_sentiment=0.0,
            semantic_score=0.0,
            confidence=0.0,
            confidence_adjustment=0.0,
            direction="neutral",
            regime="neutral",
            item_count=0,
            bullish_count=0,
            bearish_count=0,
            neutral_count=0,
            freshness_seconds=freshness_seconds,
            service_updated_at=None,
            top_drivers=[],
            reason=reason,
        )


@dataclass
class _BiasCacheEntry:
    bias: NewsBias
    fetched_at: float


class LiveNewsBiasClient:
    """Decoupled HTTP client for the news_stream rolling sentiment window."""

    def __init__(
        self,
        *,
        bridge: "SentimentBridge | None" = None,
        enabled: bool | None = None,
        window_minutes: int | None = None,
        cache_ttl_seconds: int | None = None,
        clock: Callable[[], float] | None = None,
        direction_lookup: Callable[[str], Dict[str, Any] | None] | None = None,
    ) -> None:
        # Per-pair currency-index payload (CurrencyBiasClient.cached); read only under
        # SEMANTIC_DIRECTION_SOURCE=currency_index.
        self._direction_lookup = direction_lookup
        # Share the SentimentBridge transport so base URL, timeout, status
        # tracking and pair normalization live in one place instead of drifting.
        self._bridge = bridge or SentimentBridge()
        self._enabled = enabled if enabled is not None else _env_flag("NEWS_STREAM_ENABLE", True)
        self._window_minutes = window_minutes or int(os.environ.get("NEWS_STREAM_WINDOW_MINUTES", "30"))
        self._cache_ttl_seconds = cache_ttl_seconds or int(os.environ.get("NEWS_STREAM_CACHE_TTL_SECONDS", "30"))
        self._clock = clock or time.time
        self._cache: Dict[str, _BiasCacheEntry] = {}

    async def get_bias(self, symbol: str) -> NewsBias:
        pair = _normalize_pair(symbol)
        now = self._clock()
        cache_entry = self._cache.get(pair)
        if cache_entry is not None:
            age = max(0.0, now - cache_entry.fetched_at)
            if age <= self._cache_ttl_seconds:
                return replace(cache_entry.bias, freshness_seconds=age)

        if not self._enabled:
            return NewsBias.neutral(
                pair,
                window_minutes=self._window_minutes,
                status="disabled",
                reason=f"NEWS RISK: neutral fallback, news service disabled for {pair}.",
            )

        try:
            # Prefer the locally mirrored analyses: they carry the reaction model's
            # market_score, which is directionally correct for the quote convention.
            # /sentiment/live is FinBERT-only and gets USD/INR backwards, so it is
            # the fallback for when no analysis has landed in the window yet.
            payload = await asyncio.to_thread(
                self._bridge.get_window_bias, pair, self._window_minutes
            )
            if _safe_int(payload.get("item_count")) <= 0:
                payload = await asyncio.to_thread(
                    self._bridge.fetch_live_window, pair, self._window_minutes
                )
            bias = self._to_bias(pair=pair, payload=payload, freshness_seconds=0.0)
            self._cache[pair] = _BiasCacheEntry(bias=bias, fetched_at=now)
            return bias
        except Exception as exc:
            logger.warning("SemanticEngine news bias lookup failed for %s: %s", pair, exc)
            if cache_entry is not None:
                age = max(0.0, now - cache_entry.fetched_at)
                cached_bias = replace(
                    cache_entry.bias,
                    status="stale_cache",
                    freshness_seconds=age,
                    reason=(
                        f"NEWS RISK: using stale cached bias for {pair} over {cache_entry.bias.window_minutes}m "
                        f"window; service unavailable, confidence {cache_entry.bias.confidence_adjustment:+.2f}."
                    ),
                )
                return cached_bias
            return NewsBias.neutral(
                pair,
                window_minutes=self._window_minutes,
                status="neutral_fallback",
                reason=(
                    f"NEWS RISK: neutral fallback for {pair}; news service unavailable, arbitrage scoring continues."
                ),
            )

    def _to_bias(self, *, pair: str, payload: Dict[str, Any], freshness_seconds: float) -> NewsBias:
        overall_sentiment = _safe_float(payload.get("overall_sentiment"))
        confidence = _clamp(_safe_float(payload.get("confidence")), 0.0, 1.0)
        bullish_count = _safe_int(payload.get("bullish_count"))
        bearish_count = _safe_int(payload.get("bearish_count"))
        neutral_count = _safe_int(payload.get("neutral_count"))
        item_count = _safe_int(payload.get("item_count"))
        top_drivers = _top_drivers(payload.get("top_drivers"))
        updated_at = payload.get("updated_at") if isinstance(payload.get("updated_at"), str) else None

        if item_count <= 0:
            return NewsBias.neutral(
                pair,
                window_minutes=self._window_minutes,
                status="neutral",
                reason=f"NEWS RISK: neutral for {pair}; no recent articles in the {self._window_minutes}m window.",
                freshness_seconds=freshness_seconds,
            )

        # market_bias is the reaction model's directional term, already normalized to
        # +/-1 by the bridge. Fall back to raw sentiment only when the payload came
        # from /sentiment/live, which has no market term at all.
        has_market_bias = "market_bias" in payload
        directional_score = (
            _safe_float(payload.get("market_bias")) if has_market_bias else overall_sentiment
        )
        bias_source = "reaction_model" if has_market_bias else "headline_sentiment"

        # Both sources return a *confidence-weighted mean* (weight = recency x
        # confidence, then divided by total weight), so multiplying by confidence
        # again here would double-count it. Only activity_factor is applied, which
        # damps thin windows rather than low-conviction ones.
        #
        # Prefer the bridge's precomputed semantic_score when present: the dashboard
        # renders that same field, and recomputing it here is how the panel and the
        # engine previously disagreed about the direction.
        if "semantic_score" in payload:
            semantic_score = _clamp(_safe_float(payload.get("semantic_score")), -1.0, 1.0)
            activity_factor = _safe_float(payload.get("activity_factor")) or 1.0
        else:
            activity_factor = min(1.0, item_count / ACTIVITY_SATURATION_COUNT)
            semantic_score = _clamp(directional_score * activity_factor, -1.0, 1.0)
        conflict_ratio = min(bullish_count, bearish_count) / item_count if item_count else 0.0
        freshness_penalty = 0.0
        if updated_at is not None:
            freshness_penalty = _freshness_penalty(updated_at, self._clock())
        risk_penalty = min(0.08, abs(semantic_score) * 0.08 + conflict_ratio * 0.04 + freshness_penalty)
        confidence_adjustment = -risk_penalty
        # The two sources live on different scales: FinBERT sentiment routinely
        # reaches +/-0.9, while a normalized market score tops out near +/-0.18 for
        # this pair. Reusing one threshold across both would make the reaction model
        # look permanently neutral, so each gets the threshold native to its scale.
        direction_threshold = (
            REACTION_DIRECTION_THRESHOLD if has_market_bias else SENTIMENT_DIRECTION_THRESHOLD
        )
        direction = _score_direction(semantic_score, direction_threshold)
        regime = _bias_regime(semantic_score, conflict_ratio, item_count, direction_threshold)
        status = "live"
        reason = (
            f"NEWS RISK: {pair} {bias_source} bias {directional_score:+.2f}, "
            f"semantic score {semantic_score:+.2f}, {item_count} articles over "
            f"{self._window_minutes}m, confidence {confidence_adjustment:+.2f}."
        )
        direction_detail = None
        if direction_source() == "currency_index":
            # Phase 2: the label follows the per-pair currency index; V1's call is kept for the
            # record. The score and the confidence adjustment (magnitude only) are unchanged.
            lookup = self._direction_lookup(pair) if self._direction_lookup is not None else None
            direction_detail = {**currency_index_direction(lookup, min_confidence=MIN_DIRECTION_CONFIDENCE),
                                "source": "currency_index", "v1_direction": direction}
            direction = direction_detail["direction"]
            reason = f"{reason} Direction: {direction_detail['reason']} (V1: {direction_detail['v1_direction']})."

        return NewsBias(
            pair=pair,
            status=status,
            window_minutes=self._window_minutes,
            overall_sentiment=overall_sentiment,
            semantic_score=semantic_score,
            confidence=confidence,
            confidence_adjustment=confidence_adjustment,
            direction=direction,
            regime=regime,
            item_count=item_count,
            bullish_count=bullish_count,
            bearish_count=bearish_count,
            neutral_count=neutral_count,
            freshness_seconds=freshness_seconds,
            service_updated_at=updated_at,
            top_drivers=top_drivers,
            reason=reason,
            direction_detail=direction_detail,
        )

class SemanticEngine:
    """
    Standalone microservice that listens for raw arbitrage opportunities,
    tracks their persistence, evaluates execution feasibility, and
    broadcasts scored opportunities.
    """
    def __init__(
        self,
        *,
        news_bias_provider: NewsBiasProvider | None = None,
        publisher: Publisher | None = None,
        currency_bias_client: CurrencyBiasClient | None = None,
        currency_bias: bool | None = None,
        apply_direction: bool = True,
        tracker_config: TrackerConfig | None = None,
    ):
        self._tracker = OpportunityTracker(config=tracker_config)
        # False: the direction channel is reported but not subtracted (C43 dashboard, Phase 2).
        self._apply_direction = apply_direction
        self._filter = SimulatedExecutionFilter()
        self._ranker = OpportunityRanker()
        self._is_running = False
        self._news_bias_provider = news_bias_provider or LiveNewsBiasClient()
        self._publisher = publisher or redis_client.publish
        # ARBEX_CURRENCY_BIAS (default off): add the separate risk and direction channels.
        self._currency_bias = currency_bias_enabled() if currency_bias is None else currency_bias
        self._currency_bias_client = currency_bias_client
        if self._currency_bias and self._currency_bias_client is None:
            self._currency_bias_client = CurrencyBiasClient(
                getattr(self._news_bias_provider, "_bridge", None) or SentimentBridge())

    async def start(self):
        self._is_running = True
        logger.info("Starting SemanticEngine microservice...")
        
        # Subscribe to raw opportunities from Redis
        await redis_client.subscribe("arbex.raw_opps", self.process_raw_opp)
        
        # Keep alive loop
        while self._is_running:
            await asyncio.sleep(1)
            
    async def stop(self):
        self._is_running = False
        logger.info("Stopping SemanticEngine...")

    async def process_raw_opp(self, raw_msg: Dict[str, Any]):
        """
        Process a raw opportunity payload from Redis.
        """
        try:
            logger.info(f"SemanticEngine received raw opportunity: {raw_msg.get('event_id')}")
            opp_dict = raw_msg.get("opportunity")
            if not opp_dict:
                return
                
            # Reconstruct ArbitrageOpportunity
            # Ensure type is converted back to enum
            opp_dict_copy = opp_dict.copy()
            opp_dict_copy.pop("id", None) # Remove properties from dict
            if "type" in opp_dict_copy:
                try:
                    opp_dict_copy["type"] = ArbitrageType(opp_dict_copy["type"])
                except ValueError:
                    pass
                    
            opp = ArbitrageOpportunity(**opp_dict_copy)
            news_bias = await self._resolve_news_bias(opp.symbols[0])
            channels = await self._resolve_channels(opp) if self._currency_bias else None
            if channels is None:
                biased_opp = replace(
                    opp,
                    confidence_score=_clamp(opp.confidence_score + news_bias.confidence_adjustment, 0.0, 1.0),
                )
                feasibility_adjustment = news_bias.confidence_adjustment
            else:
                channel_penalty = channels["risk"].penalty + (
                    channels["direction"].penalty if self._apply_direction else 0.0)
                biased_opp = replace(
                    opp,
                    confidence_score=_clamp(
                        opp.confidence_score + news_bias.confidence_adjustment - channel_penalty, 0.0, 1.0),
                )
                feasibility_adjustment = news_bias.confidence_adjustment - channel_penalty
            
            # Step 1: Track persistence
            tracked = self._tracker.update(opp)
            
            # Step 2: Assess execution
            assessment = self._filter.assess(tracked)
            
            # Step 3: Rank
            persistence_data = {
                tracked.key: {
                    "class": tracked.persistence_class.value,
                    "stability_score": tracked.stability_score,
                    "detection_count": tracked.detection_count,
                    "first_seen_ts": tracked.first_seen_ts,
                    "duration_ms": tracked.cumulative_duration_ms,
                    "persistence_class": tracked.persistence_class.value, # for ranker compatibility
                }
            }
            
            execution_data = {
                tracked.key: {
                    "verdict": assessment.execution_verdict.value,
                    "feasibility_score": _clamp(
                        assessment.execution_feasibility_score + (feasibility_adjustment * 100.0),
                        0.0,
                        100.0,
                    ),
                    "expected_slippage_pips": assessment.expected_slippage_pips,
                    "verdict_reasons": [*assessment.verdict_reasons, news_bias.reason],
                }
            }
            
            ranked = self._ranker.rank_with_context(
                opportunities=[biased_opp],
                persistence_data=persistence_data,
                execution_assessments=execution_data
            )
            
            if ranked:
                best = ranked[0]
                ranking_reason = _append_ranking_reason(best.ranking_reason, news_bias)
                if channels is not None:
                    ranking_reason = (
                        f"{ranking_reason} | Risk channel -{channels['risk'].penalty:.3f} ({channels['risk'].reason})"
                        f" | Direction channel -{channels['direction'].penalty:.3f} ({channels['direction'].reason})"
                    )
                    if not self._apply_direction:
                        ranking_reason += " (direction not applied)"
                
                # Publish scored opportunity to Redis
                scored_msg = {
                    "event_id": raw_msg.get("event_id"),
                    "timestamp": time.time(),
                    "opportunity": best.opportunity.to_dict(),
                    "composite_score": best.composite_score,
                    "dimension_scores": best.dimension_scores,
                    "ranking_reason": ranking_reason,
                    "rank": best.rank,
                    "persistence": persistence_data[tracked.key],
                    "execution": execution_data[tracked.key],
                    "news_bias": news_bias.to_dict(),
                }
                if channels is not None:
                    scored_msg["semantic_channels"] = {name: result.to_dict() for name, result in channels.items()}

                await self._publisher("arbex.scored_opps", scored_msg)
                
        except Exception as e:
            logger.error(f"SemanticEngine Error processing raw opportunity: {e}")

    async def _resolve_channels(self, opp: ArbitrageOpportunity) -> Dict[str, Any]:
        """Risk and direction channels; a failed lookup yields zero penalties, never an error."""
        pair = _normalize_pair(opp.symbols[0])
        try:
            payload = await self._currency_bias_client.pair(pair)
        except Exception as exc:
            logger.warning("SemanticEngine currency bias lookup failed for %s: %s", pair, exc)
            payload = None
        opp_type = opp.type.value if isinstance(opp.type, ArbitrageType) else str(opp.type)
        return {"risk": risk_channel(payload), "direction": direction_channel(payload, residual_exposure(opp_type))}

    async def _resolve_news_bias(self, symbol: str) -> NewsBias:
        pair = _normalize_pair(symbol)
        try:
            return await self._news_bias_provider.get_bias(symbol)
        except Exception as exc:
            logger.warning("SemanticEngine news bias provider failed for %s: %s", pair, exc)
            return NewsBias.neutral(
                pair,
                window_minutes=_provider_window_minutes(self._news_bias_provider),
                status="neutral_fallback",
                reason=(
                    f"NEWS RISK: neutral fallback for {pair}; news provider failed, arbitrage scoring continues."
                ),
            )


def _normalize_pair(symbol: str) -> str:
    # Delegate to the shared bridge implementation so pair handling can't drift.
    return normalize_pair(symbol)


def _safe_float(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _safe_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _top_drivers(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    drivers: list[dict[str, str]] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        drivers.append({str(key): str(val) for key, val in item.items()})
    return drivers


def _append_ranking_reason(ranking_reason: str, news_bias: NewsBias) -> str:
    if news_bias.status in {"neutral", "disabled"}:
        return ranking_reason
    return f"{ranking_reason} | News risk {news_bias.confidence_adjustment:+.2f} ({news_bias.status})"


def _provider_window_minutes(provider: NewsBiasProvider) -> int:
    return int(getattr(provider, "_window_minutes", 30))


def _score_direction(semantic_score: float, threshold: float = SENTIMENT_DIRECTION_THRESHOLD) -> str:
    if semantic_score > threshold:
        return "risk_on"
    if semantic_score < -threshold:
        return "risk_off"
    return "neutral"


def _bias_regime(
    semantic_score: float,
    conflict_ratio: float,
    item_count: int,
    threshold: float = SENTIMENT_DIRECTION_THRESHOLD,
) -> str:
    if item_count <= 0:
        return "neutral"
    if conflict_ratio >= 0.3:
        return "conflicted"
    # "High conviction" sits at ~3x the directional threshold on either scale.
    if abs(semantic_score) >= threshold * HIGH_CONVICTION_MULTIPLE:
        return "high_conviction"
    if abs(semantic_score) >= threshold:
        return "directional"
    return "neutral"


def _freshness_penalty(updated_at: str, now_ts: float) -> float:
    try:
        updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if updated.tzinfo is None or updated.utcoffset() is None:
        updated = updated.replace(tzinfo=UTC)
    age_seconds = max(0.0, now_ts - updated.timestamp())
    if age_seconds <= 300:
        return 0.0
    if age_seconds <= 900:
        return 0.01
    if age_seconds <= 1800:
        return 0.02
    return 0.03

async def main():
    logging.basicConfig(level=logging.INFO)
    engine = SemanticEngine()
    try:
        await engine.start()
    except KeyboardInterrupt:
        await engine.stop()

if __name__ == "__main__":
    asyncio.run(main())
