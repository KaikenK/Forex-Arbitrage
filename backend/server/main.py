"""
FastAPI Server - FX Arbitrage Detection Research Engine

Main server file with FastAPI app, WebSocket routes, and startup tasks.
Supports both live MT5 mode and synthetic USD/INR research mode.

Features:
- Multi-source tick streaming (MT5 + Synthetic feeds)
- Synthetic USD/INR session-aware data generation (research mode)
- Real-time arbitrage detection across sources
- Time-aligned tick windows for fair comparison
- Opportunity ranking and scoring
- Extended WebSocket API with arbitrage channels
- State machine-based arbitrage confirmation (v2.0)
- ExecutionEngine with paper trading
- SemanticContextEngine for risk assessment

Research Mode (DATA_MODE = SYNTHETIC_USDINR_ONLY):
- Six synthetic USD/INR feeds: Bloomberg/Reuters × Tokyo/London/New York
- Session-specific market microstructure modeling
- Provider-specific latency and noise characteristics
- Deterministic reproducible experiments
"""

import asyncio
import json
import logging
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from collections import deque
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from typing import Any, Dict, Optional, List

# Research configuration - check mode FIRST
from backend.config import (
    DATA_MODE,
    DataMode,
    is_synthetic_mode,
    is_live_exchange_mode,
    LIVE_EXCHANGE_CONFIG,
    get_active_symbol,
    RESEARCH_SYMBOL,
    configured_symbols,
    SYNTHETIC_SUPPORTED_SYMBOLS,
    LIVE_EXCHANGE_SUPPORTED_SYMBOLS,
    LEGACY_DEFAULT_SYMBOLS,
    SYNTHETIC_FEEDS,
    ARBITRAGE_RESEARCH_CONFIG,
    TradingSession,
    DataProvider,
)

# NEW: Data source plugin architecture
from backend.core.interfaces.data_source import DataSourceConfig
from backend.core.instruments import get_instrument, resolve_symbols, to_pips
from backend.core.data_sources.synthetic_data_source import SyntheticDataSource, SyntheticConfig

# NEW: Session-aware synthetic sources for research
from backend.core.data_sources.session_synthetic_source import (
    SessionAwareSyntheticSource,
    create_synthetic_sources,
    reset_synthetic_state,
)

# NEW: Arbitrage detection components
from backend.core.arbitrage.arbitrage_engine import ArbitrageConfig
from backend.core.arbitrage.opportunity_ranker import RankingConfig
from backend.core.multi_source_streamer import MultiSourceStreamer

# NEW v2.0: State management, execution, and semantic context
from backend.core.state import (
    StateStore,
    ArbitrageStateMachine,
    ArbitrageState,
    StateMachineConfig,
    TimeWeightedMetrics,
)
from backend.core.execution import (
    ExecutionEngine,
    ExecutionConfig,
    ExecutionState,
    ExecutionRequest,
    RiskLimits,
    PaperBroker,
)
from backend.core.semantic import (
    SemanticContextEngine,
    ContextConfig,
    ContextInput,
    SessionContext,
)

# NEW: Centralized control state management
from backend.core.state.control_state import (
    get_control_state_manager,
    get_control_state,
    ControlState,
    ControlStateManager,
)

# NEW: Orderbook Streaming Service
from backend.core.streaming.service import OrderbookService
from backend.core.streaming.adapters.synthetic import SyntheticStreamAdapter
from backend.core.streaming.adapters.tradingview import TradingViewStreamAdapter
from backend.core.streaming.adapters.mt5 import MT5StreamAdapter
from backend.core.redis_client import redis_client

# NEW: Experimental metrics collection for research output
from backend.core.analytics.metrics_collector import MetricsCollector
from backend.core.sentiment_bridge import SentimentBridge, normalize_pair, _resolve_pair_allowlist

# WebSocket routes (extended with arbitrage endpoints)
from backend.server.websocket_routes import (
    ws_manager, 
    websocket_tick_endpoint, 
    websocket_candle_endpoint,
    websocket_market_state_endpoint,
    websocket_arbitrage_endpoint,
    websocket_sources_endpoint,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ============================================================================
# CONFIGURATION
# ============================================================================

# Pairs: ARBEX_SYMBOLS, narrowed to what the running feed can produce. These
# lists are updated in place on every feed switch (live legs depend on what the
# exchanges list today), so other modules holding a reference stay current.
DEFAULT_SYMBOLS: List[str] = []
UNSUPPORTED_SYMBOLS: List[str] = []
REQUESTED_SYMBOLS: List[str] = []


def _set_symbols(mode: Optional[str] = None, live_setup=None) -> None:
    """Recompute the active pairs for `mode` ('synthetic' | 'live' | 'replay')."""
    requested = configured_symbols()
    if mode is None:
        mode = "synthetic" if is_synthetic_mode() else ("live" if is_live_exchange_mode() else "mt5")
    if mode == "synthetic":
        active, unsupported = resolve_symbols(requested, SYNTHETIC_SUPPORTED_SYMBOLS, [RESEARCH_SYMBOL])
    elif live_setup is not None:
        # live / replay: the pairs that actually got legs
        have = {s.symbol for s in live_setup.sources}
        active = [s for s in requested if s in have] or sorted(have)
        unsupported = [s for s in requested if s not in have]
    elif mode in ("live", "replay"):
        active, unsupported = resolve_symbols(requested, LIVE_EXCHANGE_SUPPORTED_SYMBOLS, [RESEARCH_SYMBOL])
    else:
        active = requested if os.environ.get("ARBEX_SYMBOLS", "").strip() else list(LEGACY_DEFAULT_SYMBOLS)
        unsupported = []
    REQUESTED_SYMBOLS[:] = requested
    DEFAULT_SYMBOLS[:] = active
    UNSUPPORTED_SYMBOLS[:] = unsupported
    if unsupported:
        logger.warning(f"ARBEX_SYMBOLS: {', '.join(unsupported)} not available from the {mode} feed; "
                       f"running {', '.join(active)}")
    logger.info(f"Active pairs ({mode}): {', '.join(active)}")


_set_symbols()
if is_synthetic_mode():
    logger.info("=" * 60)
    logger.info("RESEARCH MODE: SYNTHETIC (session x provider feeds per pair)")
    logger.info("MT5 and live data sources are DISABLED")
    logger.info("=" * 60)
elif is_live_exchange_mode():
    logger.info("=" * 60)
    logger.info("LIVE MODE: LIVE_USDINR_EXCHANGES (NSE/BSE currency futures)")
    logger.info("=" * 60)

# Default intervals for candles (including micro-candles)
DEFAULT_INTERVALS = ["100ms", "500ms", "1s", "5s", "15s", "1m"]

# ============================================================================
# MT5 CONFIGURATION (Only used in LIVE_MT5 mode)
# ============================================================================
# Default fallback credentials
MT5_LOGIN = 102447207
MT5_PASSWORD = "6q*aOaQj"
MT5_SERVER = "MetaQuotes-Demo"
MT5_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"

# Try to load securely from Supabase
SUPABASE_URL = os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
SUPABASE_KEY = os.environ.get("NEXT_PUBLIC_SUPABASE_ANON_KEY")
SUPABASE_USER_ID = os.environ.get("SUPABASE_USER_ID") # Set this when running locally

if SUPABASE_URL and SUPABASE_KEY and SUPABASE_USER_ID:
    from backend.core.supabase_client import supabase_db
    supabase_db.initialize(SUPABASE_URL, SUPABASE_KEY)
    creds = supabase_db.get_mt5_credentials(SUPABASE_USER_ID)
    if creds:
        MT5_LOGIN = int(creds.get("mt5_login", MT5_LOGIN))
        MT5_PASSWORD = creds.get("mt5_password", MT5_PASSWORD)
        MT5_SERVER = creds.get("mt5_server", MT5_SERVER)
        logger.info(f"Loaded secure MT5 credentials from Supabase for user {SUPABASE_USER_ID}")

# ============================================================================
# ARBITRAGE ENGINE CONFIGURATION
# ============================================================================

# Always enable arbitrage detection
ENABLE_ARBITRAGE_DETECTION = True

# Time alignment window size in milliseconds
ALIGNMENT_WINDOW_MS = ARBITRAGE_RESEARCH_CONFIG.alignment_window_ms if is_synthetic_mode() else 20

# Minimum profit in pips to report an opportunity
MIN_PROFIT_PIPS = ARBITRAGE_RESEARCH_CONFIG.min_profit_pips if is_synthetic_mode() else 0.1

# Minimum confidence score (0.0 to 1.0)
MIN_CONFIDENCE = ARBITRAGE_RESEARCH_CONFIG.min_confidence if is_synthetic_mode() else 0.5

if is_live_exchange_mode():
    ALIGNMENT_WINDOW_MS = LIVE_EXCHANGE_CONFIG.alignment_window_ms
    MIN_PROFIT_PIPS = LIVE_EXCHANGE_CONFIG.min_profit_pips
    MIN_CONFIDENCE = LIVE_EXCHANGE_CONFIG.min_confidence

# ============================================================================

# Global instances (conditionally initialized based on mode)
mt5_client = None
tick_streamer = None
bar_aggregators: Dict[str, Any] = {}

# Multi-source components
mt5_data_source = None
synthetic_sources: List[SessionAwareSyntheticSource] = []
live_feed_setup = None  # LiveFeedSetup in LIVE_USDINR_EXCHANGES mode
# Opportunities seen in live mode, kept locally so the mode works without Redis
# and the semantic engine (which only see them via arbex.raw_opps).
live_opportunities: "deque[Dict[str, Any]]" = deque(maxlen=500)
multi_source_streamer: Optional[MultiSourceStreamer] = None

# v2.0: Advanced state management and execution
state_store: Optional[StateStore] = None
arbitrage_state_machine: Optional[ArbitrageStateMachine] = None
time_weighted_metrics: Optional[TimeWeightedMetrics] = None
execution_engine: Optional[ExecutionEngine] = None
semantic_context_engine: Optional[SemanticContextEngine] = None

# v3.0: Experimental metrics collection
metrics_collector: Optional[MetricsCollector] = None

# v3.1: Sentiment bridge for live article evidence and historical bias.
# Allowlist = configured majors (env/default) plus whatever the arbitrage engine
# actually trades, so the traded symbol is always tracked and the two can't drift.
_sentiment_pair_allowlist = (
    _resolve_pair_allowlist()
    | {normalize_pair(get_active_symbol())}
    | {normalize_pair(symbol) for symbol in DEFAULT_SYMBOLS}
)
sentiment_bridge = SentimentBridge(pair_allowlist=_sentiment_pair_allowlist)

# Semantic snapshot attached to every logged live opportunity (H6b). Filled by a background
# task from cached lookups only, so the opportunity hot path never makes a network call.
from backend.core.currency_bias_channels import CurrencyBiasClient, channel_snapshot, currency_bias_enabled
from backend.core import semantic_apply, semantic_shadow

currency_bias_client = CurrencyBiasClient(sentiment_bridge)
_window_bias_cache: Dict[str, Dict[str, Any]] = {}
_window_bias_v2_cache: Dict[str, Dict[str, Any]] = {}
_release_cache: Dict[str, Optional[Dict[str, Any]]] = {}
_shadow_cache: Dict[str, Dict[str, Any]] = {}      # C43 shadow inputs per pair
SEMANTIC_SNAPSHOT_REFRESH_SECONDS = 30.0
WINDOW_V2_EXTRAS = ("source", "release_items", "news_items", "unoriented_items", "duplicates_dropped",
                    "late_dropped", "expected_move_bps", "release_age_minutes", "evidence_weight",
                    "market_bias")


def _window_bias_v2(client, pair: str) -> Dict[str, Any]:
    """Window v2 (C35, shadow) through the live window's own penalty formula, so RQ5 compares inputs."""
    payload = sentiment_bridge.get_window_bias_v2(pair, client._window_minutes)
    bias = client._to_bias(pair=pair, payload=payload, freshness_seconds=0.0).to_dict()
    return {**bias, **{key: payload.get(key) for key in WINDOW_V2_EXTRAS}}


async def refresh_semantic_snapshot_cache() -> None:
    from backend.core.semantic_engine import LiveNewsBiasClient

    client = LiveNewsBiasClient(bridge=sentiment_bridge, direction_lookup=currency_bias_client.cached)
    while True:
        try:
            for pair in sorted(_sentiment_pair_allowlist):
                _window_bias_cache[pair] = (await client.get_bias(pair)).to_dict()
                _release_cache[pair] = await asyncio.to_thread(sentiment_bridge.latest_release, pair)
                try:
                    _window_bias_v2_cache[pair] = await asyncio.to_thread(_window_bias_v2, client, pair)
                except Exception as e:      # shadow only: never disturbs the live window
                    logger.warning(f"Window bias v2 failed for {pair}: {e}")
                if semantic_shadow.shadow_enabled():
                    try:
                        _shadow_cache[pair] = await asyncio.to_thread(
                            semantic_shadow.pair_shadow, sentiment_bridge, currency_bias_client.cached(pair),
                            pair, client._window_minutes)
                    except Exception as e:      # C43 shadow only: never disturbs the live window
                        logger.warning(f"Semantic shadow inputs failed for {pair}: {e}")
            await asyncio.to_thread(currency_bias_client.refresh)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"Semantic snapshot refresh failed: {e}")
        await asyncio.sleep(SEMANTIC_SNAPSHOT_REFRESH_SECONDS)


def _semantic_snapshot(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        pair = normalize_pair(str((row.get("symbols") or [""])[0]))
        return channel_snapshot(pair, str(row.get("type")), window_bias=_window_bias_cache.get(pair),
                                client=currency_bias_client, applied=currency_bias_enabled(),
                                release=_release_cache.get(pair),
                                window_bias_v2=_window_bias_v2_cache.get(pair))
    except Exception as e:      # the log must never fail because of the snapshot
        logger.warning(f"Semantic snapshot failed: {e}")
        return None

# Retail dashboard (/ui/*): display-only state fed after the recorder (see ui_routes).
from backend.server import ui_routes

ui_state = ui_routes.UIState()


def _ui_observe(row: Dict[str, Any]) -> None:
    try:
        ui_state.observe_row(row)
    except Exception as e:      # display only: never disturbs detection or the recorder
        logger.warning(f"UI state update failed: {e}")


# v4.0: Orderbook Streaming Service
orderbook_service: Optional[OrderbookService] = None




# ============================================================================
# FEED MANAGEMENT — synthetic / live / replay, switchable at runtime
# ============================================================================
# Synthetic and live-exchange modes share the whole pipeline downstream of the
# data sources, so the server can swap the sources while it runs. MT5 mode is
# not switchable (it needs a Windows terminal and was chosen at startup).

FEED_MODES = ("synthetic", "live", "replay")
feed_state: Dict[str, Any] = {"mode": None, "replay_session": None, "last_error": None, "switched_at": None}
_feed_lock = asyncio.Lock()
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _reload_env() -> None:
    """Re-read .env so API keys added while the server runs are picked up."""
    try:
        from dotenv import load_dotenv
        load_dotenv(_ENV_FILE, override=True)
    except ImportError:
        pass


def _recordings_root() -> Path:
    from backend.core.data_sources.live_feeds import DEFAULT_RECORD_DIR
    root = os.environ.get("ARBEX_RECORD_DIR", str(DEFAULT_RECORD_DIR))
    return Path(DEFAULT_RECORD_DIR if root.lower() == "off" else root)


def _replay_sessions() -> List[str]:
    """Recorded sessions available for replay (newest first)."""
    root = _recordings_root()
    if not root.is_dir():
        return []
    return sorted((d.name for d in root.iterdir()
                   if d.is_dir() and any(f.name != "opportunities.jsonl" for f in d.glob("*.jsonl"))),
                  reverse=True)


def feed_availability() -> Dict[str, Any]:
    _reload_env()
    providers = []
    if os.environ.get("UPSTOX_ACCESS_TOKEN"):
        providers.append("upstox")
    if os.environ.get("KITE_API_KEY") and os.environ.get("KITE_ACCESS_TOKEN"):
        providers.append("kite")
    # Non-INR pairs on the free spot venues (Kraken, Bitstamp, TrueFX) need no credentials.
    from backend.core.instruments import SPOT_SYMBOLS
    spot_pairs = [] if os.environ.get("ARBEX_SPOT_VENUES", "").strip().lower() == "off" else \
        [s for s in configured_symbols() if s in SPOT_SYMBOLS]
    if spot_pairs:
        providers.append("spot")
    sessions = _replay_sessions()
    switchable = is_synthetic_mode() or is_live_exchange_mode()
    return {
        "switchable": switchable,
        "synthetic": {"available": switchable},
        "live": {
            "available": switchable and bool(providers),
            "providers": providers,
            "spot_pairs": spot_pairs,
            "reason": None if providers else
                "Add UPSTOX_ACCESS_TOKEN (free) or KITE_API_KEY + KITE_ACCESS_TOKEN to .env, or add a non-INR pair "
                "(e.g. ARBEX_SYMBOLS=USDINR,EURUSD) for the free spot venues - no restart needed.",
        },
        "replay": {
            "available": switchable and bool(sessions),
            "sessions": sessions,
            "reason": None if sessions else "No recorded sessions yet - run live mode during market hours to record one.",
        },
    }


def _reset_market_caches() -> None:
    """Forget prices, candles and opportunities from the previous feed."""
    from backend.core.bar_aggregator import MultiIntervalAggregator
    for symbol in DEFAULT_SYMBOLS:
        bar_aggregators[symbol] = MultiIntervalAggregator(DEFAULT_INTERVALS, ws_manager)
    ws_manager.reset_feed_state()
    live_opportunities.clear()
    ui_state.reset_market()            # charts, counts and quotes of the old feed too


async def _start_orderbook_service(symbols: Optional[List[str]] = None) -> None:
    global orderbook_service
    orderbook_service = OrderbookService(redis_client=redis_client)
    orderbook_service.register_adapter(SyntheticStreamAdapter(symbols))
    orderbook_service.register_adapter(TradingViewStreamAdapter())
    orderbook_service.register_adapter(MT5StreamAdapter())
    await orderbook_service.start()
    logger.info("Initialized OrderbookService with modular adapters")


async def _prepare_feed(mode: str, replay_path: Optional[str] = None):
    """Build live/replay legs without touching the running feed (may raise)."""
    from backend.core.data_sources.live_feeds import build_live_exchange_sources, build_replay_sources
    if mode == "replay":
        return build_replay_sources(
            replay_path, speed=float(os.environ.get("ARBEX_REPLAY_SPEED", "1.0")),
            loop=os.environ.get("ARBEX_REPLAY_LOOP", "1") != "0")
    # Network calls (instrument masters) run off the event loop.
    symbols, _ = resolve_symbols(configured_symbols(), LIVE_EXCHANGE_SUPPORTED_SYMBOLS, [RESEARCH_SYMBOL])
    return await asyncio.to_thread(build_live_exchange_sources, symbols=symbols)


async def _start_synthetic() -> None:
    global multi_source_streamer, synthetic_sources
    logger.info(f"Initializing Synthetic Research Pipeline: {', '.join(DEFAULT_SYMBOLS)}")
    reset_synthetic_state(seed=42)  # reproducible session
    arbitrage_config = ArbitrageConfig(
        min_profit_pips=ARBITRAGE_RESEARCH_CONFIG.min_profit_pips,
        min_confidence=ARBITRAGE_RESEARCH_CONFIG.min_confidence,
        enable_cross_source=True,       # Cross-provider detection
        enable_triangular=False,        # Cross-source only: one pair per window
        enable_session_analysis=True,   # Session inefficiency detection
    )
    multi_source_streamer = MultiSourceStreamer(
        ws_manager=ws_manager,
        bar_aggregators=bar_aggregators,
        arbitrage_config=arbitrage_config,
        ranking_config=RankingConfig(min_composite_score=20.0, max_results=100),
        alignment_window_ms=ARBITRAGE_RESEARCH_CONFIG.alignment_window_ms,
    )
    synthetic_sources = create_synthetic_sources(DEFAULT_SYMBOLS)
    for source in synthetic_sources:
        multi_source_streamer.add_source(source)
        logger.info(f"Added synthetic source: {source.source_id} "
                    f"(session={source.session.value}, provider={source.provider.value})")
    await multi_source_streamer.start(symbols=DEFAULT_SYMBOLS)
    await _start_orderbook_service(DEFAULT_SYMBOLS)   # synthetic depth for the orderbook panel
    logger.info(f"Synthetic research pipeline initialized with {len(synthetic_sources)} data sources")


async def _start_live(setup) -> None:
    global multi_source_streamer, live_feed_setup
    live_feed_setup = setup
    from backend.core.data_sources.live_feeds import BasisTracker
    setup.basis = BasisTracker()
    for line in setup.describe():
        logger.info(f"  {line}")
    arbitrage_config = ArbitrageConfig(
        min_profit_pips=LIVE_EXCHANGE_CONFIG.min_profit_pips,
        min_profit_ticks=LIVE_EXCHANGE_CONFIG.min_profit_ticks,   # one tick of each pair
        min_confidence=LIVE_EXCHANGE_CONFIG.min_confidence,
        max_latency_risk_ms=LIVE_EXCHANGE_CONFIG.max_latency_risk_ms,
        enable_cross_source=True,         # crossed books between legs
        enable_triangular=False,          # single instrument
        enable_session_analysis=False,    # not an executable trade
        enable_latency_arbitrage=False,   # mid gaps without a cross are not arbitrage
        skip_same_venue=True,             # Upstox-NSE vs Kite-NSE is one book, not a trade
        basis_for=lambda buy, sell: setup.basis.basis(buy, sell) if setup.basis else None,
    )
    multi_source_streamer = MultiSourceStreamer(
        ws_manager=ws_manager,
        bar_aggregators=bar_aggregators,
        arbitrage_config=arbitrage_config,
        ranking_config=RankingConfig(min_composite_score=0.0, max_results=100),
        alignment_window_ms=LIVE_EXCHANGE_CONFIG.alignment_window_ms,
        comparison_every=1,   # 1 Hz feeds: refresh the venue comparison on every tick
    )
    for source in setup.sources:
        multi_source_streamer.add_source(source)

    sources_by_id = {s.source_id: s for s in setup.sources}

    def _latest_recv_ms(row) -> Dict[str, Optional[int]]:
        out: Dict[str, Optional[int]] = {}
        for side in ("buy_source", "sell_source"):
            src = sources_by_id.get(str(row.get(side)))
            q = src.hub.latest(src.contract.instrument_key) if src is not None else None
            out[str(row.get(side))] = q.recv_ts_ms if q is not None else None
        return out

    def _log_live_opportunity(opp):
        row = opp.to_dict()
        row["semantic_snapshot"] = _semantic_snapshot(row)
        if semantic_apply.apply_mode() == "risk":          # Phase 2, off until after 18 Nov
            try:
                semantic_apply.apply_to_row(row, row["semantic_snapshot"], older_leg_age_ms=(
                    semantic_apply.older_leg_age_ms(row, _latest_recv_ms(row))))
            except Exception as e:      # the log must never fail because of the application
                logger.warning(f"Semantic application failed: {e}")
        live_opportunities.append(row)
        rec = setup.recorder
        if rec is not None and rec.session_dir is not None:
            with (rec.session_dir / "opportunities.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        _ui_observe(row)        # after the row is written; reads it, never changes it

    multi_source_streamer.on_arbitrage(_log_live_opportunity)

    # C43 shadow engine (ARBEX_SEMANTIC_SHADOW=1): what the Phase 2 switches would record, written
    # to its own file outside the recordings root; registered after the recorder, never touches it.
    if semantic_shadow.shadow_enabled():
        shadow_writer = semantic_shadow.ShadowWriter()
        logger.info(f"C43 semantic shadow on: {semantic_shadow.shadow_root()}")

        def _log_shadow(opp):
            try:
                row = opp.to_dict()
                pair = normalize_pair(str((row.get("symbols") or [""])[0]))
                shadow_writer.write(semantic_shadow.shadow_row(
                    row, _semantic_snapshot(row), pair, _shadow_cache.get(pair),
                    older_leg_age_ms=semantic_apply.older_leg_age_ms(row, _latest_recv_ms(row))))
            except Exception as e:      # shadow only: never disturbs detection or the recorder
                logger.warning(f"Semantic shadow row failed: {e}")

        multi_source_streamer.on_arbitrage(_log_shadow)

    # Dashboard stream without Redis (display only; registered after the recorder, which it
    # never touches). Reuses this process's bridge and currency-bias client.
    from backend.core.redis_client import redis_client as _redis
    from backend.core.semantic_engine import LiveNewsBiasClient, SemanticEngine
    from backend.core.arbitrage.opportunity_tracker import tracker_config_for_poll_interval
    from backend.server.inprocess_scorer import InProcessScorer

    def _scoring_engine(publish):
        # Under the C43 shadow the dashboard ranking shows the risk channel applied (display only;
        # direction is not applied, as in Phase 2). Otherwise ARBEX_CURRENCY_BIAS decides, as before.
        shadow = semantic_shadow.shadow_enabled()
        return SemanticEngine(news_bias_provider=LiveNewsBiasClient(
                                  bridge=sentiment_bridge, direction_lookup=currency_bias_client.cached),
                              publisher=publish, currency_bias_client=currency_bias_client,
                              currency_bias=True if shadow else None,
                              apply_direction=False if shadow else True,
                              # venues are polled (live and recorded replays alike): see the helper
                              tracker_config=tracker_config_for_poll_interval(
                                  float(os.environ.get("ARBEX_SPOT_POLL_INTERVAL", "1.0"))))

    async def _broadcast_scored(message):
        try:
            ui_state.note_scored(message)       # how long the gap lasted, for the retail dashboard
        except Exception as e:
            logger.warning(f"UI persistence note failed: {e}")
        await ws_manager.broadcast_arbitrage(message)

    multi_source_streamer.on_arbitrage(InProcessScorer(
        _scoring_engine, _broadcast_scored, redis_connected=lambda: _redis._is_connected))

    # Real depth to the dashboard's orderbook panel (hubs poll on their own threads).
    loop = asyncio.get_running_loop()
    by_key = {s.contract.instrument_key: s for s in setup.sources}

    def _publish_depth(hub_name, quotes):
        for key, q in quotes.items():
            leg = by_key.get(key)
            if leg is None:
                continue
            msg = json.dumps({"type": "orderbook", "data": {
                "symbol": leg.symbol, "source": leg.source_id, "timestamp": q.recv_ts_ms,
                "bids": [{"price": lv["price"], "volume": lv["qty"]} for lv in q.depth.get("bids", [])],
                "asks": [{"price": lv["price"], "volume": lv["qty"]} for lv in q.depth.get("asks", [])],
            }}) + "\n"
            asyncio.run_coroutine_threadsafe(
                ws_manager._broadcast_to_channel("dashboard:unified", msg), loop)

    # Typical gap between venues of a pair, so a persistent venue basis is not
    # read as arbitrage on every poll (see BasisTracker).
    leg_symbols = {s.source_id: s.symbol for s in setup.sources}

    def _observe_basis(hub_name, quotes):
        setup.basis.observe({s.source_id: s.hub.latest(s.contract.instrument_key) for s in setup.sources},
                            leg_symbols)

    for hub in setup.hubs.values():
        hub.add_listener(_publish_depth)
        hub.add_listener(_observe_basis)
    await multi_source_streamer.start(symbols=DEFAULT_SYMBOLS)
    logger.info(f"Live exchange pipeline initialized with {len(setup.sources)} legs")


async def _stop_feed() -> None:
    """Stop the running synthetic/live/replay feed and release its sources."""
    global multi_source_streamer, synthetic_sources, live_feed_setup, orderbook_service
    if multi_source_streamer:
        await multi_source_streamer.stop()
        multi_source_streamer = None
    for source in synthetic_sources:
        source.disconnect()
    synthetic_sources = []
    if live_feed_setup:
        for source in live_feed_setup.sources:
            source.disconnect()
        live_feed_setup = None
    if orderbook_service:
        await orderbook_service.stop()
        orderbook_service = None


async def switch_feed(mode: str, *, replay_path: Optional[str] = None,
                      replay_session: Optional[str] = None, prepared=None) -> None:
    """
    Switch the running feed. Live/replay legs are built *before* the current
    feed is stopped, so a failure (bad token, network, no common expiry) leaves
    the current feed running and raises.
    """
    import backend.config as config_module
    if mode not in FEED_MODES:
        raise ValueError(f"unknown feed mode {mode!r}")
    async with _feed_lock:
        if mode == "live":
            _reload_env()
        setup = prepared if prepared is not None else (
            None if mode == "synthetic" else await _prepare_feed(mode, replay_path))
        await _stop_feed()
        _set_symbols(mode, setup)
        _reset_market_caches()
        config_module.DATA_MODE = (DataMode.SYNTHETIC_USDINR_ONLY if mode == "synthetic"
                                   else DataMode.LIVE_USDINR_EXCHANGES)
        if mode == "synthetic":
            await _start_synthetic()
        else:
            await _start_live(setup)
        feed_state.update(mode=mode, replay_session=replay_session if mode == "replay" else None,
                          last_error=None, switched_at=int(time.time() * 1000))
    await ws_manager.broadcast_to_dashboard("feed_mode", {"data": {"mode": mode}})
    logger.info(f"Feed mode is now {mode}")


def current_data_mode() -> DataMode:
    import backend.config as config_module
    return config_module.DATA_MODE


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context manager for startup/shutdown tasks.
    
    In SYNTHETIC_USDINR_ONLY mode:
    - Skips MT5 initialization entirely
    - Creates six session-aware synthetic USD/INR sources
    - Initializes arbitrage engine for cross-session/cross-provider detection
    
    In LIVE_MT5 mode:
    - Initializes MT5 connection (primary data source)
    - Creates synthetic source for comparison
    - Full arbitrage pipeline
    """
    global mt5_client, tick_streamer, bar_aggregators
    global mt5_data_source, synthetic_sources, multi_source_streamer, live_feed_setup
    global state_store, arbitrage_state_machine, time_weighted_metrics
    global execution_engine, semantic_context_engine
    global metrics_collector
    
    # Import bar aggregator here to avoid circular imports
    from backend.core.bar_aggregator import MultiIntervalAggregator
    
    # Startup
    logger.info("=" * 60)
    if is_synthetic_mode():
        logger.info("Starting FX Arbitrage Research Engine")
        logger.info("MODE: SYNTHETIC_USDINR_ONLY (Research Grade)")
        logger.info(f"Symbol: {RESEARCH_SYMBOL}")
        logger.info("MT5 Connection: DISABLED")
    elif is_live_exchange_mode():
        logger.info("Starting FX Arbitrage Engine on live exchange feeds")
        logger.info("MODE: LIVE_USDINR_EXCHANGES")
    else:
        logger.info("Starting MT5 Market Data Engine with Arbitrage Detection")
        logger.info("MODE: LIVE_MT5")
    logger.info("=" * 60)
    
    # Initialize bar aggregators for each symbol
    for symbol in DEFAULT_SYMBOLS:
        aggregator = MultiIntervalAggregator(DEFAULT_INTERVALS, ws_manager)
        bar_aggregators[symbol] = aggregator
    
    # =========================================================================
    # MODE-SPECIFIC INITIALIZATION
    # =========================================================================
    
    if is_synthetic_mode() or is_live_exchange_mode():
        # Synthetic, live and replay share one switchable pipeline (/feeds/mode).
        if is_synthetic_mode():
            await switch_feed("synthetic")
        else:
            replay_dir = os.environ.get("ARBEX_LIVE_REPLAY")
            try:
                await switch_feed("replay" if replay_dir else "live", replay_path=replay_dir,
                                  replay_session=Path(replay_dir).name if replay_dir else None)
            except Exception as e:
                # Keep the server up so /health, /live/status and the UI explain why.
                from backend.core.data_sources.live_feeds import LiveFeedSetup
                logger.error(f"Live feeds unavailable: {e}")
                await switch_feed("live", prepared=LiveFeedSetup(sources=[], hubs={}, skipped={"setup": str(e)}))
                feed_state["last_error"] = str(e)

    else:
        # =====================================================================
        # LIVE MT5 MODE (Original behavior)
        # =====================================================================
        # Import MT5 components only when needed
        from backend.core.mt5_client import MT5Client
        from backend.core.tick_streamer import TickStreamer
        from backend.core.data_sources.mt5_data_source import MT5DataSource
        
        # Initialize MT5 client
        mt5_client = MT5Client(
            path=MT5_PATH,
            login=MT5_LOGIN,
            password=MT5_PASSWORD,
            server=MT5_SERVER
        )
        
        if not mt5_client.connect():
            logger.error("Failed to connect to MT5. Please ensure MetaTrader 5 is running.")
            raise RuntimeError("MT5 connection failed")
        
        logger.info("-" * 60)
        logger.info("Initializing Arbitrage Detection Engine")
        logger.info("-" * 60)
        
        # Create arbitrage configuration
        arbitrage_config = ArbitrageConfig(
            min_profit_pips=MIN_PROFIT_PIPS,
            min_confidence=MIN_CONFIDENCE,
            enable_cross_source=True,
            enable_triangular=True,
            enable_session_analysis=True,
        )
        
        # Create ranking configuration
        ranking_config = RankingConfig(
            min_composite_score=30.0,
            max_results=50,
        )
        
        # Initialize multi-source streamer
        multi_source_streamer = MultiSourceStreamer(
            ws_manager=ws_manager,
            bar_aggregators=bar_aggregators,
            arbitrage_config=arbitrage_config,
            ranking_config=ranking_config,
            alignment_window_ms=ALIGNMENT_WINDOW_MS,
        )
        
        # Create MT5 data source plugin
        mt5_config = DataSourceConfig(
            source_id="mt5_primary",
            source_type="mt5",
            display_name="MT5 Primary Feed",
            priority=1,
            latency_estimate_ms=50.0,
            reliability_score=0.95,
            symbols=DEFAULT_SYMBOLS,
        )
        mt5_data_source = MT5DataSource(
            config=mt5_config,
            path=MT5_PATH,
            login=MT5_LOGIN,
            password=MT5_PASSWORD,
            server=MT5_SERVER,
        )
        multi_source_streamer.add_source(mt5_data_source)
        logger.info(f"Added data source: MT5 Primary Feed")
        
        # Start multi-source streaming
        await multi_source_streamer.start(symbols=DEFAULT_SYMBOLS)
        
        logger.info(f"Arbitrage detection enabled with {len(multi_source_streamer.get_sources())} data sources")
    
    # =========================================================================
    # STATE MANAGEMENT & EXECUTION ENGINE SETUP (v2.0) - Both Modes
    # =========================================================================
    
    logger.info("-" * 60)
    logger.info("Initializing v2.0 State Management & Execution")
    logger.info("-" * 60)
    
    # Initialize StateStore - central state management
    state_store = StateStore(alignment_window_ms=ALIGNMENT_WINDOW_MS)
    logger.info("Initialized StateStore")
    
    # Initialize ArbitrageStateMachine with confirmation windows
    state_machine_config = StateMachineConfig(
        confirmation_window_ms=100,
        cooldown_period_ms=500,
        min_profit_pips=MIN_PROFIT_PIPS,
        min_confidence=MIN_CONFIDENCE,
        min_stability=0.3,
    )
    
    # Define callback for confirmed opportunities
    def on_opportunity_confirmed(confirmed):
        """Handle confirmed arbitrage opportunities."""
        logger.info(f"[CONFIRMED] {confirmed.symbol}: {confirmed.profit_pips:.2f} pips "
                   f"(conf={confirmed.confidence:.2f}, stab={confirmed.stability:.2f})")
        # Update state store
        state_store.update_arbitrage_state(
            symbol=confirmed.symbol,
            state=ArbitrageState.CONFIRMED.value,
            profit_pips=confirmed.profit_pips,
            confidence=confirmed.confidence,
            stability=confirmed.stability,
            best_buy_source=confirmed.buy_source,
            best_sell_source=confirmed.sell_source,
        )
    
    arbitrage_state_machine = ArbitrageStateMachine(
        config=state_machine_config,
        on_confirmed=on_opportunity_confirmed,
    )
    
    # Add symbols to the state machine
    for symbol in DEFAULT_SYMBOLS:
        arbitrage_state_machine.add_symbol(symbol)
    
    logger.info("Initialized ArbitrageStateMachine with confirmation windows")
    
    # Initialize TimeWeightedMetrics for EMA-based scoring
    time_weighted_metrics = TimeWeightedMetrics(
        profit_ema_span=10,
        confidence_ema_span=5,
    )
    # Add symbols to the metrics tracker
    for symbol in DEFAULT_SYMBOLS:
        time_weighted_metrics.add_symbol(symbol)
    logger.info("Initialized TimeWeightedMetrics")
    
    # Initialize ExecutionEngine with PaperBroker
    risk_limits = RiskLimits(
        max_position_size=0.1,
        max_daily_loss=1000.0,
        min_confidence=0.7,
        min_stability=0.5,
        min_profit_pips=0.3,
    )
    execution_config = ExecutionConfig(
        mode=ExecutionState.PAPER,
        risk_limits=risk_limits,
        enable_audit_log=True,
    )
    execution_engine = ExecutionEngine(config=execution_config)
    execution_engine.set_broker(PaperBroker())
    await execution_engine.start()
    logger.info("Initialized ExecutionEngine in PAPER mode")
    
    # Initialize SemanticContextEngine (embeddings disabled by default)
    context_config = ContextConfig(
        enable_embeddings=False,
        max_risk_adjustment=0.3,
    )
    semantic_context_engine = SemanticContextEngine(config=context_config)
    logger.info("Initialized SemanticContextEngine")
    
    # Initialize MetricsCollector for research analytics
    metrics_collector = MetricsCollector()
    logger.info("Initialized MetricsCollector for experimental output")
    
    # OrderbookService: synthetic mode starts it with its feed (switch_feed);
    # MT5 mode keeps it for the whole session.
    if not (is_synthetic_mode() or is_live_exchange_mode()):
        await _start_orderbook_service()

    sentiment_bridge.start_live_ingest()
    logger.info("Started SentimentBridge live feed ingest")
    semantic_snapshot_task = asyncio.create_task(refresh_semantic_snapshot_cache())
    
    logger.info("=" * 60)
    logger.info("Server startup complete")
    if is_synthetic_mode():
        logger.info("RESEARCH MODE ACTIVE - Synthetic USD/INR feeds only")
        logger.info(f"Data sources: {len(synthetic_sources)}")
        for src in synthetic_sources:
            logger.info(f"  - {src.source_id}: {src.session.value} / {src.provider.value}")
    elif is_live_exchange_mode() and live_feed_setup:
        logger.info("LIVE MODE ACTIVE - NSE/BSE USD/INR futures")
        if live_feed_setup.recorder:
            logger.info(f"Recording quotes under {os.environ.get('ARBEX_RECORD_DIR', 'research/recordings')}")
    logger.info("=" * 60)
    logger.info(f"WebSocket endpoints:")
    logger.info(f"  - ws://localhost:8000/ws/ticks/{{symbol}}")
    logger.info(f"  - ws://localhost:8000/ws/candles/{{symbol}}/{{interval}}")
    logger.info(f"  - ws://localhost:8000/ws/market/{{symbol}}")
    logger.info(f"  - ws://localhost:8000/ws/arbitrage")
    logger.info(f"  - ws://localhost:8000/ws/arbitrage/{{symbol}}")
    logger.info(f"  - ws://localhost:8000/ws/sources/{{symbol}}")
    logger.info(f"  - ws://localhost:8000/ws/dashboard (unified dashboard)")
    logger.info("-" * 60)
    
    # Start WebSocketManager background tasks (Redis listeners)
    ws_manager.start_background_tasks()
    
    # Start background task for periodic state updates
    state_broadcast_task = None
    
    async def broadcast_state_periodically():
        """Broadcast state machine states to dashboard every 2 seconds."""
        while True:
            try:
                await asyncio.sleep(2)
                if arbitrage_state_machine:
                    states = arbitrage_state_machine.get_all_states()
                    await ws_manager.broadcast_state_update(states)
                if multi_source_streamer is not None:     # dashboard tick counter
                    from backend.server.inprocess_scorer import dashboard_stats
                    await ws_manager.broadcast_to_dashboard(
                        "stats", dashboard_stats(multi_source_streamer.get_stats()))
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Error broadcasting state update: {e}")
    
    state_broadcast_task = asyncio.create_task(broadcast_state_periodically())
    logger.info("Started periodic state broadcast task")
    
    yield
    
    # Shutdown
    logger.info("Shutting down...")
    
    # Cancel state broadcast task
    if state_broadcast_task:
        state_broadcast_task.cancel()
        try:
            await state_broadcast_task
        except asyncio.CancelledError:
            pass
    
    # Stop execution engine
    if execution_engine:
        await execution_engine.stop()
        logger.info("Stopped ExecutionEngine")
        

    semantic_snapshot_task.cancel()
    try:
        await semantic_snapshot_task
    except asyncio.CancelledError:
        pass
    sentiment_bridge.stop_live_ingest()
    logger.info("Stopped SentimentBridge live feed ingest")
    
    # Stop original tick streams (if used)
    if tick_streamer:
        await tick_streamer.stop_all()
    
    # Stop the feed (streamer, sources, orderbook service)
    if is_synthetic_mode() or is_live_exchange_mode():
        await _stop_feed()
        logger.info("Stopped feed")
    else:
        if multi_source_streamer:
            await multi_source_streamer.stop()
        if orderbook_service:
            await orderbook_service.stop()
        if mt5_data_source:
            mt5_data_source.disconnect()
        if mt5_client:
            mt5_client.disconnect()
    
    logger.info("Shutdown complete")


# Create FastAPI app
app = FastAPI(
    title="FX Arbitrage Research Engine" if is_synthetic_mode() else "MT5 Market Data Engine",
    description=f"""
{"Research-grade FX arbitrage detection system with synthetic USD/INR feeds." if is_synthetic_mode() else "Real-time MetaTrader 5 tick and candle streaming API."}

## Current Mode: {"SYNTHETIC_USDINR_ONLY (Research)" if is_synthetic_mode() else "LIVE_MT5"}

{"### Synthetic Data Sources" if is_synthetic_mode() else ""}
{"- Bloomberg Tokyo USD/INR" if is_synthetic_mode() else ""}
{"- Reuters Tokyo USD/INR" if is_synthetic_mode() else ""}
{"- Bloomberg London USD/INR" if is_synthetic_mode() else ""}
{"- Reuters London USD/INR" if is_synthetic_mode() else ""}
{"- Bloomberg New York USD/INR" if is_synthetic_mode() else ""}
{"- Reuters New York USD/INR" if is_synthetic_mode() else ""}

## Features
- Multi-source FX data streaming {"(6 synthetic USD/INR feeds)" if is_synthetic_mode() else "(MT5 + Synthetic feeds)"}
- Real-time arbitrage opportunity detection
- Cross-source {"and cross-session" if is_synthetic_mode() else ", triangular, and session-based"} arbitrage
- Configurable time alignment windows
- Opportunity ranking and scoring

## WebSocket Endpoints
- `/ws/ticks/{{symbol}}` - Real-time tick stream
- `/ws/candles/{{symbol}}/{{interval}}` - Real-time candle stream
- `/ws/market/{{symbol}}` - Aggregated market state
- `/ws/arbitrage` - All arbitrage opportunities
- `/ws/arbitrage/{{symbol}}` - Symbol-specific opportunities
- `/ws/sources/{{symbol}}` - Source price comparisons
    """,
    version="3.0.0-research" if is_synthetic_mode() else "2.0.0",
    lifespan=lifespan
)

# CORS middleware for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, specify your frontend domain
    allow_credentials=True,
    allow_methods=["*"],
    expose_headers=["Server-Timing"],   # the dashboard's Status screen reads it (server time per request)
    allow_headers=["*"],
)

# Mount static files (frontend)
# Get the project root directory (2 levels up from this file)
PROJECT_ROOT = Path(__file__).parent.parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _ui_legs() -> List[Dict[str, Any]]:
    """Venue legs in the /live/status shape (subset), for the retail dashboard."""
    if not live_feed_setup:
        return []
    now_ms = int(time.time() * 1000)
    out = []
    for src in live_feed_setup.sources:
        q = src.hub.latest(src.contract.instrument_key)
        out.append({"id": src.source_id, "symbol": src.symbol, "provider": src.contract.provider,
                    "bid": q.bid if q else None, "ask": q.ask if q else None,
                    "spread_pips": round(to_pips(q.ask - q.bid, src.symbol), 4) if q and q.two_sided else None,
                    "age_ms": now_ms - q.recv_ts_ms if q else None, "recv_ts_ms": q.recv_ts_ms if q else None,
                    "healthy": src.is_healthy()})
    return out


async def _ui_currency_bias() -> Dict[str, Any]:
    payload = (await asyncio.to_thread(currency_bias_client.refresh) if currency_bias_client.due()
               else currency_bias_client.latest())
    return payload or {}


def _ui_spot_file() -> Optional[Path]:
    rec = getattr(live_feed_setup, "recorder", None) if live_feed_setup else None
    session_dir = getattr(rec, "session_dir", None) if rec is not None else None
    return Path(session_dir) / "spot.jsonl" if session_dir else None


def _ui_opportunities_file() -> Optional[Path]:
    spot = _ui_spot_file()
    return spot.with_name("opportunities.jsonl") if spot else None


def _ui_news_health() -> Dict[str, Any]:
    return {"status": currency_bias_client.status, "age_s": currency_bias_client.age_seconds()}


def _ui_episode_tolerance_ms() -> int:
    """The persistence tracker's gap tolerance for the live poll interval: one gap = one hypothetical trade."""
    from backend.core.arbitrage.opportunity_tracker import tracker_config_for_poll_interval
    return int(tracker_config_for_poll_interval(float(os.environ.get("ARBEX_SPOT_POLL_INTERVAL", "1.0"))).gap_tolerance_ms)


app.include_router(ui_routes.build_router(ui_routes.UIContext(
    state=ui_state,
    symbols=lambda: list(DEFAULT_SYMBOLS),
    last_ticks=lambda: ws_manager.last_ticks,
    legs=_ui_legs,
    feed_status=lambda: {"mode": feed_state.get("mode"), "replay_session": feed_state.get("replay_session")},
    tick_buffers=lambda: getattr(multi_source_streamer, "_tick_buffers", {}) if multi_source_streamer else {},
    currency_bias=_ui_currency_bias,
    bridge=sentiment_bridge,
    pairs=lambda: sorted(_sentiment_pair_allowlist),
    spot_file=_ui_spot_file,
    to_pips=to_pips,
    opportunities_file=_ui_opportunities_file,
    recordings_root=_recordings_root,
    news_health=_ui_news_health,
    episode_tolerance_ms=_ui_episode_tolerance_ms(),
)))


# ============================================================================
# REST Endpoints
# ============================================================================

@app.get("/legacy")
async def legacy_terminal():
    """The original synthetic USD/INR research terminal (kept for synthetic mode)."""
    research_file = FRONTEND_DIR / "arbitrage_research.html"
    if research_file.exists():
        return FileResponse(str(research_file))
    return {"error": "frontend/arbitrage_research.html not found"}


@app.get("/")
async def root():
    """Live exchange mode: the live monitor. Otherwise the synthetic research terminal."""
    if is_live_exchange_mode():
        # the synthetic USD/INR terminal shows nothing live and opens sockets for an absent pair
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/live", status_code=307)
    # Serve the Arbitrage Research dashboard
    research_file = FRONTEND_DIR / "arbitrage_research.html"
    if research_file.exists():
        return FileResponse(str(research_file))
    
    # Fallback to API info
    endpoints = {
        "health": "/health",
        "symbols": "/symbols",
        "intervals": "/intervals",
        "snapshot": "/snapshot/{symbol}",
        "ticks_ws": "/ws/ticks/{symbol}",
        "candles_ws": "/ws/candles/{symbol}/{interval}",
        "market_state_ws": "/ws/market/{symbol}",
        "arbitrage_ws": "/ws/arbitrage",
        "arbitrage_symbol_ws": "/ws/arbitrage/{symbol}",
        "sources_ws": "/ws/sources/{symbol}",
        "arbitrage_stats": "/arbitrage/stats",
        "arbitrage_recent": "/arbitrage/recent",
        "sources": "/sources",
    }
    
    if is_synthetic_mode():
        endpoints["research_config"] = "/research/config"
        endpoints["research_reset"] = "/research/reset"
    
    return {
        "service": "FX Arbitrage Research Engine" if is_synthetic_mode() else "MT5 Market Data Engine",
        "version": "3.0.0-research" if is_synthetic_mode() else "2.0.0",
        "status": "running",
        "mode": current_data_mode().value,
        "symbols": DEFAULT_SYMBOLS,
        "data_sources": len(synthetic_sources) if is_synthetic_mode() else "MT5 + Synthetic",
        "arbitrage_enabled": ENABLE_ARBITRAGE_DETECTION,
        "endpoints": endpoints,
    }


@app.get("/health")
async def health():
    """Health check endpoint with detailed status."""
    health_data = {
        "status": "healthy",
        "mode": current_data_mode().value,
        "active_channels": len(ws_manager.get_all_channels()),
        "symbols": DEFAULT_SYMBOLS,
        "intervals": DEFAULT_INTERVALS,
        "arbitrage_enabled": ENABLE_ARBITRAGE_DETECTION,
    }
    
    if is_synthetic_mode():
        health_data["synthetic_sources"] = len(synthetic_sources)
        health_data["mt5"] = "disabled"
        health_data["research_mode"] = True
        
        # Add source details
        health_data["source_details"] = [
            {
                "id": src.source_id,
                "session": src.session.value,
                "provider": src.provider.value,
                "connected": src.is_connected,
            }
            for src in synthetic_sources
        ]
    elif is_live_exchange_mode():
        health_data["mt5"] = "disabled"
        health_data["research_mode"] = False
        legs = live_feed_setup.sources if live_feed_setup else []
        health_data["live_legs"] = [
            {
                "id": src.source_id,
                "exchange": src.contract.exchange,
                "provider": src.contract.provider,
                "contract": src.contract.trading_symbol,
                "expiry": src.contract.expiry.isoformat() if src.contract.expiry else None,
                "healthy": src.is_healthy(),
                "suppressed_reason": src.get_stats()["suppressed_reason"],
            }
            for src in legs
        ]
        health_data["skipped_feeds"] = live_feed_setup.skipped if live_feed_setup else {}
        health_data["hubs"] = (
            {name: hub.stats() for name, hub in live_feed_setup.hubs.items()} if live_feed_setup else {}
        )
        if live_feed_setup and live_feed_setup.recorder:
            health_data["recorded_rows"] = live_feed_setup.recorder.rows_written
        if not any(src.is_healthy() for src in legs):
            health_data["status"] = "degraded"
    else:
        mt5_status = "connected" if (mt5_client and mt5_client.is_connected) else "disconnected"
        health_data["mt5"] = mt5_status
        health_data["research_mode"] = False
    
    # Add arbitrage-specific health info
    if multi_source_streamer:
        stats = multi_source_streamer.get_stats()
        health_data["data_sources"] = stats.get("sources", 0)
        health_data["ticks_processed"] = stats.get("ticks_processed", 0)
        health_data["arbitrage_opportunities"] = stats.get("arbitrage_opportunities_detected", 0)

    # Sentiment / news_stream integration health (network-free snapshot)
    health_data["sentiment"] = sentiment_bridge.get_health_snapshot()

    return health_data


@app.get("/sentiment/status")
async def get_sentiment_status(pair: str = "USD/INR"):
    """Sentiment service status plus local dataset metadata for a pair."""
    return await asyncio.to_thread(sentiment_bridge.get_status, pair)


@app.get("/sentiment/live")
async def get_sentiment_live(pair: str = "USD/INR", window_minutes: int = 30):
    """Return the live rolling news sentiment window used by the Arbex sentiment UI."""
    return await asyncio.to_thread(sentiment_bridge.get_live_sentiment, pair, window_minutes)


@app.get("/sentiment/articles/live")
async def get_sentiment_articles(pair: str = "USD/INR", window_minutes: int = 30, limit: int = 12):
    """Return the live article impact tape derived from the current sentiment window."""
    return await asyncio.to_thread(sentiment_bridge.get_live_articles, pair, window_minutes, limit)


@app.get("/sentiment/feed/live")
async def get_sentiment_feed(pair: str = "USD/INR", limit: int = 20):
    """Return the raw live news feed mirrored into Arbex with provenance and source drill-down."""
    return await asyncio.to_thread(sentiment_bridge.get_feed_snapshot, pair, limit)


@app.get("/sentiment/history/live")
async def get_sentiment_history(
    pair: str = "USD/INR",
    limit: int = 20,
    q: str | None = None,
    min_confidence: float | None = None,
    has_evidence: bool | None = None,
    source: str | None = None,
    event_category: str | None = None,
    from_timestamp: datetime | None = None,
    to_timestamp: datetime | None = None,
):
    """Return evidence-rich analyzed live article history mirrored into Arbex."""
    return await asyncio.to_thread(
        sentiment_bridge.get_analysis_history,
        pair,
        limit,
        q=q,
        min_confidence=min_confidence,
        has_evidence=has_evidence,
        source=source,
        event_category=event_category,
        from_timestamp=from_timestamp,
        to_timestamp=to_timestamp,
    )


@app.get("/sentiment/explanation/{event_id}")
async def get_sentiment_explanation(event_id: str, pair: str = "USD/INR"):
    """Return the full RAG-backed semantic explanation for one live or recent article."""
    return await asyncio.to_thread(sentiment_bridge.get_explanation, pair, event_id)


@app.get("/sentiment/bias")
async def get_sentiment_bias(
    pair: str = "USD/INR",
    from_timestamp: datetime | None = None,
    to_timestamp: datetime | None = None,
    aggregate_interval_minutes: int = 60,
    horizon_minutes: int = 60,
):
    """Return historical sentiment-bias bins from the local Arbex sentiment dataset copy."""
    now = datetime.now(UTC)
    resolved_to = to_timestamp.astimezone(UTC) if to_timestamp is not None else now
    resolved_from = from_timestamp.astimezone(UTC) if from_timestamp is not None else (resolved_to - timedelta(hours=24))
    return await asyncio.to_thread(
        sentiment_bridge.get_historical_bias,
        pair=pair,
        from_timestamp=resolved_from,
        to_timestamp=resolved_to,
        aggregate_interval_minutes=aggregate_interval_minutes,
        horizon_minutes=horizon_minutes,
    )


def _instrument_info(symbol: str) -> Dict[str, Any]:
    spec = get_instrument(symbol)
    return {"display": spec.display, "pip_size": spec.pip_size, "price_decimals": spec.price_decimals,
            "tick_size": spec.futures.tick_size if spec.futures else spec.tick_size,
            "quote_unit": spec.quote_unit, "exchange_listed": spec.futures is not None}


@app.get("/sentiment/window-bias")
async def get_sentiment_window_bias(pair: str = "USD/INR", window_minutes: int = 30):
    """Return the reaction-model-driven window bias applied to arbitrage confidence.

    This is the aggregate the semantic engine actually consumes, exposed so the
    dashboard can show the number that moved a decision rather than a proxy for it.
    """
    payload = await asyncio.to_thread(sentiment_bridge.get_window_bias, pair, window_minutes)
    # An empty window omits these fields; give API consumers one shape (the bridge, which the
    # recorder's path also uses, is left untouched).
    for key, value in (("direction", "neutral"), ("semantic_score", 0.0), ("activity_factor", 0.0)):
        payload.setdefault(key, value)
    return payload


@app.get("/sentiment/currency-bias")
async def get_sentiment_currency_bias():
    """Per-currency market bias and per-pair relative bias (semantic /v1/currency-index).

    `enabled` is false when the service runs without SEMANTIC_CURRENCY_BIAS, so the
    dashboard hides the panel. `applied_to_ranking` reports ARBEX_CURRENCY_BIAS.
    """
    # Within the TTL (or a TTL after a failure) the dashboard gets the cached index instead of a
    # service call per poll.
    payload = (await asyncio.to_thread(currency_bias_client.refresh) if currency_bias_client.due()
               else currency_bias_client.latest())
    if not payload:
        return {"enabled": False, "status": currency_bias_client.status,
                "applied_to_ranking": currency_bias_enabled()}
    return {**payload, "enabled": True, "status": currency_bias_client.status,
            "applied_to_ranking": currency_bias_enabled()}


@app.get("/sentiment/metrics")
async def get_sentiment_service_metrics():
    """Return news_stream throughput and model telemetry (upstream /metrics)."""
    return await asyncio.to_thread(sentiment_bridge.get_service_metrics)


@app.get("/sentiment/evaluation")
async def get_sentiment_model_evaluation():
    """Return the live reaction-model evaluation block (upstream /evaluation)."""
    return await asyncio.to_thread(sentiment_bridge.get_model_evaluation)


@app.get("/sentiment/correlation")
async def get_sentiment_correlation(offset: int = 0, limit: int = 200):
    """Return training rows pairing standardized surprise with realised reaction."""
    return await asyncio.to_thread(sentiment_bridge.get_correlation, offset, limit)


@app.get("/sentiment/benchmark")
async def get_sentiment_benchmark():
    """Return the local model-selection benchmark report, if generated."""
    return await asyncio.to_thread(sentiment_bridge.get_benchmark_report)


@app.get("/symbols")
async def get_symbols():
    """Get list of available symbols."""
    return {
        "symbols": DEFAULT_SYMBOLS,
        "active": DEFAULT_SYMBOLS,
        "requested": REQUESTED_SYMBOLS,
        "unsupported": UNSUPPORTED_SYMBOLS,
        "instruments": {s: _instrument_info(s) for s in DEFAULT_SYMBOLS},
    }


@app.get("/intervals")
async def get_intervals():
    """Get list of available intervals."""
    return {
        "intervals": DEFAULT_INTERVALS
    }


@app.get("/snapshot/{symbol}")
async def get_snapshot(symbol: str):
    """
    Get current market snapshot for a symbol.
    
    Returns:
        Current bid/ask, spread, time, and last candles for all intervals
    """
    symbol = symbol.upper()
    
    # Ensure symbol is being streamed
    if symbol not in DEFAULT_SYMBOLS:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not available")
    
    # Get last tick from WebSocket manager
    last_tick = ws_manager.last_ticks.get(symbol)
    if not last_tick:
        return {
            "symbol": symbol,
            "error": "No tick data available yet"
        }
    
    # Get last candles for all intervals
    last_candles = {}
    if symbol in bar_aggregators:
        aggregator = bar_aggregators[symbol]
        completed_bars = aggregator.get_last_completed_bars(symbol)
        for interval in DEFAULT_INTERVALS:
            if interval in completed_bars and completed_bars[interval]:
                last_candles[interval] = completed_bars[interval]
    
    return {
        "symbol": symbol,
        "bid": last_tick.get("bid"),
        "ask": last_tick.get("ask"),
        "spread": last_tick.get("spread"),
        "time": last_tick.get("time"),
        "last_candles": last_candles
    }


# ============================================================================
# WebSocket Endpoints
# ============================================================================

@app.websocket("/ws/ticks/{symbol}")
async def websocket_ticks(websocket: WebSocket, symbol: str):
    """
    WebSocket endpoint for tick streaming.
    
    Example: ws://localhost:8000/ws/ticks/EURUSD
    """
    # Ensure symbol is being streamed
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return
    
    await websocket_tick_endpoint(websocket, symbol.upper())


@app.websocket("/ws/candles/{symbol}/{interval}")
async def websocket_candles(websocket: WebSocket, symbol: str, interval: str):
    """
    WebSocket endpoint for candle streaming.
    
    Example: ws://localhost:8000/ws/candles/EURUSD/1s
    
    Intervals: 1s, 5s, 15s, 1m, 5m, 15m, 1h
    """
    # Validate interval (including micro-candles)
    valid_intervals = ["100ms", "500ms", "1s", "5s", "15s", "1m", "5m", "15m", "1h"]
    if interval not in valid_intervals:
        await websocket.close(code=1008, reason=f"Invalid interval: {interval}")
        return
    
    # Ensure symbol is being streamed
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return
    
    await websocket_candle_endpoint(websocket, symbol.upper(), interval)


@app.websocket("/ws/market/{symbol}")
async def websocket_market_state(websocket: WebSocket, symbol: str):
    """
    WebSocket endpoint for aggregated market state streaming.
    
    Example: ws://localhost:8000/ws/market/EURUSD
    
    Provides: spread, trend, momentum, volatility_rank, last_tick, last_candles
    """
    # Ensure symbol is being streamed
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return
    
    await websocket_market_state_endpoint(websocket, symbol.upper())


# ============================================================================
# ARBITRAGE ENDPOINTS
# ============================================================================

@app.get("/arbitrage/stats")
async def get_arbitrage_stats():
    """
    Get arbitrage detection statistics.
    
    Returns counts of detected opportunities by type, processing stats, etc.
    """
    if not ENABLE_ARBITRAGE_DETECTION:
        return {"error": "Arbitrage detection is not enabled"}
    
    stats = {
        "websocket_stats": ws_manager.get_arbitrage_stats(),
    }
    
    if multi_source_streamer:
        stats["engine_stats"] = multi_source_streamer.get_stats()
    
    return stats


@app.get("/arbitrage/recent")
async def get_recent_arbitrage(limit: int = 20):
    """
    Get recent arbitrage opportunities.
    
    Args:
        limit: Maximum number of opportunities to return (default 20)
    
    Returns:
        List of recent opportunities with scores and details
    """
    if not ENABLE_ARBITRAGE_DETECTION:
        return {"error": "Arbitrage detection is not enabled"}
    
    return {
        "opportunities": ws_manager.get_recent_arbitrage(limit=limit),
        "total_available": len(ws_manager.recent_arbitrage),
    }


class FeedModeRequest(BaseModel):
    mode: str                       # "synthetic" | "live" | "replay"
    session: Optional[str] = None   # replay: a recorded session name from GET /feeds/mode


def _feed_status() -> Dict[str, Any]:
    sources = []
    if multi_source_streamer:
        sources = sorted(multi_source_streamer.get_sources())
    return {
        "mode": feed_state["mode"],
        "replay_session": feed_state["replay_session"],
        "last_error": feed_state["last_error"],
        "switched_at": feed_state["switched_at"],
        "data_mode": current_data_mode().value,
        "sources": sources,
        "symbols": DEFAULT_SYMBOLS,
        "unsupported_symbols": UNSUPPORTED_SYMBOLS,
        "instruments": {s: _instrument_info(s) for s in DEFAULT_SYMBOLS},
        "available": feed_availability(),
    }


@app.get("/feeds/mode")
async def get_feed_mode():
    """Current feed (synthetic / live / replay) and which modes can be switched to."""
    return _feed_status()


@app.post("/feeds/mode")
async def set_feed_mode(req: FeedModeRequest):
    """
    Switch the running feed without restarting the server. Live and replay legs
    are built before the current feed stops, so a failure leaves it running.
    """
    avail = feed_availability()
    if not avail["switchable"]:
        return JSONResponse(status_code=409, content={"error": "Feed switching is not available in LIVE_MT5 mode."})
    if req.mode not in FEED_MODES:
        return JSONResponse(status_code=400, content={"error": f"mode must be one of {list(FEED_MODES)}"})
    if not avail[req.mode]["available"]:
        return JSONResponse(status_code=409, content={"error": avail[req.mode]["reason"], **_feed_status()})
    replay_path = None
    if req.mode == "replay":
        session = req.session or avail["replay"]["sessions"][0]
        if session not in avail["replay"]["sessions"]:   # only listed names, never a raw path
            return JSONResponse(status_code=400, content={"error": f"unknown recorded session {session!r}"})
        replay_path, req.session = str(_recordings_root() / session), session
    try:
        await switch_feed(req.mode, replay_path=replay_path, replay_session=req.session)
    except Exception as e:
        feed_state["last_error"] = f"Could not switch to {req.mode}: {e}"
        logger.error(feed_state["last_error"])
        return JSONResponse(status_code=409, content={"error": feed_state["last_error"], **_feed_status()})
    return _feed_status()


@app.get("/live")
async def live_monitor_page():
    """Self-updating view of the live exchange legs (polls /live/status)."""
    page = FRONTEND_DIR / "live_monitor.html"
    if page.exists():
        return FileResponse(str(page))
    return {"error": "frontend/live_monitor.html not found"}


@app.get("/live/status")
async def get_live_status():
    """
    Live NSE/BSE legs side by side: each venue's current book and the pairwise
    executable spread in paise (positive = crossed market = arbitrage before costs).
    """
    if not is_live_exchange_mode() or not live_feed_setup:
        return {"error": "Live exchange mode is not active (set ARBEX_DATA_MODE=LIVE_USDINR_EXCHANGES)"}
    from backend.core.data_sources.live_feeds import cross_spreads

    now_ms = int(time.time() * 1000)
    legs, quotes = [], {}
    for src in live_feed_setup.sources:
        q = src.hub.latest(src.contract.instrument_key)
        quotes[src.source_id] = q
        legs.append({
            "id": src.source_id,
            "symbol": src.symbol,
            "exchange": src.contract.exchange,
            "provider": src.contract.provider,
            "contract": src.contract.trading_symbol,
            "expiry": src.contract.expiry.isoformat() if src.contract.expiry else None,
            "bid": q.bid if q else None,
            "ask": q.ask if q else None,
            "bid_qty": q.bid_qty if q else None,
            "ask_qty": q.ask_qty if q else None,
            # in pips of the pair; for INR pairs a pip is one paisa
            "spread_pips": round(to_pips(q.ask - q.bid, src.symbol), 4) if q and q.two_sided else None,
            "spread_paise": (round(to_pips(q.ask - q.bid, src.symbol), 4)
                             if q and q.two_sided and src.symbol.endswith("INR") else None),
            "age_ms": now_ms - q.recv_ts_ms if q else None,
            "recv_ts_ms": q.recv_ts_ms if q else None,
            "last": q.last if q else None,
            "exchange_ts_ms": q.exchange_ts_ms if q else None,
            "healthy": src.is_healthy(),
            "suppressed_reason": src.get_stats()["suppressed_reason"],
        })
    return {
        "mode": "replay" if live_feed_setup.replay_dir else "live",
        "replay_dir": str(live_feed_setup.replay_dir) if live_feed_setup.replay_dir else None,
        # a looping replay re-detects the same recorded opportunities each pass
        "replay_loops": getattr(live_feed_setup.hubs.get("replay"), "loops", None),
        "legs": legs,
        "symbols": list(DEFAULT_SYMBOLS),
        "instruments": {sym: _instrument_info(sym) for sym in DEFAULT_SYMBOLS},
        "cross_spreads": _mark_stale(
            _with_basis(cross_spreads(quotes, {s.source_id: s.symbol for s in live_feed_setup.sources})), legs),
        "opportunities_seen": len(live_opportunities),
        "recent_opportunities": list(live_opportunities)[-20:],
        "hubs": {name: hub.stats() for name, hub in live_feed_setup.hubs.items()},
        "skipped_feeds": live_feed_setup.skipped,
        "recorded_rows": live_feed_setup.recorder.rows_written if live_feed_setup.recorder else 0,
    }


def _mark_stale(rows: List[dict], legs: List[dict]) -> List[dict]:
    """Flag crosses that use a leg the detector currently ignores (stale, one-sided or no quote).

    Display only: the detector already skips such legs (ExchangeLegSource.get_tick); this stops
    /live from presenting a cross against a minutes-old quote as a dislocation.
    """
    unhealthy = {leg["id"]: leg for leg in legs if not leg.get("healthy")}
    for row in rows:
        bad = [unhealthy[i] for i in (row.get("buy"), row.get("sell")) if i in unhealthy]
        row["stale"] = bool(bad)
        row["stale_legs"] = [{"id": leg["id"], "age_ms": leg.get("age_ms"),
                              "reason": leg.get("suppressed_reason")} for leg in bad]
    return rows


def _with_basis(rows: List[dict]) -> List[dict]:
    tracker = getattr(live_feed_setup, "basis", None)
    return tracker.annotate(rows) if tracker else rows


@app.get("/sources")
async def get_data_sources():
    """
    Get information about all data sources.
    
    Returns source IDs, types, connection status, and stats.
    """
    if not ENABLE_ARBITRAGE_DETECTION or not multi_source_streamer:
        return {"error": "Multi-source streaming is not enabled"}
    
    return {
        "sources": multi_source_streamer.get_sources(),
        "count": len(multi_source_streamer.get_sources()),
    }


@app.get("/api/price-data")
async def get_price_data(limit: int = 500):
    """
    Get recent price data for all symbols.
    
    Returns the latest ticks from the WebSocket manager's cache.
    """
    prices = {}
    for symbol in DEFAULT_SYMBOLS:
        tick = ws_manager.last_ticks.get(symbol)
        if tick:
            prices[symbol] = {
                "bid": tick.get("bid"),
                "ask": tick.get("ask"),
                "mid": tick.get("mid"),
                "spread": tick.get("spread"),
                "time": tick.get("time_ms"),
                "source": tick.get("source_id"),
            }
    return {
        "prices": prices,
        "count": len(prices),
    }


@app.get("/api/stats")
async def get_stats():
    """
    Get aggregate system statistics.
    
    Returns tick counts, latency stats, and source health.
    """
    stats = {
        "ticks_processed": 0,
        "sources_active": 0,
        "avg_latency_ms": 0,
        "symbols": DEFAULT_SYMBOLS,
        "mode": current_data_mode().value,
    }
    
    if multi_source_streamer:
        streamer_stats = multi_source_streamer.get_stats()
        stats["ticks_processed"] = streamer_stats.get("ticks_processed", 0)
        stats["sources_active"] = streamer_stats.get("sources", 0)
        stats["arbitrage_opportunities"] = streamer_stats.get("arbitrage_opportunities_detected", 0)
    
    if ws_manager:
        arb_stats = ws_manager.get_arbitrage_stats()
        stats["total_opportunities"] = arb_stats.get("total_opportunities", 0)
    
    return stats


# ============================================================================
# RESEARCH MODE ENDPOINTS
# ============================================================================

@app.get("/research/config")
async def get_research_config():
    """
    Get current research configuration.
    
    Returns session configs, provider configs, and generation parameters.
    Only available in SYNTHETIC_USDINR_ONLY mode.
    """
    if not is_synthetic_mode():
        return {"error": "Research endpoints only available in SYNTHETIC_USDINR_ONLY mode"}
    
    from backend.config import (
        SESSION_CONFIGS,
        PROVIDER_CONFIGS,
        SYNTHETIC_GENERATION_CONFIG,
        ARBITRAGE_RESEARCH_CONFIG,
    )
    
    return {
        "mode": current_data_mode().value,
        "symbol": DEFAULT_SYMBOLS[0] if DEFAULT_SYMBOLS else RESEARCH_SYMBOL,
        "symbols": list(DEFAULT_SYMBOLS),
        "sessions": {
            session.value: {
                "volatility_multiplier": cfg.volatility_multiplier,
                "spread_pips": cfg.spread_pips,
                "drift_pips_per_tick": cfg.drift_pips_per_tick,
                "description": cfg.description,
            }
            for session, cfg in SESSION_CONFIGS.items()
        },
        "providers": {
            provider.value: {
                "latency_ms": cfg.latency_ms,
                "jitter_ms": cfg.jitter_ms,
                "noise_pips": cfg.noise_pips,
                "smoothing_factor": cfg.smoothing_factor,
                "description": cfg.description,
            }
            for provider, cfg in PROVIDER_CONFIGS.items()
        },
        "generation": {
            "tick_interval_ms": SYNTHETIC_GENERATION_CONFIG.tick_interval_ms,
            "random_seed": SYNTHETIC_GENERATION_CONFIG.random_seed,
            "arbitrage_injection_rate": SYNTHETIC_GENERATION_CONFIG.arbitrage_injection_rate,
        },
        "arbitrage": {
            "min_profit_pips": ARBITRAGE_RESEARCH_CONFIG.min_profit_pips,
            "min_confidence": ARBITRAGE_RESEARCH_CONFIG.min_confidence,
            "alignment_window_ms": ARBITRAGE_RESEARCH_CONFIG.alignment_window_ms,
        },
    }


@app.post("/research/reset")
async def reset_research_session(seed: Optional[int] = None):
    """
    Reset synthetic data state for a new research session.
    
    Args:
        seed: Optional random seed for reproducibility
    
    Returns:
        Confirmation of reset
    """
    if not is_synthetic_mode():
        return {"error": "Research endpoints only available in SYNTHETIC_USDINR_ONLY mode"}
    
    reset_synthetic_state(seed=seed)
    
    return {
        "status": "reset",
        "new_seed": seed,
        "message": "Synthetic price state reset for new research session",
    }


@app.get("/research/sources")
async def get_research_sources():
    """
    Get detailed information about all synthetic sources.
    
    Returns session, provider, and current state for each source.
    """
    if not is_synthetic_mode():
        return {"error": "Research endpoints only available in SYNTHETIC_USDINR_ONLY mode"}
    
    sources_info = []
    for source in synthetic_sources:
        stats = source.get_stats()
        sources_info.append({
            "source_id": source.source_id,
            "symbol": source.symbol,
            "session": source.session.value,
            "provider": source.provider.value,
            "connected": source.is_connected,
            "current_price": stats.get("current_price"),
            "current_bid": stats.get("current_bid"),
            "current_ask": stats.get("current_ask"),
            "session_drift": stats.get("session_drift"),
            "ticks_generated": stats.get("generated_count"),
        })
    
    # Group by session
    by_session = {}
    for src in sources_info:
        session = src["session"]
        if session not in by_session:
            by_session[session] = []
        by_session[session].append(src)
    
    return {
        "total_sources": len(synthetic_sources),
        "sources": sources_info,
        "by_session": by_session,
    }


@app.get("/research/price-comparison")
async def get_research_price_comparison(symbol: Optional[str] = None):
    """
    Get current prices from all sources for cross-session/cross-provider comparison.
    
    Returns price matrix organized by session and provider, for one pair
    (`?symbol=EURINR`; default: the first active pair).
    """
    if not is_synthetic_mode():
        return {"error": "Research endpoints only available in SYNTHETIC_USDINR_ONLY mode"}
    symbol = (symbol or (DEFAULT_SYMBOLS[0] if DEFAULT_SYMBOLS else RESEARCH_SYMBOL)).upper()
    if symbol not in DEFAULT_SYMBOLS:
        return {"error": f"{symbol} is not an active pair; active: {DEFAULT_SYMBOLS}"}
    decimals = get_instrument(symbol).price_decimals
    
    # Get reference price
    from backend.core.data_sources.session_synthetic_source import SharedReferencePrice
    ref_price = SharedReferencePrice(symbol).get_price()
    
    # Build comparison matrix
    comparison = {
        "reference_price": round(ref_price, decimals),
        "symbol": symbol,
        "timestamp_ms": int(time.time() * 1000),
        "sessions": {},
    }
    
    for source in (s for s in synthetic_sources if s.symbol == symbol):
        session = source.session.value
        provider = source.provider.value
        stats = source.get_stats()
        
        if session not in comparison["sessions"]:
            comparison["sessions"][session] = {}
        
        comparison["sessions"][session][provider] = {
            "bid": stats.get("current_bid"),
            "ask": stats.get("current_ask"),
            "mid": stats.get("current_price"),
            "drift_from_ref": round(stats.get("current_price", 0) - ref_price, decimals),
            "spread_pips": round(to_pips(stats.get("current_ask", 0) - stats.get("current_bid", 0), symbol), 2),
        }
    
    # Calculate cross-session spreads
    sessions = list(comparison["sessions"].keys())
    cross_session = {}
    for i, s1 in enumerate(sessions):
        for s2 in sessions[i+1:]:
            # Compare Bloomberg prices across sessions
            if "Bloomberg" in comparison["sessions"][s1] and "Bloomberg" in comparison["sessions"][s2]:
                diff = comparison["sessions"][s1]["Bloomberg"]["mid"] - comparison["sessions"][s2]["Bloomberg"]["mid"]
                cross_session[f"{s1}_vs_{s2}_bloomberg"] = round(to_pips(diff, symbol), 2)
    
    comparison["cross_session_diff_pips"] = cross_session
    
    return comparison


@app.get("/session")
async def get_current_session():
    """
    Get current trading session information.
    
    Returns session name, overlap status, and characteristics.
    """
    from datetime import datetime, timezone
    
    now = datetime.now(timezone.utc)
    hour = now.hour
    
    # Session detection (UTC hours)
    # Sydney: 21:00-06:00 UTC
    # Tokyo: 23:00-08:00 UTC  
    # London: 07:00-16:00 UTC
    # New York: 12:00-21:00 UTC
    
    sessions = []
    
    if 21 <= hour or hour < 6:
        sessions.append("Sydney")
    if 23 <= hour or hour < 8:
        sessions.append("Tokyo")
    if 7 <= hour < 16:
        sessions.append("London")
    if 12 <= hour < 21:
        sessions.append("New York")
    
    # Determine overlap
    overlap = None
    if "London" in sessions and "New York" in sessions:
        overlap = "London/NY"
    elif "Tokyo" in sessions and "London" in sessions:
        overlap = "Tokyo/London"
    elif "Sydney" in sessions and "Tokyo" in sessions:
        overlap = "Sydney/Tokyo"
    
    primary_session = overlap if overlap else (sessions[0] if sessions else "Off-Hours")
    
    return {
        "primary_session": primary_session,
        "active_sessions": sessions,
        "overlap": overlap,
        "display_name": primary_session,
        "utc_hour": hour,
        "characteristics": {
            "high_liquidity": overlap is not None,
            "expected_spread": "tight" if overlap else "normal",
            "volatility": "high" if overlap == "London/NY" else "moderate" if overlap else "low",
        }
    }


@app.get("/research")
async def research_dashboard():
    """Serve the research-grade dashboard."""
    research_file = FRONTEND_DIR / "research_dashboard.html"
    if research_file.exists():
        return FileResponse(str(research_file))
    return {"error": "Research dashboard not found"}


@app.get("/dashboard")
async def unified_dashboard():
    """Serve the unified dashboard (v2.0)."""
    dashboard_file = FRONTEND_DIR / "unified_dashboard.html"
    if dashboard_file.exists():
        return FileResponse(str(dashboard_file))
    return {"error": "Unified dashboard not found"}


@app.get("/overview")
async def market_overview_dashboard():
    """Serve the institutional market overview dashboard."""
    overview_file = FRONTEND_DIR / "market_overview.html"
    if overview_file.exists():
        return FileResponse(str(overview_file))
    return {"error": "Market overview dashboard not found"}


@app.get("/sources/{symbol}/comparison")
async def get_source_comparison(symbol: str):
    """
    Get price comparison across sources for a symbol.
    
    Shows current prices from each source and the differences.
    
    Args:
        symbol: Currency pair symbol
    """
    symbol = symbol.upper()
    
    if symbol not in DEFAULT_SYMBOLS:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not available")
    
    comparison = ws_manager.get_source_comparison(symbol)
    if not comparison:
        return {
            "symbol": symbol,
            "error": "Insufficient data for comparison",
        }
    
    return comparison


# ============================================================================
# V2.0 STATE & EXECUTION ENDPOINTS
# ============================================================================

@app.get("/v2/state")
async def get_full_state():
    """
    Get full system state from StateStore.
    
    Returns comprehensive state including:
    - Symbol states (sources, batches, arbitrage)
    - Session information
    - Metrics and rankings
    """
    if not state_store:
        return {"error": "StateStore not initialized"}
    
    state = state_store.get_full_state()
    
    # Add state machine states
    if arbitrage_state_machine:
        state["state_machine"] = arbitrage_state_machine.get_all_states()
    
    # Add metrics rankings
    if time_weighted_metrics:
        state["opportunity_rankings"] = time_weighted_metrics.get_opportunity_rankings(limit=10)
    
    return state


@app.get("/v2/state/{symbol}")
async def get_symbol_state(symbol: str):
    """Get state for a specific symbol."""
    symbol = symbol.upper()
    
    if not state_store:
        return {"error": "StateStore not initialized"}
    
    state = state_store.get_symbol_state(symbol)
    if not state:
        return {"symbol": symbol, "error": "No state available"}
    
    result = state.to_dict()
    
    # Add state machine state
    if arbitrage_state_machine:
        sm_state = arbitrage_state_machine.get_state(symbol)
        result["state_machine"] = sm_state
    
    # Add metrics
    if time_weighted_metrics:
        metrics = time_weighted_metrics.get_metrics(symbol)
        if metrics:
            result["metrics"] = metrics.to_dict()
    
    return result


@app.get("/v2/execution/stats")
async def get_execution_stats():
    """Get execution engine statistics."""
    if not execution_engine:
        return {"error": "ExecutionEngine not initialized"}
    
    return {
        "stats": execution_engine.get_stats(),
        "config": execution_engine.get_config(),
    }


# ============================================================================
# CONTROL STATE ENDPOINTS - Centralized Configuration Management
# ============================================================================

@app.get("/control/state")
async def get_current_control_state():
    """
    Get the current centralized control state.
    
    Returns all runtime configuration that affects detection, filtering,
    and display of arbitrage opportunities. Components consume this state
    for runtime behavior.
    
    Returns:
        Full ControlState with:
        - active_symbols: List of symbols being monitored
        - detection: Arbitrage detection thresholds
        - persistence: Opportunity persistence thresholds  
        - execution: Execution feasibility filter settings
        - session: Session-based filter settings
        - display: UI display preferences
        - version: Config version for cache invalidation
        - last_updated_ts: Timestamp of last update
    """
    manager = get_control_state_manager()
    return {
        "state": manager.get_state_dict(),
        "status": "active",
    }


@app.post("/control/update")
async def update_control_state(updates: dict):
    """
    Update the centralized control state.
    
    Accepts partial updates - only include the sections/fields you want to change.
    All updates are validated and atomic. Observers are notified of changes.
    
    Args:
        updates: Dictionary with sections to update. Example:
            {
                "detection": {"min_profit_pips": 1.5},
                "persistence": {"ephemeral_max_ms": 100},
                "execution": {"enabled": true, "viable_threshold": 75},
                "display": {"show_ephemeral": false}
            }
    
    Returns:
        Dictionary of actual changes made and new version
    """
    manager = get_control_state_manager()
    
    try:
        changes = manager.update(updates, updated_by="api")
        new_state = manager.get_state_dict()
        
        return {
            "status": "updated",
            "changes": changes,
            "new_version": new_state["version"],
            "timestamp": new_state["last_updated_ts"],
        }
    except ValueError as e:
        return {"error": str(e), "status": "validation_failed"}
    except Exception as e:
        logger.error(f"Control state update error: {e}")
        return {"error": "Internal error", "status": "failed"}


@app.post("/control/reset")
async def reset_control_state():
    """
    Reset control state to defaults.
    
    Use this to restore all detection, persistence, execution, and display
    settings to their default values.
    
    Returns:
        Confirmation of reset with new version
    """
    manager = get_control_state_manager()
    changes = manager.reset_to_defaults(updated_by="api")
    new_state = manager.get_state_dict()
    
    return {
        "status": "reset",
        "new_version": new_state["version"],
        "message": "Control state reset to defaults",
    }


@app.get("/control/history")
async def get_control_state_history(limit: int = 20):
    """
    Get recent control state change history.
    
    Useful for auditing configuration changes and debugging.
    
    Args:
        limit: Maximum number of history entries to return
    
    Returns:
        List of recent changes with timestamps and what changed
    """
    manager = get_control_state_manager()
    history = manager.get_change_history(limit=limit)
    
    return {
        "history": history,
        "count": len(history),
    }


@app.get("/control/thresholds")
async def get_detection_thresholds():
    """
    Get just the detection and persistence thresholds.
    
    Convenience endpoint for components that only need threshold values.
    """
    state = get_control_state()
    return {
        "detection": state.detection.to_dict(),
        "persistence": state.persistence.to_dict(),
    }


@app.get("/v2/execution/history")
async def get_execution_history(limit: int = 50):
    """Get execution history."""
    if not execution_engine:
        return {"error": "ExecutionEngine not initialized"}
    
    return {
        "executions": execution_engine.get_execution_history(limit=limit),
        "audit_log": execution_engine.get_audit_log(limit=limit),
    }


@app.get("/v2/execution/positions")
async def get_positions():
    """Get current positions from broker."""
    if not execution_engine:
        return {"error": "ExecutionEngine not initialized"}
    
    return {
        "positions": await execution_engine.get_positions(),
        "account": await execution_engine.get_account_info(),
    }


@app.post("/v2/execution/pause")
async def pause_execution():
    """Pause the execution engine."""
    if not execution_engine:
        return {"error": "ExecutionEngine not initialized"}
    
    execution_engine.pause()
    return {"status": "paused", "state": execution_engine.state.value}


@app.post("/v2/execution/resume")
async def resume_execution():
    """Resume the execution engine."""
    if not execution_engine:
        return {"error": "ExecutionEngine not initialized"}
    
    execution_engine.resume()
    return {"status": "resumed", "state": execution_engine.state.value}


@app.get("/v2/context")
async def get_context_analysis():
    """Get current semantic context analysis."""
    if not semantic_context_engine:
        return {"error": "SemanticContextEngine not initialized"}
    
    # Get current session
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    hour = now.hour
    
    if 7 <= hour < 16:
        session = SessionContext.LONDON
    elif 12 <= hour < 21:
        session = SessionContext.NEW_YORK
    elif 23 <= hour or hour < 8:
        session = SessionContext.TOKYO
    elif 21 <= hour or hour < 6:
        session = SessionContext.SYDNEY
    else:
        session = SessionContext.OFF_HOURS
    
    # Use appropriate symbol based on mode
    analysis_symbol = DEFAULT_SYMBOLS[0] if DEFAULT_SYMBOLS else RESEARCH_SYMBOL
    
    # Perform analysis
    context_input = ContextInput(
        symbol=analysis_symbol,
        session=session,
        volatility_samples=[],  # Would be populated from state store
        spread_samples=[],
        text_signals=[],
    )
    
    result = semantic_context_engine.analyze(context_input)
    
    return {
        "result": result.to_dict(),
        "engine_stats": semantic_context_engine.get_stats(),
        "mode": current_data_mode().value,
        "symbol": analysis_symbol,
    }


@app.get("/v2/context/config")
async def get_context_config():
    """Get semantic context engine configuration."""
    if not semantic_context_engine:
        return {"error": "SemanticContextEngine not initialized"}
    
    return semantic_context_engine.get_config()


@app.get("/v2/metrics")
async def get_all_metrics():
    """Get time-weighted metrics for all symbols."""
    if not time_weighted_metrics:
        return {"error": "TimeWeightedMetrics not initialized"}
    
    return {
        "rankings": time_weighted_metrics.get_opportunity_rankings(limit=20),
        "symbols": {
            symbol: time_weighted_metrics.get_metrics(symbol).to_dict()
            if time_weighted_metrics.get_metrics(symbol) else None
            for symbol in DEFAULT_SYMBOLS
        }
    }


@app.get("/v2/metrics/{symbol}")
async def get_symbol_metrics(symbol: str):
    """Get time-weighted metrics for a specific symbol."""
    symbol = symbol.upper()
    
    if not time_weighted_metrics:
        return {"error": "TimeWeightedMetrics not initialized"}
    
    metrics = time_weighted_metrics.get_metrics(symbol)
    if not metrics:
        return {"symbol": symbol, "error": "No metrics available"}
    
    return metrics.to_dict()


# ============================================================================
# ANALYTICS ENDPOINTS — Experimental Research Output
# ============================================================================

@app.get("/analytics/summary")
async def get_analytics_summary():
    """
    Get experimental analytics summary.
    
    Returns aggregate research metrics including:
    - Total opportunities detected
    - Average opportunity duration
    - Persistence class distribution (% ephemeral vs flickering vs persistent)
    - Session-wise opportunity counts and average spreads
    - System uptime
    """
    if not metrics_collector:
        return {"error": "MetricsCollector not initialized"}
    
    summary = metrics_collector.get_summary()
    
    # Enrich with engine stats if available
    if multi_source_streamer:
        summary["engine_stats"] = multi_source_streamer.get_stats()
    
    return summary


@app.post("/analytics/reset")
async def reset_analytics():
    """
    Reset analytics metrics for a new research session.
    
    Clears all accumulated opportunity counts, session metrics,
    and persistence distributions. Does not affect the data pipeline.
    """
    if not metrics_collector:
        return {"error": "MetricsCollector not initialized"}
    
    metrics_collector.reset()
    return {"status": "reset", "message": "Analytics metrics cleared"}

# ============================================================================
# SEMANTIC INTELLIGENCE ENDPOINTS
# ============================================================================

def _get_current_session_context():
    """Helper to determine current SessionContext from UTC hour."""
    from datetime import datetime, timezone
    hour = datetime.now(timezone.utc).hour

    if 0 <= hour < 7:
        return SessionContext.TOKYO
    elif 7 <= hour < 12:
        return SessionContext.LONDON
    elif 12 <= hour < 16:
        # London/NY overlap — use London for semantic
        return SessionContext.LONDON
    elif 16 <= hour < 21:
        return SessionContext.NEW_YORK
    else:
        return SessionContext.SYDNEY


def _run_semantic_analysis(symbol: str):
    """Run semantic analysis for a symbol, returns dict."""
    if not semantic_context_engine:
        return {"error": "SemanticContextEngine not initialized"}

    session = _get_current_session_context()

    context_input = ContextInput(
        symbol=symbol,
        session=session,
        volatility_samples=[],
        spread_samples=[],
        text_signals=[],
    )

    result = semantic_context_engine.analyze(context_input)
    result_dict = result.to_dict()

    # Derive human-readable market regime and session bias
    risk = result.risk_score
    if risk < 0.3:
        market_regime = "low_risk"
        risk_label = "Low"
    elif risk < 0.6:
        market_regime = "moderate_risk"
        risk_label = "Moderate"
    else:
        market_regime = "high_risk"
        risk_label = "High"

    session_bias = session.value if hasattr(session, 'value') else str(session)

    return {
        "symbol": symbol,
        "market_regime": market_regime,
        "session_bias": session_bias,
        "risk_level": risk_label,
        "risk_score": result_dict["risk_score"],
        "confidence_adjustment": result_dict["confidence_adjustment"],
        "confidence_adjustment_pct": round(result_dict["confidence_adjustment"] * 100, 1),
        "volatility_regime": result_dict["volatility_regime"],
        "spread_regime": result_dict["spread_regime"],
        "explanation": result_dict["reasoning"],
        "components": {
            "session_risk": result_dict["session_risk"],
            "volatility_risk": result_dict["volatility_risk"],
            "spread_risk": result_dict["spread_risk"],
            "sentiment_risk": result_dict["sentiment_risk"],
        },
        "computed_at": result_dict["computed_at"],
    }


@app.get("/semantic/{symbol}")
async def get_semantic_analysis(symbol: str):
    """
    Get semantic intelligence analysis for a symbol.

    Returns market regime, session bias, risk level, confidence adjustment,
    and AI explanation for the current market context.

    Args:
        symbol: Currency pair (e.g., "USDINR")
    """
    symbol = symbol.upper()
    if symbol not in DEFAULT_SYMBOLS:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"Symbol {symbol} not available")

    return _run_semantic_analysis(symbol)


@app.websocket("/ws/semantic/{symbol}")
async def websocket_semantic(websocket: WebSocket, symbol: str):
    """
    WebSocket endpoint for real-time semantic intelligence streaming.

    Streams market regime, risk level, confidence adjustments, and
    AI explanations every 2 seconds.

    Example: ws://localhost:8000/ws/semantic/USDINR
    """
    symbol = symbol.upper()
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return

    await websocket.accept()
    channel = f"semantic:{symbol}"

    try:
        ws_manager.connections[channel].add(websocket)
        logger.info(f"Semantic client connected for {symbol}")

        while True:
            try:
                # Run analysis
                analysis = _run_semantic_analysis(symbol)
                analysis["type"] = "semantic_update"

                await websocket.send_json(analysis)

                # Wait 2 seconds before the next evaluation
                await asyncio.sleep(2.0)

            except WebSocketDisconnect:
                break
            except Exception as e:
                logger.warning(f"Semantic WS error for {symbol}: {e}")
                break

    except WebSocketDisconnect:
        logger.info(f"Semantic client disconnected for {symbol}")
    finally:
        ws_manager.disconnect(websocket, channel)


# ============================================================================
# ARBITRAGE WEBSOCKET ENDPOINTS
# ============================================================================

@app.websocket("/ws/arbitrage")
async def websocket_arbitrage_all(websocket: WebSocket):
    """
    WebSocket endpoint for all arbitrage opportunities.
    
    Example: ws://localhost:8000/ws/arbitrage
    
    Streams all detected arbitrage opportunities in real-time.
    """
    if not ENABLE_ARBITRAGE_DETECTION:
        await websocket.close(code=1008, reason="Arbitrage detection not enabled")
        return
    
    await websocket_arbitrage_endpoint(websocket, symbol=None)


@app.websocket("/ws/arbitrage/{symbol}")
async def websocket_arbitrage_symbol(websocket: WebSocket, symbol: str):
    """
    WebSocket endpoint for symbol-specific arbitrage opportunities.
    
    Example: ws://localhost:8000/ws/arbitrage/EURUSD
    
    Streams arbitrage opportunities for a specific symbol.
    """
    if not ENABLE_ARBITRAGE_DETECTION:
        await websocket.close(code=1008, reason="Arbitrage detection not enabled")
        return
    
    symbol = symbol.upper()
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return
    
    await websocket_arbitrage_endpoint(websocket, symbol=symbol)


@app.websocket("/ws/sources/{symbol}")
async def websocket_sources(websocket: WebSocket, symbol: str):
    """
    WebSocket endpoint for source price comparison streaming.
    
    Example: ws://localhost:8000/ws/sources/EURUSD
    
    Streams real-time price comparisons across data sources.
    """
    if not ENABLE_ARBITRAGE_DETECTION:
        await websocket.close(code=1008, reason="Arbitrage detection not enabled")
        return
    
    symbol = symbol.upper()
    if symbol not in DEFAULT_SYMBOLS:
        await websocket.close(code=1008, reason=f"Symbol {symbol} not available")
        return
    
    await websocket_sources_endpoint(websocket, symbol)


@app.websocket("/ws/ui")
async def websocket_ui(websocket: WebSocket):
    """Retail dashboard stream: venue ticks only, compact ({s, v, b, a, t}), plus a heartbeat.

    /ws/dashboard also carries order books, stats and state updates that the retail screens do not
    use (about half its messages), so the retail app listens here instead.
    """
    await websocket.accept()
    channel = "ui:ticks"
    ws_manager.connections[channel].add(websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
            except asyncio.TimeoutError:
                await websocket.send_text('{"type":"heartbeat"}')
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(websocket, channel)


@app.websocket("/ws/dashboard")
async def websocket_dashboard(websocket: WebSocket):
    """
    WebSocket endpoint for the unified dashboard.
    
    Streams comprehensive state updates including:
    - Tick data from all sources
    - Arbitrage opportunities with state machine status
    - Execution events
    - Context risk updates
    """
    await websocket.accept()
    channel = "dashboard:unified"
    
    try:
        ws_manager.connections[channel].add(websocket)
        logger.info(f"Dashboard client connected to {channel}")
        
        # Send initial state
        initial_state = {
            "type": "state_update",
            "states": {},
        }
        if arbitrage_state_machine:
            initial_state["states"] = arbitrage_state_machine.get_all_states()
        if state_store:
            initial_state["store"] = state_store.get_full_state()
        await websocket.send_json(initial_state)
        
        # Keep connection alive and handle client messages
        while True:
            try:
                message = await asyncio.wait_for(
                    websocket.receive_text(), 
                    timeout=30.0
                )
                
                # Handle client commands
                import json
                try:
                    data = json.loads(message)
                    msg_type = data.get("type")
                    
                    if msg_type == "update_settings":
                        # Update execution/state machine settings
                        settings = data.get("settings", {})
                        if execution_engine:
                            execution_engine.update_config(**settings)
                        await websocket.send_json({
                            "type": "settings_updated",
                            "settings": settings
                        })
                    
                    elif msg_type == "start_execution":
                        if execution_engine:
                            execution_engine.resume()
                            await websocket.send_json({
                                "type": "execution_status",
                                "state": execution_engine.state.value
                            })
                    
                    elif msg_type == "stop_execution":
                        if execution_engine:
                            execution_engine.pause()
                            await websocket.send_json({
                                "type": "execution_status",
                                "state": execution_engine.state.value
                            })
                    
                    elif msg_type == "ping":
                        await websocket.send_json({"type": "pong"})
                        
                except json.JSONDecodeError:
                    pass
                    
            except asyncio.TimeoutError:
                # Send heartbeat
                await websocket.send_json({"type": "heartbeat"})
                
    except WebSocketDisconnect:
        logger.info(f"Dashboard client disconnected from {channel}")
    finally:
        ws_manager.disconnect(websocket, channel)


if __name__ == "__main__":
    import os
    import sys

    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.server.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--log-level",
            "info",
        ],
    )
