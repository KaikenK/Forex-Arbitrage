# DRAFT protocol-log entry: receipt-time news timestamps and the event-risk ratio

**Status:** draft for the owner's approval. It is not yet in RESEARCH_TRACKER §6, and nothing on the
`semantic-microservice` branch or the cloud recorder has changed.
**Date written:** 2026-11-27. **Source:** read-only audits of 26 Nov 2026 (research notes
"Arbex news research directions": `research_timestamp_audit.md`, `training_data_and_shadow_log_audit.md`).
No C44 outcome was examined; the C44 sample stays blind until its 2026-12-04 21:00 UTC interim gate.

## 1. Finding

The backend sends each headline to the semantic service with its **receipt time** as `published_at`
(`backend/core/sentiment_bridge.py:1217`). The publisher's own time has travelled separately, as
`metadata.publisher_time`, since the feed overhaul of 2 Nov 2026. Three consumers used the receipt
time as if it were the publication time:

1. **The live currency tracker** (`currency_bias_tracker.py`): its news component and its event-risk
   inputs. RSS feeds return their last items on every fetch, so after a restart, or when an item is first
   fetched late, hours-old stories were filed as fresh. On 26 Nov, 95 of 107 headlines in the retail
   stack were more than 1 hour old when they arrived.
2. **The event-risk ratio** made this worse. It divided the hour's **largest** expected move by the 24-hour
   **median**, gave every analysed headline a move size for all five pairs, and applied no FX relevance
   filter. The ratio therefore sat above 1 on ordinary news:
   - the penalty was applied to 78–95% of rows on every cloud weekday;
   - raw and adjusted confidence ranked opportunities almost identically (Spearman 0.983 over 83,959 rows).
3. **The V1 text model's training labels.** 363 of the 553 clean USD/INR rows (142 headlines) are timed by
   receipt (`archive_timestamp_origin="feed.timestamp"`), and their receipts bunch into startup backlog reads:
   - 66 headlines at 2026-04-23 04:27–04:29;
   - 25 at 08:40;
   - 19 at 2026-09-01 13:26.

   Forward-return labels are measured from receipt, not publication.

Separately, 190 of 743 rows in the original V1 USD/INR set (26%) are demo headlines. The cleaned model
`pooled_multipair_clean` excludes them, but it was never served.

## 2. What is and is not affected

| Study or arm | Timestamp used | Affected |
|---|---|---|
| H1, H5, H6, window30, C45 | GDELT GKG batch time | No |
| RQ2-E2E | GDELT batch time and calendar release time | No |
| Positive control, H2/H3, reaction evaluation, release-model training | Calendar release time | No |
| Prospective release v2.0 / v2.1 | Receipt, matched on publisher time | No (fresh set equals primary set, 26/26) |
| V1 text-model training | Receipt for 363 of 553 rows | **Yes** |
| Prospective V1 score | Receipt; no publisher time logged before 2 Nov | **Partly; cannot be checked** |
| H6b, RQ5, C40, C43, C44: risk, direction and V1-window arms | Receipt (tracker `published_at`, V1 `produced_at`) | **Yes, partly** (C39 removes only repeated rows) |
| H6b, RQ5, C40, C43, C44: window v2 arms | Publisher time, headline dedup, age filter | No |
| Arrival-latency measurement | Receipt (intended), plus publisher time | Minor |

## 3. Changes made on the `retail-ui` branch only (commits 350083c, b3429ec, 06f6f80)

1. The tracker files each story at `metadata.publisher_time` when present, otherwise at receipt. A
   publisher clock ahead of ours is clamped to the arrival time.
   - **Deviation from the plan:** the bridge's `published_at` was left as receipt time. The release
     matcher (`release_reaction_scorer.py`) and the stale-article risk flag (`analyzer.py`) rely on it
     meaning receipt.
2. Stories published more than 120 minutes before arrival still enter the news component at their own time,
   but are no longer event-risk inputs.
3. A story counts as an event-risk input only for a pair that contains one of these currencies, or that
   the release model scored for a matched release (`basis == "release"`). The currencies are:
   - those tagged in the headline (`currency_bias_core.tag_currencies`);
   - those named by a macro-data headline, meaning a country name plus an indicator term
     (`macro_currencies`). This is needed because the research tagger requires FX context and so missed
     "Germany November flash manufacturing PMI 55.0 vs 54.0 expected".
4. New ratio: the mean expected move per input over the last 60 minutes, divided by the same mean over
   **7 days**. The baseline still needs at least 20 inputs. Only about 8–10 fresh, relevant headlines per
   pair per day reach the service, so a 24-hour baseline would never warm up. The displayed
   `expected_move_bps` is unchanged (the hour's largest decaying move).
5. The seen-headline list and the risk inputs both persist across restarts, in `artifacts/history/`:
   - `currency_bias_seen.jsonl`: a story re-sent after a restart keeps the time it was first seen;
   - `currency_bias_risk_inputs.jsonl`: the 7-day baseline survives restarts.
6. The service serves `pooled_multipair_clean` when that artifact is present.
7. Shadow rows also log `risk_ratio` and `release_proximity`.

The H6 news-component formula (`currency_bias_core.py`, byte-identical to the research copy) is unchanged.

### Replay check (inputs only; no outcome read)

`tools/replay_risk_ratio.py` replays the pulled cloud prediction log through both versions:
- **Data:** 21–26 Nov 2026, 584 headlines, 548 of them with a publisher time.
- **Fresh vs old:** 100 headlines (18% of those with a publisher time) were published more than 2 hours
  before receipt.
- **Sampling:** every 5 minutes. "Penalised" is the share of warm samples with a ratio above 1; "at cap"
  is a ratio of 3 or more.

| Pair | Old: penalised | Old: at cap | New: warm | New: penalised | New: at cap |
|---|---|---|---|---|---|
| EUR/USD | 68% | 4% | 44% | 15% | 0% |
| GBP/USD | 65% | 2% | 33% | 5% | 0% |
| USD/JPY | 68% | 2% | 32% | 5% | 0% |
| USD/CHF | 67% | 2% | 30% | 6% | 0% |

"New: warm" is below 100% only because the replay starts with an empty baseline; the live service keeps
its inputs across restarts. These are time shares. The per-opportunity share (78–95% under the old
ratio) is higher because opportunities cluster in busy hours.

## 4. Proposed handling (for the owner to decide)

1. **C44** runs as pre-registered on the cloud recorder, with no change before its gate. Its write-up states
   that the risk and V1-window arms used receipt-timed inputs and the max/median ratio, and cites this entry.
   Any change to the cloud recorder follows the gate, with its own entry.
2. **H6b, RQ5, C40, C43:** add a caveat in the paper rather than re-running. Results that hold only in the
   receipt-timed arms are labelled as possibly inflated by restart backlogs.
3. **V1 text model:**
   - report it as trained partly on receipt-timed labels;
   - prefer `pooled_multipair_clean` in any comparison;
   - do not claim the V1 prospective score as evidence until publisher-time rows (from 2 Nov) are
     scored on their own.
4. **New prospective risk sample:** treat the corrected ratio as a new specification with its own
   pre-registration before any outcome is examined. The outcome should be defined net of the usual venue
   gap at several horizons, with a time-of-day placebo.
