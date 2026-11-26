# Retail dashboard: 30-minute live performance watch (26 Nov 2026)

**Setup**
- **Window:** 13:29–13:59 UTC on 26 Nov 2026, live Kraken + TrueFX prices for EUR/USD, GBP/USD, USD/JPY and USD/CHF. US Thanksgiving, so news was light.
- **Processes:**
  - backend :8000, `retail-ui` branch, writing only under `C:\Users\xyreo\arbex\retail`;
  - news service :9000, unchanged code;
  - production dashboard :3002 (`next start`).
- **Monitor:** `tools/perf_monitor.py` (read-only, no POST), sampling every 10 s; raw data is in `C:\Users\xyreo\arbex\retail\perf_report.json`.
- **Browser checks:** done in the built-in browser with the Performance API.

## Where the time goes (a price change reaching the user)

| Step | p50 | p95 | Notes |
|---|---|---|---|
| Venue quote age when the backend compares venues | 948 ms | 1,579 ms | 1 Hz polling plus the venue HTTP round trip |
| Venue HTTP poll (one round, all legs) | 375 ms | 503 ms | max 1,249 ms; 1,270 polls, 1 error |
| Tick timestamp to arrival in a WebSocket client | 251 ms | 327 ms | 10,207 ticks, 5.7 per second |
| Opportunity detected to arrival in a client | **3.5 ms** | 8.1 ms | 525 live opportunities |
| Dashboard data on screen after opening the page | ~60–75 ms | — | first contentful paint 52 ms, TTFB 4 ms |
| Switching screens | **6 ms** | 12 ms | 14 switches; no reload, one WebSocket throughout |

**Conclusion:** everything after the venue poll adds well under a third of a second, and the app itself adds milliseconds. The remaining latency is almost entirely how often, and how slowly, the venues are polled.

## API and page timings (client round trip, ms, 180 samples each)

| Route | p50 | p95 | max | server p50 |
|---|---|---|---|---|
| /ui/snapshot | 7.3 | 15.6 | 54.3 | 0.65 |
| /ui/opportunities (incremental) | 4.0 | 9.5 | 12.8 | 0.16 |
| /ui/news | 22.0 | 48.9 | 62.3 | 13.9 |
| /ui/bars | 4.8 | 11.1 | 14.4 | 0.96 |
| /ui/prices | 4.5 | 9.5 | 12.3 | 0.27 |
| /ui/calendar (60 s cache) | 3.9 | 29.4 | 37.9 | 0.0 |
| /live/status | 7.4 | 15.3 | 17.7 | — |
| /sentiment/metrics (proxied to :9000) | 23.2 | 32.0 | 35.8 | — |
| pages /, /opportunities, /news, /status | 4.3–6.3 | 9.7–14.6 | — | — |

**Reliability:** no request errors and no WebSocket reconnects in 30 minutes.

**Load:**
- **Backend:** about 0.1% of the 24-core machine; 222 MB.
- **News service:** about 0.01%, spikes to 0.4% while scoring; 862 MB, mostly FinBERT.
- **Dashboard server:** about 0%; 99 MB.
- **Browser tab:** 7 → 9 MB JS heap over 9 minutes; 543 DOM nodes.
- **Download:** 182 KB of JS (compressed) and 83 KB of CSS.

**News model, per headline (161 headlines):**
- sentiment (FinBERT): 62 ms p50, 103 ms p95;
- reaction: 14 ms;
- total: 75 ms p50, 117 ms p95;
- event-loop lag: 13 ms.

## Findings, ranked by impact

1. **Data freshness is set by venue polling** *(needs a decision)*.
   - **Evidence:** quotes are about 1 s old at the median and 1.6 s at p95. Venues are polled once a second and each poll round takes about 375 ms.
   - **Options:**
     - poll at 2–4 Hz where the venue's rate limits allow;
     - switch Kraken to its streaming WebSocket API, which would bring Kraken quotes to well under 200 ms.
   - **Caveat:** this changes the character of recorded data, so it needs a protocol-log entry before it reaches the cloud recorder.
2. **"How long a gap lasted" is always 0** *(display and ranking only; small fix, your call)*.
   - **Evidence:** repeated detections of the same route arrive about 1.3–1.6 s apart, one per poll. The persistence tracker's `gap_tolerance_ms` is 500 ms (`backend/core/arbitrage/opportunity_tracker.py:128`), so each repeat starts a new opportunity: 544 of 544 gaps "lasted" 0 ms, and every persistence class is "ephemeral".
   - **Fix:** a tolerance of about 2.5× the poll interval, around 3,000 ms on live venues. This affects the scorer's persistence labels and dashboard ranking, not the recorder.
3. **News risk reads "very busy" on every pair for the first hour after a restart** *(affects the applied risk penalty; needs a decision and a protocol-log entry)*.
   - **Evidence:** at start-up the news service ingests a burst of about 120 headlines, many of them hours or days old. The risk ratio compares the largest expected move in the last 60 minutes with the 24-hour median, which here are drawn from the same burst. It stayed at 3.9–4.8× on every pair for the whole watch, so **100% of opportunities were penalised**, which removes the ranking signal.
   - **Contributing:** RSS feeds re-send old stories; one arrived 135 minutes after publication and was still counted as fresh.
   - **Fixes:**
     - ignore headlines published more than about 2 h before they arrive;
     - use a high percentile rather than the maximum;
     - do not apply the ratio until the baseline spans several hours.
   - **Scope:** every restart of the news service, including the cloud recorder's, is affected for about an hour.
4. **Half the dashboard socket traffic is unused by the retail screens** *(safe)*.
   - **Evidence:** `/ws/dashboard` sent 10,208 order-book depth messages alongside 10,207 ticks.
   - **Fix:** a lighter UI channel (ticks and scored opportunities only) would halve the messages the browser parses.
5. **One news feed is dead** *(safe)*.
   - **Evidence:** business-standard.com returns 403 on every poll, about every 90 s.
   - **Fix:** remove it or back off.
6. **The news list is mostly not about FX today.**
   - **Evidence:** 92 of 131 tracked headlines are statistics releases and notices (BEA, Census, RBI) that the currency tagger correctly marks "not about FX". The News screen now hides them behind "Other news".
   - **Context:** only 6 new headlines arrived in 30 minutes (holiday).
7. **`/ui/news` is the heaviest route** *(safe, low priority)*.
   - **Evidence:** 14 ms of server time per call, polled every 5 s: it merges five pairs' histories and tags currencies.
   - **Fix:** cache for 2 s, or tag once on ingest.
8. **Log noise** *(safe)*.
   - **Evidence:** Redis "connection refused" tasks, 11 in 30 minutes. This laptop setup runs without Redis, so the reconnect attempts could be switched off.

## What the user-facing numbers mean right now

Two Opportunities tiles reflect findings 2 and 3, not the market:
- "Lasted over 1 second: 0%";
- "Trusted less due to news: 100%".

Both will read correctly once those two fixes are decided.
