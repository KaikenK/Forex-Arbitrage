# Arbex performance watch

Started 2026-11-26T13:28:42.082323+00:00, 30.0 minutes, 180 samples every 10 s.

## Live data path

| Measure | n | p50 | p95 | max |
|---|---|---|---|---|
| Tick age on arrival at a client (ms) | 10207 | 250.68 | 326.73 | 722.82 |
|   venue kraken (ms) | 5104 | 250.5 | 325.64 | 722.81 |
|   venue truefx (ms) | 5103 | 250.92 | 326.88 | 722.82 |
| Opportunity: detection to scored message (ms) | 525 | 3.51 | 8.12 | 251.55 |
| Hub poll latency spot (ms) | 180 | 374.9 | 502.6 | 1248.8 |
| Quote age spot_kraken_eurusd (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_kraken_gbpusd (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_kraken_usdchf (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_kraken_usdjpy (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_truefx_eurusd (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_truefx_gbpusd (ms) | 180 | 948 | 1543 | 2346 |
| Quote age spot_truefx_usdchf (ms) | 180 | 948 | 1579 | 2804 |
| Quote age spot_truefx_usdjpy (ms) | 180 | 948 | 1543 | 2346 |

Ticks per second: 5.66. WebSocket messages: {'/ws/dashboard:state_update': 897, '/ws/arbitrage:scored': 535, '/ws/dashboard:orderbook': 10208, '/ws/dashboard:tick': 10207, '/ws/dashboard:stats': 896, '/ws/dashboard:arbitrage': 525, '/ws/dashboard:heartbeat': 59, '/ws/arbitrage:non-json': 60}. Reconnects: none.
Hub polls / errors during the watch: {'spot': (1270, 1)}.

## Opportunities

{"count": 544, "per_min": 18.12, "by_pair": {"GBP/USD": 159, "EUR/USD": 337, "USD/CHF": 48}, "share_penalised": 1.0, "lasted_ms": {"n": 544, "p50": 0.0, "p95": 0.0, "max": 0.0, "mean": 0.0}, "share_lasted_over_1s": 0.0, "gap_pips": {"n": 544, "p50": 0.3, "p95": 0.88, "max": 1.7, "mean": 0.36}}

## News

{"new_headlines": 6, "tracked": 131, "publisher_to_arbex_min": {"n": 6, "p50": 4.31, "p95": 134.98, "max": 134.98, "mean": 25.25}, "levels": {"not_fx": 92, "release": 1, "calm": 28, "busy": 7, "very_busy": 2, "unknown": 1}, "risk_ratio_by_pair": {"EUR/USD": {"n": 180, "p50": 4.46, "p95": 4.78, "max": 4.79, "mean": 4.49}, "GBP/USD": {"n": 180, "p50": 4.14, "p95": 4.34, "max": 4.35, "mean": 4.18}, "USD/JPY": {"n": 180, "p50": 4.06, "p95": 4.37, "max": 4.38, "mean": 4.1}, "USD/CHF": {"n": 180, "p50": 3.94, "p95": 4.31, "max": 4.32, "mean": 3.98}, "USD/INR": {"n": 180, "p50": 2.82, "p95": 2.85, "max": 2.86, "mean": 2.81}}}

| Stage | n | p50 | p95 | max |
|---|---|---|---|---|
| event_loop_lag | 500 | 12.63 | 15.66 | 30.49 |
| sentiment | 161 | 61.71 | 103.21 | 184.26 |
| reaction | 161 | 13.53 | 17.3 | 22.71 |
| evidence | 161 | 1.3 | 1.81 | 5.79 |
| analyze_total | 161 | 74.76 | 117.25 | 205.53 |
| history_append | 161 | 0.01 | 0.02 | 0.82 |
| tracker_observe | 161 | 0.15 | 0.37 | 4.82 |

## API and pages (client round trip, ms)

| Route | n | p50 | p95 | max | server p50 |
|---|---|---|---|---|---|
| /ui/snapshot | 180 | 7.29 | 15.56 | 54.34 | 0.65 |
| /ui/opportunities?minutes=5 | 180 | 3.97 | 9.54 | 12.77 | 0.16 |
| /ui/news?limit=120 | 180 | 22.0 | 48.86 | 62.32 | 13.92 |
| /ui/bars/EURUSD?minutes=480 | 180 | 4.81 | 11.12 | 14.37 | 0.96 |
| /ui/prices/EURUSD?seconds=600 | 180 | 4.51 | 9.52 | 12.33 | 0.27 |
| /ui/calendar?hours=168 | 180 | 3.9 | 29.4 | 37.87 | 0.0 |
| /live/status | 180 | 7.42 | 15.33 | 17.7 | — |
| /sentiment/metrics | 180 | 23.21 | 32.02 | 35.75 | — |
| page / | 180 | 6.33 | 14.57 | 19.27 | — |
| page /opportunities | 180 | 4.27 | 9.81 | 11.38 | — |
| page /news | 180 | 4.32 | 9.71 | 11.74 | — |
| page /status | 180 | 4.4 | 9.79 | 16.25 | — |

Errors: none

## Process load

| Service | CPU p50 % | CPU p95 % | RSS p50 MB | RSS max MB |
|---|---|---|---|---|
| backend | 0.0 | 0.0 | 219.55 | 221.77 |
| news_service | 0.0 | 0.0 | 858.42 | 862.03 |
| dashboard | 0.0 | 0.0 | 96.48 | 99.2 |
