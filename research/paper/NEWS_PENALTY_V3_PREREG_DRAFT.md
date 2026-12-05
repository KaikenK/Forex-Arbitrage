# Tradability score v3: confirmatory test, DRAFT for the owner's approval

This draft is not yet logged. Once approved it becomes a §6 entry in `RESEARCH_TRACKER.md`, which should happen **before the FX week opens on Sun 2026-12-06 22:00 UTC (Mon 03:30 IST)**, so that the whole test sample is recorded after the registration.

Nothing in the test sample has been opened. The cloud data from 2026-12-06 22:00 UTC onward is reserved (tracker, 2026-12-05), and `research/exec_risk.py` refuses it.

## What is tested

The readable tradability score, frozen in `research/artifacts/exec_risk_v3_frozen.json`:
- **Fit:** fitted on the development data (cloud, 2026-11-21 → 2026-12-04 21:00 UTC, 42,997 gaps).
- **Checksum:** sha256 `30a68a2eb81c80ec2818cc94b2117a794f8de9c24dd84603399d0e0d3a75625f`, taken of the file as stored in git with LF line endings (`git show <commit>:research/artifacts/exec_risk_v3_frozen.json`); a Windows checkout may rewrite the endings.
- **Formula:** logit P(tradable after 2.6 s) = intercept + Σ coef × (term − mean) / sd.
- **Terms**, as computed by `research.exec_risk.readable_matrix`:
  - the gap net of fees over the pair's recent volatility per poll;
  - each venue's move in the last 3 s over that volatility;
  - both spreads;
  - the TrueFX quote age;
  - the log of the gap;
  - the pair.
- **No news input.** In development, news added nothing.
- **USD/JPY:** only 33 development gaps, so its term is effectively zero. USD/JPY gaps are scored and reported, not dropped.

## Outcome (unchanged from development)

A gap is one row: its first detection. Detections closer than 3 s on the same pair and direction count as one gap.

**Tradable** means: at the first quotes of both venues received at least 2,600 ms after detection, the unusual gap still exceeds the fees.
- TrueFX quotes count only if their exchange timestamp is after the detection.
- The unusual gap is the quoted difference minus the detector's usual offset at detection.
- Fees are $5 per $1M per leg, both legs.

A gap without a fresh quote from both venues within 15 s after the delay is not evaluable.

## Sample

- **Source:** the cloud recorder, unchanged (commit 9eff2f0).
- **Window:** 2026-12-06 22:00 UTC → 2026-12-18 21:00 UTC, which is 10 weekdays.
- **Pull:** the data is pulled after the window closes. Counts and quality may be checked before then; no outcome may be.
- **Minimum:** 5 weekdays and 5,000 evaluable gaps. If either is missing, the window extends week by week up to 2027-01-01. If the minimum is still not met, the result is reported as not computable.
- **Outages:** logged in §8 and not excluded.

## Analyses

**P (primary).** AUC for tradable of the frozen score minus the AUC of the detector's `raw_confidence_score`, on the same gaps.
- The 95% CI comes from a day-cluster bootstrap: 2,000 draws, seed 20261218.
- **Decision:**
  - *supported* if the CI's lower bound is above 0;
  - *harmful* if the upper bound is below 0;
  - *inconclusive* otherwise.

**S1.** The mean net edge after the delay (pips, after fees) of the top 20% of gaps by the frozen score, with a day-cluster bootstrap CI. It is *positive after fees* if the lower bound is above 0. Reported against the same figure for the detector's top 20%.

**S2.** Today's news penalty as a check: AUC of the recorded adjusted score minus the detector's. Expected near zero.

**S3.** Does news add anything? A model fitted on the development data with the news terms added (log news ratio, release minute), frozen at the same time in `research/artifacts/exec_risk_v3_frozen_with_news.json` (sha256 `e93407f668bd4ea2afa9140bb39728a53509e345d41edbb3a221ab940239ef2c`), compared with the frozen score. Reported only.

**Reported, no decision weight:**
- tradable share;
- mean net edge;
- per-pair and per-gap-size tables;
- the laptop's own recordings over the same window, if the laptop ran.

## What follows

- **Not before 2026-12-09:** nothing in the app changes before the demo.
- **After the demo:** the score goes into the app behind a switch, computed and logged alongside the current confidence (shadow) but not shown as the confidence.
- **If P is *supported*:** it replaces the news risk penalty in the confidence score, and the news layer stays as the warning and explanation.
- **If P is *inconclusive* or *harmful*:** it stays in shadow or is dropped. The news penalty stays as it is, or is switched off by the owner's choice.

## Rules

- The frozen file, the code commit and this text do not change after logging. Any change is a new §6 entry, and only data recorded after that entry counts.
- Results are logged as read, including a failure.
