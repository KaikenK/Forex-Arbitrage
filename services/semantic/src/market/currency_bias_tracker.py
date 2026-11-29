"""Live per-currency market bias for /v1/currency-index (behind SEMANTIC_CURRENCY_BIAS).

The formula is `currency_bias_core.py`, a byte-identical copy of the research module that
the pre-registered H6 test uses (RESEARCH_TRACKER §6, 2026-10-25), so the service and the
paper compute the same signal. This class only keeps the rolling state the formula needs:

  per currency  the scored headlines of the last 7 days (24 h enter the signal, 7 days are
                the novelty context), their embeddings, and the history of the currency's
                own B values (for the strength z-score);
  per pair      the reaction model's recent magnitudes (for the separate event-risk block).

Every analysed article is observed once, after the analysis, with the sentiment score the
analyzer already computed (no second FinBERT pass).

Provisional live settings. H6 leaves some clauses open until a §6 decision; the service
must still answer, so it uses the values in PROVISIONAL_SETTINGS and reports them in every
payload under "provisional_settings". They are engineering defaults for the live demo, not
research decisions, and the H6 scripts refuse to run on them.

Live input gaps (reported in every payload, never faked):
  - No consensus forecasts reach the service, so the event component E is unavailable
    unless a caller sends `metadata.release_currency` + `metadata.oriented_surprise`
    (sign-oriented, Option A sigma). Without it the currency bias is the news component alone.
  - Release proximity comes from the live economic calendar (`economic_calendar.py`) when
    one is attached: `release_proximity` is non-null only while a high-impact, time-known
    release of either pair currency is within the risk window. That calendar has forecasts
    but no actuals, so it cannot supply the event component either. Without a calendar the
    event-risk block reports `release_proximity: null` and `calendar: "unavailable"`.
  - Novelty uses the service's embedder: the sentence-transformer when enabled (as in the
    research), otherwise the hashing embedder, which is a weaker similarity measure.
  - The horizon is "none established" until run_h6's horizon-output file exists.
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from . import currency_bias_core as core

NOVELTY_LOOKBACK_HOURS = 168.0          # semantic/novelty.py: 7 days, top 5, min context 3
NOVELTY_TOP_K = 5
NOVELTY_MIN_CONTEXT = 3
MAX_HISTORY_VALUES = 5000
RISK_LOOKBACK_MINUTES = 60.0
# The pair's "normal" expected move: the mean over 7 days. Only ~8-10 fresh, relevant headlines
# per pair per day reach the service (cloud log, 21-26 Nov 2026), so a 24 h window never held
# the 20 inputs a stable mean needs. The inputs persist (`risk_file`), so a restart keeps them.
RISK_BASELINE_HOURS = 168.0
RISK_BASELINE_MIN_ITEMS = 20            # fewer scored items -> baseline warming up, no ratio
# A story published this long before it reached us is old news: it still enters the news
# component at its publisher time, but not the event-risk inputs (restart and backlog bursts
# of hours-old RSS items used to read as a burst of fresh news).
RISK_INPUT_MAX_AGE_MINUTES = 120.0
RATIO_METHOD = "mean expected move per relevant headline: last 60 min / last 7 days"
LIVE_PAIRS: tuple[str, ...] = ("EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "USD/INR")

# Event-risk relevance only (the news component keeps the research tagger, currency_bias_core):
# a macro-data headline naming a country is about that country's currency. The research tagger
# needs FX context, so "Germany November flash manufacturing PMI 55.0 vs 54.0 expected" had no
# currency. Engineering default, not a research result.
MACRO_TERMS = re.compile(
    r"\b(cpi|ppi|pmi|pce|gdp|inflation|payrolls?|non-farm|nonfarm|jobless claims|unemployment|employment change|"
    r"retail sales|trade balance|trade deficit|trade surplus|current account|industrial production|"
    r"consumer confidence|consumer sentiment|business confidence|ifo|zew|tankan|housing starts|durable goods|"
    r"international transactions|rate decision|interest rates?|rate cut|rate hike|monetary policy)\b",
    re.IGNORECASE)
COUNTRY_CURRENCY: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern, flags), code) for pattern, flags, code in (
        (r"\bU\.?S\.?\b|\bUnited States\b|\bAmerican?\b", 0, "USD"),
        (r"\b(euro area|euro zone|germany|german|france|french|italy|italian|spain|spanish)\b", re.IGNORECASE, "EUR"),
        (r"\bU\.?K\.?\b|\b(britain|british|united kingdom)\b", re.IGNORECASE, "GBP"),
        (r"\b(japan|japanese|tokyo)\b", re.IGNORECASE, "JPY"),
        (r"\b(switzerland|swiss)\b", re.IGNORECASE, "CHF"),
        (r"\b(india|indian)\b", re.IGNORECASE, "INR"),
    ))


def macro_currencies(text: str) -> set[str]:
    """Currencies of the countries a macro-data headline names (empty if it names no indicator)."""
    if not MACRO_TERMS.search(text or ""):
        return set()
    return {code for pattern, code in COUNTRY_CURRENCY if pattern.search(text)}

PROVISIONAL_SETTINGS: dict[str, object] = {
    # Aligned 2026-10-25 with the logged H6 decisions (RESEARCH_TRACKER §6 C6-C9), so the
    # live signal is the one the paper tests; only the z-score must stay causal live.
    "novelty_missing": "drop_headline",
    "relevance_unmatched": "indirect",
    "event_window_hours": 24.0,
    "no_data_value": "z_zero",
    "zscore_scheme": "expanding_causal",
    "zscore_min_history": 30,
    "label_threshold_z": 0.5,
    "silent_currency": "strength 0 while a currency's B history is constant and it has no news",
    "pair_confidence": "bias-weighted mean of the two currencies' confidences",
}

LIVE_INPUT_GAPS: tuple[str, ...] = (
    "event component: no consensus-vs-actual surprise reaches the service (the calendar feed has "
    "forecasts but no actuals); E is used only when a caller sends metadata.release_currency and "
    "metadata.oriented_surprise",
    "event risk: no live economic calendar, so release proximity is unknown (null)",
    "novelty: service embedder (hashing unless the sentence-transformer is enabled)",
)
CALENDAR_GAP = "event risk: release proximity from the ForexFactory weekly calendar (current week only)"


@dataclass
class _CurrencyState:
    times: deque = field(default_factory=deque)
    polarities: deque = field(default_factory=deque)
    confidences: deque = field(default_factory=deque)
    novelties: deque = field(default_factory=deque)
    relevances: deque = field(default_factory=deque)
    vectors: deque = field(default_factory=deque)
    headlines: deque = field(default_factory=deque)
    release_times: deque = field(default_factory=deque)
    release_values: deque = field(default_factory=deque)
    b_history: deque = field(default_factory=lambda: deque(maxlen=MAX_HISTORY_VALUES))


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm > 0 else list(vector)


def rolling_novelty(prior, vector, *, top_k: int = NOVELTY_TOP_K,
                    min_context: int = NOVELTY_MIN_CONTEXT) -> float | None:
    """1 - mean similarity to the top_k closest strictly-prior stories (semantic/novelty.py).

    One matrix-vector product and a partial sort: the pure-Python dot products grew to ~34 ms per
    analysis with a week of stories."""
    if len(prior) < min_context:
        return None
    sims = np.asarray(prior, dtype=float) @ np.asarray(vector, dtype=float)
    k = min(top_k, sims.size)
    return float(1.0 - np.partition(sims, sims.size - k)[sims.size - k:].mean())


def headline_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def publisher_time(metadata: dict[str, str] | None) -> datetime | None:
    """The feed's own publication time from article metadata (ISO 8601), or None."""
    raw = (metadata or {}).get("publisher_time")
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


class _JsonlLog:
    """Append-only JSON-lines file, compacted when it holds over twice the live rows.

    IO errors are swallowed: persistence must never stop scoring."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.lines = 0

    def read(self) -> list[dict]:
        if self.path is None or not self.path.exists():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        self.lines = len(lines)
        rows = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def append(self, row: dict) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
            self.lines += 1
        except OSError:
            pass

    def needs_compaction(self, live_rows: int) -> bool:
        return self.path is not None and self.lines > 2 * live_rows + 1000

    def rewrite(self, rows: list[dict]) -> None:
        if self.path is None:
            return
        try:
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            tmp.replace(self.path)
            self.lines = len(rows)
        except OSError:
            pass


class CurrencyBiasTracker:
    def __init__(
        self,
        embed: Callable[[str], list[float]],
        *,
        horizon_file: Path | None = None,
        clock: Callable[[], datetime] | None = None,
        settings: dict[str, object] | None = None,
        embedder_name: str = "hashing",
        calendar=None,
        seen_file: Path | None = None,
        risk_file: Path | None = None,
    ) -> None:
        self._embed = embed
        self._calendar = calendar
        self._horizon_file = horizon_file
        self._clock = clock or (lambda: datetime.now(UTC))
        self._settings = {**PROVISIONAL_SETTINGS, **(settings or {})}
        self._embedder_name = embedder_name
        self._lock = threading.Lock()
        self._currencies = {c: _CurrencyState() for c in core.CURRENCIES}
        self._pair_risk: dict[str, deque] = {p: deque() for p in LIVE_PAIRS}
        self._pair_baseline: dict[str, deque] = {p: deque() for p in LIVE_PAIRS}
        # headline key -> earliest time we know for the story. Persisted to `seen_file`, so a
        # restart that re-sends old headlines files them at their first time, not as fresh news.
        self._seen: dict[str, float] = {}
        self._this_run: dict[str, float] = {}   # keys observed since this process started
        self._seen_log = _JsonlLog(seen_file)
        # Event-risk inputs, persisted to `risk_file` so the 7-day baseline survives restarts.
        self._risk_log = _JsonlLog(risk_file)
        self._load_persisted()

    # ------------------------------------------------------------ persistence
    def _load_persisted(self) -> None:
        now = self._clock().timestamp()
        seen_cutoff = now - NOVELTY_LOOKBACK_HOURS * 3600
        for row in self._seen_log.read():
            try:
                key, t = str(row["k"]), float(row["t"])
            except (KeyError, TypeError, ValueError):
                continue
            if t >= seen_cutoff and t < self._seen.get(key, math.inf):
                self._seen[key] = t
        if self._seen_log.needs_compaction(len(self._seen)):
            self._seen_log.rewrite(self._seen_rows())
        inputs = []
        for row in self._risk_log.read():
            try:
                pair, t, bps = str(row["p"]), float(row["t"]), float(row["b"])
            except (KeyError, TypeError, ValueError):
                continue
            if pair in self._pair_baseline and now - RISK_BASELINE_HOURS * 3600 <= t <= now:
                inputs.append((t, pair, bps))
        for t, pair, bps in sorted(inputs):
            self._pair_baseline[pair].append((t, bps))
            if now - t <= RISK_LOOKBACK_MINUTES * 60:
                self._pair_risk[pair].append((t, bps / 1e4, 0.0))
        if self._risk_log.needs_compaction(len(inputs)):
            self._risk_log.rewrite(self._risk_rows())

    def _seen_rows(self) -> list[dict]:
        return [{"k": k, "t": round(v, 3)} for k, v in self._seen.items()]

    def _risk_rows(self) -> list[dict]:
        return [{"p": pair, "t": round(t, 3), "b": round(bps, 4)}
                for pair, baseline in self._pair_baseline.items() for t, bps in baseline]

    # ------------------------------------------------------------ ingest
    def observe(self, *, headline: str, published_at: datetime | None, polarity: float, confidence: float,
                pair_scores: dict[str, dict[str, float]] | None = None,
                metadata: dict[str, str] | None = None) -> None:
        """File one analysed headline.

        `published_at` should be the publisher's own time (the observer hook passes the feed's
        `publisher_time` when there is one). Arrival is the tracker's clock at the call.
        """
        arrival = self._clock().timestamp()
        stamp = (published_at or self._clock())
        stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
        t = stamp.timestamp()
        t = min(t, arrival)                     # a publisher clock ahead of ours: file it as now
        text = str(headline or "")
        key = headline_key(text)
        with self._lock:
            # A headline seen within the novelty lookback is not a new story: a resent backlog
            # used to add every copy as news (with near-zero novelty) and as event-risk input.
            if key:
                first = self._seen.get(key)
                if first is not None and abs(t - first) > NOVELTY_LOOKBACK_HOURS * 3600:
                    first = None                # old enough to be a new story
                if first is not None:
                    if key in self._this_run:
                        return
                    t = min(t, first)           # re-sent after a restart: keep its first time
                else:
                    self._seen[key] = t
                    self._seen_log.append({"k": key, "t": round(t, 3)})
                self._this_run[key] = t
                if len(self._seen) > 20_000 or len(self._this_run) > 20_000:
                    cutoff = arrival - NOVELTY_LOOKBACK_HOURS * 3600
                    self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}
                    self._this_run = {k: v for k, v in self._this_run.items() if v >= cutoff}
                    self._seen_log.rewrite(self._seen_rows())
                elif self._seen_log.needs_compaction(len(self._seen)):
                    self._seen_log.rewrite(self._seen_rows())
        codes = [c for c in core.tag_currencies(text) if c in self._currencies]
        vector = np.asarray(_normalize(list(self._embed(text)))) if codes and text else None
        with self._lock:
            for code in codes:
                state = self._currencies[code]
                self._expire(state, t)
                prior = [v for ts, v in zip(state.times, state.vectors)
                         if t - NOVELTY_LOOKBACK_HOURS * 3600 <= ts < t]
                state.times.append(t)
                state.polarities.append(float(polarity))
                state.confidences.append(float(confidence))
                state.novelties.append(rolling_novelty(prior, vector))
                state.relevances.append(core.relevance(text, code))
                state.vectors.append(vector)
                state.headlines.append(text)
                self._resort(state)
            self._observe_release(metadata or {}, t)
            now = self._clock().timestamp()
            # Event-risk inputs: only fresh stories (published at most RISK_INPUT_MAX_AGE_MINUTES
            # before they reached us), and only for pairs the story is about: a pair containing a
            # currency tagged in the headline or named by a macro-data headline, or one the release
            # model scored for a matched release. The service gives every analysed headline a move
            # size for all five pairs, so without this any story raised every pair's risk.
            if arrival - t <= RISK_INPUT_MAX_AGE_MINUTES * 60:
                about = set(codes) | macro_currencies(text)
                release_currency = str((metadata or {}).get("release_currency") or "").upper()
                if release_currency:
                    about.add(release_currency)
                for pair, score in (pair_scores or {}).items():
                    if pair not in self._pair_risk:
                        continue
                    if not (about & set(pair.split("/"))) and str(score.get("basis") or "") != "release":
                        continue
                    magnitude = float(score.get("magnitude", 0.0))
                    self._pair_risk[pair].append((t, magnitude, float(score.get("confidence", 0.0))))
                    self._pair_baseline[pair].append((t, abs(magnitude) * 1e4))
                    self._risk_log.append({"p": pair, "t": round(t, 3), "b": round(abs(magnitude) * 1e4, 4)})
            for risk in self._pair_risk.values():
                while risk and risk[0][0] < now - RISK_LOOKBACK_MINUTES * 60:
                    risk.popleft()
            for baseline in self._pair_baseline.values():
                while baseline and baseline[0][0] < now - RISK_BASELINE_HOURS * 3600:
                    baseline.popleft()
            if self._risk_log.needs_compaction(sum(len(b) for b in self._pair_baseline.values())):
                self._risk_log.rewrite(self._risk_rows())
            for state in self._currencies.values():
                while state.release_times and state.release_times[0] < now - NOVELTY_LOOKBACK_HOURS * 3600:
                    state.release_times.popleft()
                    state.release_values.popleft()
            for state in self._currencies.values():
                value = self._news(state, now).value
                state.b_history.append(0.0 if value is None and self._settings["no_data_value"] == "raw_zero" else value)

    def _observe_release(self, metadata: dict[str, str], t: float) -> None:
        currency = str(metadata.get("release_currency") or "").upper()
        if currency not in self._currencies or metadata.get("oriented_surprise") in (None, ""):
            return
        try:
            value = max(-5.0, min(5.0, float(metadata["oriented_surprise"])))
        except (TypeError, ValueError):
            return
        state = self._currencies[currency]
        state.release_times.append(t)
        state.release_values.append(value)

    def _expire(self, state: _CurrencyState, t: float) -> None:
        cutoff = t - NOVELTY_LOOKBACK_HOURS * 3600
        while state.times and state.times[0] < cutoff:
            for name in ("times", "polarities", "confidences", "novelties", "relevances", "vectors", "headlines"):
                getattr(state, name).popleft()

    @staticmethod
    def _resort(state: _CurrencyState) -> None:
        """Keep arrays time-sorted (feeds can deliver out of order)."""
        if len(state.times) < 2 or state.times[-2] <= state.times[-1]:
            return
        rows = sorted(zip(state.times, state.polarities, state.confidences, state.novelties,
                          state.relevances, state.vectors, state.headlines), key=lambda r: r[0])
        for index, name in enumerate(("times", "polarities", "confidences", "novelties", "relevances", "vectors", "headlines")):
            setattr(state, name, deque(r[index] for r in rows))

    # ------------------------------------------------------------ snapshot
    def _news(self, state: _CurrencyState, as_of: float) -> core.NewsComponent:
        return core.news_component(
            list(state.times), list(state.polarities), list(state.confidences), list(state.novelties),
            list(state.relevances), as_of, novelty_missing=str(self._settings["novelty_missing"]),
            relevance_unmatched=str(self._settings["relevance_unmatched"]))

    def _strength(self, value: float | None, history: deque) -> float | None:
        values = [v for v in history if v is not None]
        if len(values) < int(self._settings["zscore_min_history"]):
            return None
        if value is None and self._settings["no_data_value"] == "z_zero":
            return 0.0      # H6 C7: no news in the window = neutral standardized component
        mean = sum(values) / len(values)
        var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
        raw = 0.0 if value is None and self._settings["no_data_value"] == "raw_zero" else value
        if var <= 0.0 and raw is not None and raw == mean:
            return 0.0      # silent currency: constant history and no news now -> neutral
        return core.standardize(raw, mean, math.sqrt(var))

    def horizon(self) -> dict[str, object]:
        if self._horizon_file is not None and self._horizon_file.exists():
            try:
                data = json.loads(self._horizon_file.read_text(encoding="utf-8"))
                return {"horizon_minutes": data.get("horizon_minutes"), "label": data.get("label"),
                        "source": str(self._horizon_file.name)}
            except (OSError, json.JSONDecodeError):
                pass
        return {"horizon_minutes": None, "label": "none established", "source": None}

    def snapshot(self, query: dict[str, str] | None = None) -> dict[str, object]:
        now = self._clock()
        as_of = now.timestamp()
        threshold = float(self._settings["label_threshold_z"])
        currencies: dict[str, dict[str, object]] = {}
        with self._lock:
            for code, state in self._currencies.items():
                comp = self._news(state, as_of)
                news_z = self._strength(comp.value, state.b_history)
                event = core.event_component(list(state.release_times), list(state.release_values), as_of,
                                             window_hours=float(self._settings["event_window_hours"]))
                # E's own standardization would need a live surprise history; with the live
                # gap above it is reported raw and not added, so bias = news z alone.
                bias = news_z
                currencies[code] = {
                    "bias": bias, "strength": bias, "label": core.bias_label(bias, threshold=threshold),
                    "confidence": round(core.signal_confidence(comp), 4),
                    "news_component": comp.value, "event_component_raw": event,
                    "event_component_used": False,
                    "headline_count": comp.n_headlines, "effective_n": round(comp.effective_n, 3),
                    "agreement": round(comp.agreement, 4),
                    "newest_age_hours": comp.newest_age_hours,
                    "status": "warming_up" if news_z is None and comp.value is not None else
                              ("no_news" if comp.value is None else "live"),
                    "top_headlines": [list(state.headlines)[i] for i in comp.contributors],
                }
            pairs = {pair: self._pair(pair, currencies, as_of, threshold) for pair in LIVE_PAIRS}
        gaps = list(LIVE_INPUT_GAPS)
        if self._calendar is not None:
            gaps[1] = CALENDAR_GAP
        return {
            "as_of": now.isoformat(), "enabled": True,
            "method": "H6 locked formula (currency_bias_core), live state",
            "currencies": currencies, "pairs": pairs, "market_component": None,
            "horizon": self.horizon(), "provisional_settings": dict(self._settings),
            "embedder": self._embedder_name, "live_input_gaps": gaps,
            "calendar": None if self._calendar is None else self._calendar.status(),
            "query": dict(query or {}),
        }

    def hooks(self) -> tuple[Callable, Callable]:
        """(sentiment_tap, analysis_observer) for build_runtime_service."""
        from collections import OrderedDict

        last: OrderedDict[str, tuple[float, float]] = OrderedDict()

        def tap(event_id: str, inference) -> None:
            last[event_id] = (float(inference.score), float(inference.confidence))
            while len(last) > 256:
                last.popitem(last=False)

        def observer(article, analysis) -> None:
            polarity, confidence = last.pop(analysis.event_id, (analysis.sentiment_score, analysis.confidence))
            # The backend sends its receipt time as `published_at` (the release matcher and the
            # stale-article flag expect that); the publisher's own time travels in metadata.
            published = publisher_time(article.metadata) or article.published_at
            self.observe(headline=article.headline or article.article_text, published_at=published,
                         polarity=polarity, confidence=confidence, pair_scores=analysis.pair_scores,
                         metadata=article.metadata)

        return tap, observer

    def _pair(self, pair: str, currencies: dict, as_of: float, threshold: float) -> dict[str, object]:
        base, _, quote = pair.partition("/")
        b, q = currencies[base], currencies[quote]
        relative = core.pair_bias(b["bias"], q["bias"])
        weights = [abs(b["bias"] or 0.0), abs(q["bias"] or 0.0)]
        confidence = ((weights[0] * b["confidence"] + weights[1] * q["confidence"]) / sum(weights)
                      if sum(weights) > 0 else 0.0)
        recent = [(t, m, c) for t, m, c in self._pair_risk[pair] if as_of - t <= RISK_LOOKBACK_MINUTES * 60]
        # Shown to people: the largest still-decaying expected move of the last hour.
        expected_bps = max((abs(m) * 1e4 * core.decay((as_of - t) / 3600.0) for t, m, _ in recent), default=0.0)
        # The ratio compares like with like: the mean move per relevant headline in the last hour
        # against the same mean over 7 days. It used to divide the hour's LARGEST move by the 24 h
        # MEDIAN, which sits well above 1 whenever an hour holds several headlines, so the penalty
        # was on for most opportunities and ranked them almost exactly as without it.
        recent_bps = [abs(m) * 1e4 for _, m, _ in recent]
        normal = [bps for t, bps in self._pair_baseline[pair] if as_of - t <= RISK_BASELINE_HOURS * 3600]
        baseline = sum(normal) / len(normal) if len(normal) >= RISK_BASELINE_MIN_ITEMS else None
        recent_mean = sum(recent_bps) / len(recent_bps) if recent_bps else 0.0
        ratio = round(recent_mean / baseline, 4) if baseline else None
        event_risk: dict[str, object] = {"expected_move_bps": round(expected_bps, 3),
                                         "recent_mean_move_bps": round(recent_mean, 3),
                                         "baseline_move_bps": None if baseline is None else round(baseline, 3),
                                         "baseline_items": len(normal), "risk_ratio": ratio,
                                         "ratio_method": RATIO_METHOD,
                                         "recent_scored_items": len(recent),
                                         "lookback_minutes": RISK_LOOKBACK_MINUTES,
                                         "max_input_age_minutes": RISK_INPUT_MAX_AGE_MINUTES,
                                         "release_proximity": None, "calendar": "unavailable"}
        if self._calendar is not None:
            proximity = self._calendar.proximity((base, quote))
            # Non-null only inside the risk window; the backend adds its release penalty
            # whenever this is non-null, so a release days away must not set it.
            event_risk["release_proximity"] = proximity["in_window"]
            event_risk["next_release"] = {"minutes": proximity["minutes_to_next"], "event": proximity["next_event"]}
            event_risk["last_release"] = {"minutes_ago": proximity["minutes_since_last"], "event": proximity["last_event"]}
            event_risk["release_window_minutes"] = proximity["window_minutes"]
            event_risk["calendar"] = self._calendar.status()["state"]
        return {
            "relative_bias": relative, "label": core.bias_label(relative, threshold=threshold),
            "confidence": round(confidence, 4),
            "components": {"base": base, "base_bias": b["bias"], "quote": quote, "quote_bias": q["bias"]},
            "event_risk": event_risk,
        }
