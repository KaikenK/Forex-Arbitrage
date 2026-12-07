# Tradable-venue cross analysis: Kraken vs Dukascopy (and Bitstamp)

This replaces the paper's Kraken-vs-TrueFX comparison. TrueFX is an indicative feed, so its "gaps" are not executable. Here the second leg is Dukascopy (or, where recorded, Bitstamp), whose bid/ask can be traded, and a cross exists only when one venue's bid exceeds the other venue's ask.

**Method.** Kraken timestamps are local receive times and Dukascopy timestamps are server times. The per-pair clock lag is the shift applied to Dukascopy that maximises the correlation of 1-second mid changes (search -5000..+5000 ms, 10 ms steps), with a +/-250 ms sensitivity run. Bitstamp is recorded on the same local clock as Kraken, so lag 0 is applied there and the search is only reported. Quotes are joined as-of every quote update and both must be younger than the max age (250, 1000 and 3000 ms are run). Crosses are grouped into episodes of the same pair and direction no more than 3000 ms apart, and each episode is valued once at its first observation. Persistence at +1, +2 and +5 s re-joins with a fixed 3 s window, so it measures whether the cross is still there rather than whether a quote happened to arrive just before the horizon.

**Fees are the published schedules, verified on 2026-12-07.** Kraken FX pairs, taker per leg by 30-day volume tier (https://www.kraken.com/pro/fees; https://support.kraken.com/articles/360039299431-how-do-stablecoin-fx-fees-work): $0+ 0.20%, $50K+ 0.16%, $100K+ 0.12%, $250K+ 0.08%, $500K+ 0.04%, $1M+ 0.02%, $10M+ 0.01%, $100M+ 0.001%. Kraken states that fiat/fiat trades do not count toward the 30-day volume, which is based on crypto volume only, so an account that trades only FX stays at 0.20%. Dukascopy SWFX commission per side, USD per $1M traded (https://www.dukascopy.com/swiss/english/about/fee-schedule/): 35, 33, 30, 25, 18, 16, 15, 14, 10, 5 from the entry tier to $3B or more of volume. Scenarios: `fx_only_account` (FX-only account: Kraken 0.20% per leg, Dukascopy $35 per $1M); `kraken_1m_crypto` (Kraken $1M+ crypto tier: Kraken 0.02% per leg, Dukascopy $35 per $1M); `kraken_best_tier` (Kraken best tier ($100M+): Kraken 0.001% per leg, Dukascopy $5 per $1M). Bitstamp fees were **not** verified, so no scenario is applied to Bitstamp. Notional is $1M of the base currency. The capped net uses Kraken's recorded top-of-book quantity, where depth exists. No latency, slippage or fill rejection is modelled.

## Headline

All figures use each input's primary max age and one hypothetical $1M trade per episode ("per unit traded"); pooled rows leave out feed-defect pairs (USD/JPY).

### Value per episode at $1M, three published-fee scenarios

| Input | Max age | Episodes | Gross | Net fx_only_account | Net kraken_1m_crypto | Net kraken_best_tier | Profitable (fx_only_account / kraken_1m_crypto / kraken_best_tier) |
|---|---:|---:|---:|---:|---:|---:|---|
| 2026-11-17 | 1000 | 449 | $214,864 | -$830,525 | $94,143 | $207,158 | 0 / 448 / 449 |
| busy-eurusd-2026-11-26 | 1000 | 163 | $27,470 | -$336,831 | -$14,599 | $24,785 | 0 / 2 / 163 |
| us-jobs-report-2026-12-04 | 1000 | 13 | $4,030 | -$24,546 | $730 | $3,819 | 0 / 12 / 13 |
| 2026-12-07 | 1000 | 387 | $274,449 | -$641,738 | $168,648 | $267,696 | 0 / 387 / 387 |

### Depth-limited value: Kraken's quoted size on the side taken

| Input | Episodes with depth | Median top-of-book (base units) | p90 | Median (USD) | p90 (USD) | Capped net fx_only_account | Capped net kraken_1m_crypto | Capped net kraken_best_tier |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-11-17 | 449 of 449 | 477 | 2,201 | $515 | $2,830 | -$833 | $135 | $253 |
| busy-eurusd-2026-11-26 | 0 of 163 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| us-jobs-report-2026-12-04 | 0 of 13 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 2026-12-07 | 387 of 387 | 270 | 17,933 | $310 | $19,469 | -$2,148 | $866 | $1,234 |

### Break-even fee (no fee assumption except Dukascopy at $35 per $1M)

| Input | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median | p90 | First tier with a profitable episode | First tier where most episodes are profitable |
|---|---:|---:|---:|---:|---|---|
| 2026-11-17 | 4.50 | 5.60 | 0.0310% | 0.0632% | $500K+ | $1M+ |
| busy-eurusd-2026-11-26 | 1.60 | 2.20 | 0.0111% | 0.0165% | $1M+ | $10M+ |
| us-jobs-report-2026-12-04 | 3.00 | 3.84 | 0.0243% | 0.0320% | $1M+ | $1M+ |
| 2026-12-07 | 6.70 | 8.30 | 0.0582% | 0.0880% | $250K+ | $500K+ |

- **FX-only account (Kraken 0.20% per leg):** no episode is profitable (0 of 1012 episodes across the inputs above). Kraken does not count fiat/fiat trades toward its 30-day volume, so an account that only trades FX stays at 0.20%.
- **Break-even Kraken fee:** with Dukascopy at $35 per $1M, the median episode nets zero at a Kraken fee of 0.011% to 0.058% per leg (depending on the input), against Kraken's 0.20% entry tier.
- **Tiers:** per unit traded, episodes first become profitable at the $250K+ tier (0.08% per leg, which needs $250,000 of 30-day crypto volume). Most episodes become profitable at the $1M+ tier (0.02% per leg, which needs $1,000,000 of 30-day crypto volume). Those tiers are set by crypto volume only, so an FX-only account cannot reach them.
- **At Kraken's quoted depth** (836 episodes with a recorded book): total capped profit is -$2,981 for fx_only_account, $1,000 for kraken_1m_crypto, $1,487 for kraken_best_tier. The quoted size is thin, so this is far below the $1M-per-episode figures.

### Bitstamp as the second leg (fees unverified: gross and break-even only)

| Input | Max age | Episodes | Gross | Break-even total fee, median (pips) | p90 (pips) | Median (% of notional, both legs) | Median top-of-book taken (base units) |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2026-12-07_bitstamp | 1000 | 84 | $12,660 | 1.30 | 3.45 | 0.0120% | 1,382 |

Bitstamp's fee schedule was not verified, so no fee scenario is applied to it. The break-even figures are the total fee, both legs together, at which the median episode nets zero.

Three-way mid basis in pips (Kraken - Bitstamp / Kraken - Dukascopy / Bitstamp - Dukascopy): EUR/USD 1.20 / -8.14 / -8.67; GBP/USD 0.98 / -6.08 / -6.98.

## 2026-11-17

Input: `C:/dev/Forex-Arbitrage/research/recordings/2026-11-17` (session, pairs EUR/USD, GBP/USD, USD/CHF, USD/JPY; second leg: Dukascopy).

Command:

```
python -m research.tradable_venue --session "C:/dev/Forex-Arbitrage/research/recordings/2026-11-17" --max-age-ms 1000 --out research/artifacts/tradable_venue_2026-11-17.json
```

### Clock alignment

| Pair | Lag applied (ms) | Correlation | 1-s grid points |
|---|---:|---:|---:|
| EUR/USD | +1850 | 0.2681 | 1957 |
| GBP/USD | +1600 | 0.2652 | 1957 |
| USD/CHF | +2070 | 0.0800 | 1957 |
| USD/JPY | +580 | 0.0172 | 1957 |

### Quote quality

| Pair | Kraken median spread (pips) | Kraken p10-p90 | Dukascopy median spread (pips) | Kraken quotes over 10x Dukascopy |
|---|---:|---|---:|---:|
| EUR/USD | 0.20 | 0.10 - 0.30 | 0.30 | 0.0% |
| GBP/USD | 0.50 | 0.30 - 0.70 | 0.50 | 0.0% |
| USD/CHF | 0.80 | 0.40 - 1.10 | 0.80 | 0.0% |
| USD/JPY | 473.70 | 468.80 - 490.40 | 0.30 | 100.0% |

Kraken's recorded book is defective for USD/JPY: its quoted spread exceeds ten times Dukascopy's for more than half the quotes, so that pair's lag estimate and cross counts describe the feed, not the market, and are excluded from any conclusion and from every pooled row.

### Venue basis (Kraken mid minus Dukascopy mid)

| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 708 | -3.70 | 0.24 | -3.64 | -3.76 |
| GBP/USD | 651 | -4.82 | 0.32 | -4.80 | -4.84 |
| USD/CHF | 642 | 6.22 | 0.39 | 6.41 | 6.04 |
| USD/JPY | 784 | -95.40 | 12.20 | -97.57 | -93.22 |

EUR/USD, GBP/USD, USD/CHF sit on a near-constant offset from Dukascopy (mean of at least two pips, standard deviation of at most one pip) through the whole sample. The crosses below are that offset, not repeated fleeting dislocations. An offset this stable is more consistent with a venue markup or a feed/recording artifact than with a price that could be picked off, and it needs live simultaneous books to confirm.

### TrueFX control

TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.

| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---|---:|---:|---:|---:|---:|
| EUR/USD | 1450 | -200 / 0.5342 | 723 | 0.05 | 0.10 | 0.03 | 0.08 |
| GBP/USD | 1451 | -200 / 0.5197 | 675 | -0.02 | 0.12 | -0.06 | 0.02 |
| USD/CHF | 1440 | -240 / 0.4768 | 651 | 0.01 | 0.10 | -0.01 | 0.03 |
| USD/JPY | 1451 | -340 / 0.5935 | 790 | -0.01 | 0.16 | 0.03 | -0.06 |

| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | Kraken vs TrueFX lag (ms) / corr. |
|---|---:|---:|---:|---:|---:|---|
| EUR/USD | 1450 | -3.77 | 0.27 | -3.73 | -3.81 | +1320 / 0.2502 |
| GBP/USD | 1451 | -4.81 | 0.36 | -4.80 | -4.83 | +1320 / 0.2166 |
| USD/CHF | 1440 | 6.18 | 0.40 | 6.36 | 6.00 | +2690 / 0.0746 |
| USD/JPY | 1451 | -94.33 | 12.48 | -97.22 | -91.44 | -4850 / 0.0199 |

On EUR/USD, GBP/USD, USD/CHF, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is 0.05 pip and the largest standard deviation is 0.12 pip. Two independent feeds sitting on top of each other means the Dukascopy data and the clock alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the Kraken - TrueFX table shows the same offset). (USD/JPY left out: Kraken's recorded book is defective there.)

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 1815 | 574 | 4.40 | 5.60 | 6.90 | 100.0% / 100.0% / 76.1% | 147/292 (50.3%) |
| 1000 | 6076 | 449 | 4.50 | 5.60 | 6.70 | 100.0% / 100.0% / 76.2% | 223/292 (76.4%) |
| 3000 | 8796 | 202 | 4.60 | 5.60 | 6.60 | 100.0% / 100.0% / 79.2% | 259/292 (88.7%) |

### Break-even fee by pair and max age

Total fee in pips is the episode's gross; the Kraken fee per leg is the fee at which the episode nets zero with Dukascopy at $35 per $1M (0.0035%). Negative means unprofitable even with free Kraken trades.

| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median (% of notional) | p90 (% of notional) |
|---:|---|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 187 | 3.40 | 3.80 | 0.0274% | 0.0310% |
| 250 | GBP/USD | 197 | 4.40 | 4.70 | 0.0298% | 0.0321% |
| 250 | USD/CHF | 190 | 5.40 | 5.91 | 0.0608% | 0.0669% |
| 250 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a |
| 250 | All pairs (excl. USD/JPY) | 574 | 4.40 | 5.60 | 0.0306% | 0.0632% |
| 1000 | EUR/USD | 133 | 3.50 | 3.80 | 0.0283% | 0.0310% |
| 1000 | GBP/USD | 160 | 4.40 | 4.80 | 0.0298% | 0.0328% |
| 1000 | USD/CHF | 156 | 5.40 | 5.85 | 0.0608% | 0.0661% |
| 1000 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a |
| 1000 | All pairs (excl. USD/JPY) | 449 | 4.50 | 5.60 | 0.0310% | 0.0632% |
| 3000 | EUR/USD | 58 | 3.50 | 3.80 | 0.0283% | 0.0310% |
| 3000 | GBP/USD | 67 | 4.40 | 4.80 | 0.0298% | 0.0328% |
| 3000 | USD/CHF | 77 | 5.40 | 5.90 | 0.0608% | 0.0667% |
| 3000 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a |
| 3000 | All pairs (excl. USD/JPY) | 202 | 4.60 | 5.60 | 0.0316% | 0.0632% |

### Share of episodes profitable at each Kraken FX tier (Dukascopy at $35 per $1M)

| Max age | Pair | Episodes | $0+ (0.20%) | $50K+ (0.16%) | $100K+ (0.12%) | $250K+ (0.08%) | $500K+ (0.04%) | $1M+ (0.02%) | $10M+ (0.01%) | $100M+ (0.001%) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 187 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% |
| 250 | GBP/USD | 197 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 99.5% | 100.0% | 100.0% |
| 250 | USD/CHF | 190 | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 250 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 250 | All pairs (excl. USD/JPY) | 574 | 0.0% | 0.0% | 0.0% | 0.0% | 33.1% | 99.8% | 100.0% | 100.0% |
| 1000 | EUR/USD | 133 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% |
| 1000 | GBP/USD | 160 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 99.4% | 100.0% | 100.0% |
| 1000 | USD/CHF | 156 | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 1000 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | All pairs (excl. USD/JPY) | 449 | 0.0% | 0.0% | 0.0% | 0.0% | 34.7% | 99.8% | 100.0% | 100.0% |
| 3000 | EUR/USD | 58 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% |
| 3000 | GBP/USD | 67 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% |
| 3000 | USD/CHF | 77 | 0.0% | 0.0% | 0.0% | 0.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 3000 | USD/JPY (defective feed, not pooled) | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | All pairs (excl. USD/JPY) | 202 | 0.0% | 0.0% | 0.0% | 0.0% | 38.1% | 100.0% | 100.0% | 100.0% |

### Depth: Kraken top-of-book quantity on the side taken

| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | Median (USD) | p90 (USD) | Capped net fx_only_account | Capped net kraken_1m_crypto | Capped net kraken_best_tier |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 187 | 187 | 815 | 1,983 | $897 | $2,182 | -$388 | $15 | $65 |
| 250 | GBP/USD | 197 | 197 | 228 | 2,201 | $301 | $2,907 | -$281 | $13 | $49 |
| 250 | USD/CHF | 190 | 190 | 1,361 | 2,958 | $1,361 | $2,958 | -$449 | $140 | $212 |
| 250 | USD/JPY (defective feed, not pooled) | 0 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 250 | All pairs (excl. USD/JPY) | 574 | 574 | 704 | 2,247 | $722 | $2,872 | -$1,117 | $168 | $326 |
| 1000 | EUR/USD | 133 | 133 | 665 | 1,879 | $732 | $2,068 | -$259 | $10 | $43 |
| 1000 | GBP/USD | 160 | 160 | 230 | 2,201 | $304 | $2,907 | -$218 | $9 | $37 |
| 1000 | USD/CHF | 156 | 156 | 1,045 | 2,958 | $1,045 | $2,958 | -$356 | $116 | $173 |
| 1000 | USD/JPY (defective feed, not pooled) | 0 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | All pairs (excl. USD/JPY) | 449 | 449 | 477 | 2,201 | $515 | $2,830 | -$833 | $135 | $253 |
| 3000 | EUR/USD | 58 | 58 | 712 | 1,779 | $783 | $1,958 | -$85 | $4 | $15 |
| 3000 | GBP/USD | 67 | 67 | 210 | 755 | $277 | $997 | -$51 | $3 | $9 |
| 3000 | USD/CHF | 77 | 77 | 1,059 | 3,002 | $1,059 | $3,002 | -$181 | $58 | $88 |
| 3000 | USD/JPY (defective feed, not pooled) | 0 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | All pairs (excl. USD/JPY) | 202 | 202 | 544 | 2,127 | $630 | $2,211 | -$317 | $65 | $112 |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | fx_only_account | 187 | $64,700 | $418,763 | -$354,063 | 0 | $0 | -$388 |
| 250 | EUR/USD | kraken_1m_crypto | 187 | $64,700 | $48,358 | $16,342 | 187 | $16,342 | $15 |
| 250 | EUR/USD | kraken_best_tier | 187 | $64,700 | $3,087 | $61,613 | 187 | $61,613 | $65 |
| 250 | GBP/USD | fx_only_account | 197 | $85,270 | $529,564 | -$444,294 | 0 | $0 | -$281 |
| 250 | GBP/USD | kraken_1m_crypto | 197 | $85,270 | $61,154 | $24,116 | 196 | $24,147 | $13 |
| 250 | GBP/USD | kraken_best_tier | 197 | $85,270 | $3,903 | $81,367 | 197 | $81,367 | $49 |
| 250 | USD/CHF | fx_only_account | 190 | $122,207 | $386,650 | -$264,443 | 0 | $0 | -$449 |
| 250 | USD/CHF | kraken_1m_crypto | 190 | $122,207 | $44,650 | $77,557 | 190 | $77,557 | $140 |
| 250 | USD/CHF | kraken_best_tier | 190 | $122,207 | $2,850 | $119,357 | 190 | $119,357 | $212 |
| 250 | USD/JPY (defective feed, not pooled) | fx_only_account | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 250 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 250 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 250 | All pairs (excl. USD/JPY) | fx_only_account | 574 | $272,177 | $1,334,977 | -$1,062,800 | 0 | $0 | -$1,117 |
| 250 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 574 | $272,177 | $154,162 | $118,015 | 573 | $118,046 | $168 |
| 250 | All pairs (excl. USD/JPY) | kraken_best_tier | 574 | $272,177 | $9,840 | $262,337 | 574 | $262,337 | $326 |
| 1000 | EUR/USD | fx_only_account | 133 | $46,180 | $297,835 | -$251,655 | 0 | $0 | -$259 |
| 1000 | EUR/USD | kraken_1m_crypto | 133 | $46,180 | $34,394 | $11,786 | 133 | $11,786 | $10 |
| 1000 | EUR/USD | kraken_best_tier | 133 | $46,180 | $2,195 | $43,985 | 133 | $43,985 | $43 |
| 1000 | GBP/USD | fx_only_account | 160 | $69,430 | $430,095 | -$360,665 | 0 | $0 | -$218 |
| 1000 | GBP/USD | kraken_1m_crypto | 160 | $69,430 | $49,667 | $19,763 | 159 | $19,794 | $9 |
| 1000 | GBP/USD | kraken_best_tier | 160 | $69,430 | $3,170 | $66,260 | 160 | $66,260 | $37 |
| 1000 | USD/CHF | fx_only_account | 156 | $99,254 | $317,460 | -$218,206 | 0 | $0 | -$356 |
| 1000 | USD/CHF | kraken_1m_crypto | 156 | $99,254 | $36,660 | $62,594 | 156 | $62,594 | $116 |
| 1000 | USD/CHF | kraken_best_tier | 156 | $99,254 | $2,340 | $96,914 | 156 | $96,914 | $173 |
| 1000 | USD/JPY (defective feed, not pooled) | fx_only_account | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 1000 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 1000 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 1000 | All pairs (excl. USD/JPY) | fx_only_account | 449 | $214,864 | $1,045,389 | -$830,525 | 0 | $0 | -$833 |
| 1000 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 449 | $214,864 | $120,721 | $94,143 | 448 | $94,174 | $135 |
| 1000 | All pairs (excl. USD/JPY) | kraken_best_tier | 449 | $214,864 | $7,706 | $207,158 | 449 | $207,158 | $253 |
| 3000 | EUR/USD | fx_only_account | 58 | $20,320 | $129,880 | -$109,560 | 0 | $0 | -$85 |
| 3000 | EUR/USD | kraken_1m_crypto | 58 | $20,320 | $14,998 | $5,322 | 58 | $5,322 | $4 |
| 3000 | EUR/USD | kraken_best_tier | 58 | $20,320 | $957 | $19,363 | 58 | $19,363 | $15 |
| 3000 | GBP/USD | fx_only_account | 67 | $29,480 | $180,103 | -$150,623 | 0 | $0 | -$51 |
| 3000 | GBP/USD | kraken_1m_crypto | 67 | $29,480 | $20,798 | $8,682 | 67 | $8,682 | $3 |
| 3000 | GBP/USD | kraken_best_tier | 67 | $29,480 | $1,328 | $28,152 | 67 | $28,152 | $9 |
| 3000 | USD/CHF | fx_only_account | 77 | $49,424 | $156,695 | -$107,271 | 0 | $0 | -$181 |
| 3000 | USD/CHF | kraken_1m_crypto | 77 | $49,424 | $18,095 | $31,329 | 77 | $31,329 | $58 |
| 3000 | USD/CHF | kraken_best_tier | 77 | $49,424 | $1,155 | $48,269 | 77 | $48,269 | $88 |
| 3000 | USD/JPY (defective feed, not pooled) | fx_only_account | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 3000 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 3000 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 3000 | All pairs (excl. USD/JPY) | fx_only_account | 202 | $99,224 | $466,678 | -$367,454 | 0 | $0 | -$317 |
| 3000 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 202 | $99,224 | $53,892 | $45,333 | 202 | $45,333 | $65 |
| 3000 | All pairs (excl. USD/JPY) | kraken_best_tier | 202 | $99,224 | $3,440 | $95,784 | 202 | $95,784 | $112 |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Gross | fx_only_account net | kraken_1m_crypto net | kraken_best_tier net |
|---|---:|---:|---:|---:|---:|---:|---:|
| -250 ms | 250 | 1847 | 586 | $279,488 | -$1,073,664 | $123,227 | $269,514 |
| -250 ms | 1000 | 6056 | 447 | $215,168 | -$822,640 | $95,323 | $207,518 |
| -250 ms | 3000 | 8798 | 205 | $100,002 | -$374,046 | $45,259 | $96,508 |
| +250 ms | 250 | 1782 | 579 | $277,304 | -$1,064,377 | $122,368 | $267,415 |
| +250 ms | 1000 | 6085 | 458 | $220,188 | -$841,230 | $97,617 | $212,364 |
| +250 ms | 3000 | 8821 | 202 | $97,984 | -$370,407 | $43,894 | $94,531 |

## busy-eurusd-2026-11-26

Input: `arbex-web/public/replays/busy-eurusd-2026-11-26.json` (replay, pairs EUR/USD; second leg: Dukascopy).

Command:

```
python -m research.tradable_venue --replay "arbex-web/public/replays/busy-eurusd-2026-11-26.json" --max-age-ms 1000 --out research/artifacts/tradable_venue_busy-eurusd-2026-11-26.json
```

### Clock alignment

| Pair | Lag applied (ms) | Correlation | 1-s grid points |
|---|---:|---:|---:|
| EUR/USD | +2990 | 0.2455 | 2699 |

### Quote quality

| Pair | Kraken median spread (pips) | Kraken p10-p90 | Dukascopy median spread (pips) | Kraken quotes over 10x Dukascopy |
|---|---:|---|---:|---:|
| EUR/USD | 0.10 | 0.10 - 0.30 | 0.30 | 0.0% |

### Venue basis (Kraken mid minus Dukascopy mid)

| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 1083 | -1.91 | 0.35 | -1.93 | -1.90 |

### TrueFX control

TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.

| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---|---:|---:|---:|---:|---:|
| EUR/USD | 1896 | +390 / 0.5861 | 1087 | -0.07 | 0.13 | -0.08 | -0.07 |

| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | Kraken vs TrueFX lag (ms) / corr. |
|---|---:|---:|---:|---:|---:|---|
| EUR/USD | 1896 | -1.85 | 0.39 | -1.88 | -1.81 | +2810 / 0.2533 |

On EUR/USD, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is 0.07 pip and the largest standard deviation is 0.13 pip. Two independent feeds sitting on top of each other means the Dukascopy data and the clock alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the Kraken - TrueFX table shows the same offset).

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 1027 | 287 | 1.60 | 2.20 | 2.80 | 100.0% / 100.0% / 88.5% | 156/345 (45.2%) |
| 1000 | 3539 | 163 | 1.60 | 2.20 | 2.60 | 100.0% / 100.0% / 84.0% | 272/345 (78.8%) |
| 3000 | 5151 | 52 | 1.65 | 2.39 | 2.60 | 100.0% / 100.0% / 86.5% | 317/345 (91.9%) |

### Break-even fee by pair and max age

Total fee in pips is the episode's gross; the Kraken fee per leg is the fee at which the episode nets zero with Dukascopy at $35 per $1M (0.0035%). Negative means unprofitable even with free Kraken trades.

| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median (% of notional) | p90 (% of notional) |
|---:|---|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 287 | 1.60 | 2.20 | 0.0111% | 0.0165% |
| 250 | All pairs | 287 | 1.60 | 2.20 | 0.0111% | 0.0165% |
| 1000 | EUR/USD | 163 | 1.60 | 2.20 | 0.0111% | 0.0165% |
| 1000 | All pairs | 163 | 1.60 | 2.20 | 0.0111% | 0.0165% |
| 3000 | EUR/USD | 52 | 1.65 | 2.39 | 0.0115% | 0.0183% |
| 3000 | All pairs | 52 | 1.65 | 2.39 | 0.0115% | 0.0183% |

### Share of episodes profitable at each Kraken FX tier (Dukascopy at $35 per $1M)

| Max age | Pair | Episodes | $0+ (0.20%) | $50K+ (0.16%) | $100K+ (0.12%) | $250K+ (0.08%) | $500K+ (0.04%) | $1M+ (0.02%) | $10M+ (0.01%) | $100M+ (0.001%) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 287 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.7% | 71.4% | 100.0% |
| 250 | All pairs | 287 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.7% | 71.4% | 100.0% |
| 1000 | EUR/USD | 163 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.2% | 72.4% | 100.0% |
| 1000 | All pairs | 163 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.2% | 72.4% | 100.0% |
| 3000 | EUR/USD | 52 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.9% | 69.2% | 100.0% |
| 3000 | All pairs | 52 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1.9% | 69.2% | 100.0% |

### Depth: Kraken top-of-book quantity on the side taken

| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | Median (USD) | p90 (USD) | Capped net fx_only_account | Capped net kraken_1m_crypto | Capped net kraken_best_tier |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 287 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 250 | All pairs | 287 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | EUR/USD | 163 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | All pairs | 163 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | EUR/USD | 52 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | All pairs | 52 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | fx_only_account | 287 | $47,920 | $641,432 | -$593,512 | 0 | $0 | n/a |
| 250 | EUR/USD | kraken_1m_crypto | 287 | $47,920 | $74,072 | -$26,152 | 5 | $39 | n/a |
| 250 | EUR/USD | kraken_best_tier | 287 | $47,920 | $4,728 | $43,192 | 287 | $43,192 | n/a |
| 250 | All pairs | fx_only_account | 287 | $47,920 | $641,432 | -$593,512 | 0 | $0 | n/a |
| 250 | All pairs | kraken_1m_crypto | 287 | $47,920 | $74,072 | -$26,152 | 5 | $39 | n/a |
| 250 | All pairs | kraken_best_tier | 287 | $47,920 | $4,728 | $43,192 | 287 | $43,192 | n/a |
| 1000 | EUR/USD | fx_only_account | 163 | $27,470 | $364,301 | -$336,831 | 0 | $0 | n/a |
| 1000 | EUR/USD | kraken_1m_crypto | 163 | $27,470 | $42,069 | -$14,599 | 2 | $4 | n/a |
| 1000 | EUR/USD | kraken_best_tier | 163 | $27,470 | $2,685 | $24,785 | 163 | $24,785 | n/a |
| 1000 | All pairs | fx_only_account | 163 | $27,470 | $364,301 | -$336,831 | 0 | $0 | n/a |
| 1000 | All pairs | kraken_1m_crypto | 163 | $27,470 | $42,069 | -$14,599 | 2 | $4 | n/a |
| 1000 | All pairs | kraken_best_tier | 163 | $27,470 | $2,685 | $24,785 | 163 | $24,785 | n/a |
| 3000 | EUR/USD | fx_only_account | 52 | $8,930 | $116,218 | -$107,288 | 0 | $0 | n/a |
| 3000 | EUR/USD | kraken_1m_crypto | 52 | $8,930 | $13,421 | -$4,491 | 1 | $2 | n/a |
| 3000 | EUR/USD | kraken_best_tier | 52 | $8,930 | $857 | $8,073 | 52 | $8,073 | n/a |
| 3000 | All pairs | fx_only_account | 52 | $8,930 | $116,218 | -$107,288 | 0 | $0 | n/a |
| 3000 | All pairs | kraken_1m_crypto | 52 | $8,930 | $13,421 | -$4,491 | 1 | $2 | n/a |
| 3000 | All pairs | kraken_best_tier | 52 | $8,930 | $857 | $8,073 | 52 | $8,073 | n/a |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Gross | fx_only_account net | kraken_1m_crypto net | kraken_best_tier net |
|---|---:|---:|---:|---:|---:|---:|---:|
| -250 ms | 250 | 1043 | 293 | $49,280 | -$605,565 | -$26,341 | $44,453 |
| -250 ms | 1000 | 3560 | 170 | $28,770 | -$351,176 | -$15,106 | $25,969 |
| -250 ms | 3000 | 5140 | 48 | $8,340 | -$98,940 | -$4,049 | $7,549 |
| +250 ms | 250 | 1052 | 282 | $47,320 | -$582,933 | -$25,461 | $42,674 |
| +250 ms | 1000 | 3494 | 166 | $28,160 | -$342,847 | -$14,684 | $25,425 |
| +250 ms | 3000 | 5137 | 52 | $9,020 | -$107,198 | -$4,401 | $8,163 |

## us-jobs-report-2026-12-04

Input: `arbex-web/public/replays/us-jobs-report-2026-12-04.json` (replay, pairs EUR/USD; second leg: Dukascopy).

Command:

```
python -m research.tradable_venue --replay "arbex-web/public/replays/us-jobs-report-2026-12-04.json" --max-age-ms 1000 --out research/artifacts/tradable_venue_us-jobs-report-2026-12-04.json
```

### Clock alignment

| Pair | Lag applied (ms) | Correlation | 1-s grid points |
|---|---:|---:|---:|
| EUR/USD | +2820 | 0.3732 | 2398 |

### Quote quality

| Pair | Kraken median spread (pips) | Kraken p10-p90 | Dukascopy median spread (pips) | Kraken quotes over 10x Dukascopy |
|---|---:|---|---:|---:|
| EUR/USD | 0.10 | 0.10 - 0.60 | 0.30 | 0.9% |

### Venue basis (Kraken mid minus Dukascopy mid)

| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 1688 | -4.80 | 1.26 | -4.74 | -4.86 |

### TrueFX control

TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.

| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---|---:|---:|---:|---:|---:|
| EUR/USD | 1818 | +780 / 0.7505 | 1707 | -0.00 | 0.44 | 0.04 | -0.04 |

| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | Kraken vs TrueFX lag (ms) / corr. |
|---|---:|---:|---:|---:|---:|---|
| EUR/USD | 1818 | -4.75 | 1.75 | -4.72 | -4.77 | +1290 / 0.3420 |

On EUR/USD, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is 0.00 pip and the largest standard deviation is 0.44 pip. Two independent feeds sitting on top of each other means the Dukascopy data and the clock alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the Kraken - TrueFX table shows the same offset).

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 4252 | 48 | 3.25 | 4.33 | 4.80 | 100.0% / 100.0% / 97.9% | 671/739 (90.8%) |
| 1000 | 12842 | 13 | 3.00 | 3.84 | 4.20 | 100.0% / 100.0% / 100.0% | 725/739 (98.1%) |
| 3000 | 16573 | 5 | 2.90 | 3.02 | 3.10 | 80.0% / 80.0% / 80.0% | 736/739 (99.6%) |

### Break-even fee by pair and max age

Total fee in pips is the episode's gross; the Kraken fee per leg is the fee at which the episode nets zero with Dukascopy at $35 per $1M (0.0035%). Negative means unprofitable even with free Kraken trades.

| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median (% of notional) | p90 (% of notional) |
|---:|---|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 48 | 3.25 | 4.33 | 0.0266% | 0.0366% |
| 250 | All pairs | 48 | 3.25 | 4.33 | 0.0266% | 0.0366% |
| 1000 | EUR/USD | 13 | 3.00 | 3.84 | 0.0243% | 0.0320% |
| 1000 | All pairs | 13 | 3.00 | 3.84 | 0.0243% | 0.0320% |
| 3000 | EUR/USD | 5 | 2.90 | 3.02 | 0.0233% | 0.0245% |
| 3000 | All pairs | 5 | 2.90 | 3.02 | 0.0233% | 0.0245% |

### Share of episodes profitable at each Kraken FX tier (Dukascopy at $35 per $1M)

| Max age | Pair | Episodes | $0+ (0.20%) | $50K+ (0.16%) | $100K+ (0.12%) | $250K+ (0.08%) | $500K+ (0.04%) | $1M+ (0.02%) | $10M+ (0.01%) | $100M+ (0.001%) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 48 | 0.0% | 0.0% | 0.0% | 0.0% | 2.1% | 81.2% | 100.0% | 100.0% |
| 250 | All pairs | 48 | 0.0% | 0.0% | 0.0% | 0.0% | 2.1% | 81.2% | 100.0% | 100.0% |
| 1000 | EUR/USD | 13 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 92.3% | 100.0% | 100.0% |
| 1000 | All pairs | 13 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 92.3% | 100.0% | 100.0% |
| 3000 | EUR/USD | 5 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 60.0% | 80.0% | 80.0% |
| 3000 | All pairs | 5 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 60.0% | 80.0% | 80.0% |

### Depth: Kraken top-of-book quantity on the side taken

| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | Median (USD) | p90 (USD) | Capped net fx_only_account | Capped net kraken_1m_crypto | Capped net kraken_best_tier |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 48 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 250 | All pairs | 48 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | EUR/USD | 13 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 1000 | All pairs | 13 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | EUR/USD | 5 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
| 3000 | All pairs | 5 | 0 | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | fx_only_account | 48 | $16,150 | $105,531 | -$89,381 | 0 | $0 | n/a |
| 250 | EUR/USD | kraken_1m_crypto | 48 | $16,150 | $12,187 | $3,963 | 39 | $4,148 | n/a |
| 250 | EUR/USD | kraken_best_tier | 48 | $16,150 | $778 | $15,372 | 48 | $15,372 | n/a |
| 250 | All pairs | fx_only_account | 48 | $16,150 | $105,531 | -$89,381 | 0 | $0 | n/a |
| 250 | All pairs | kraken_1m_crypto | 48 | $16,150 | $12,187 | $3,963 | 39 | $4,148 | n/a |
| 250 | All pairs | kraken_best_tier | 48 | $16,150 | $778 | $15,372 | 48 | $15,372 | n/a |
| 1000 | EUR/USD | fx_only_account | 13 | $4,030 | $28,576 | -$24,546 | 0 | $0 | n/a |
| 1000 | EUR/USD | kraken_1m_crypto | 13 | $4,030 | $3,300 | $730 | 12 | $774 | n/a |
| 1000 | EUR/USD | kraken_best_tier | 13 | $4,030 | $211 | $3,819 | 13 | $3,819 | n/a |
| 1000 | All pairs | fx_only_account | 13 | $4,030 | $28,576 | -$24,546 | 0 | $0 | n/a |
| 1000 | All pairs | kraken_1m_crypto | 13 | $4,030 | $3,300 | $730 | 12 | $774 | n/a |
| 1000 | All pairs | kraken_best_tier | 13 | $4,030 | $211 | $3,819 | 13 | $3,819 | n/a |
| 3000 | EUR/USD | fx_only_account | 5 | $1,110 | $10,998 | -$9,888 | 0 | $0 | n/a |
| 3000 | EUR/USD | kraken_1m_crypto | 5 | $1,110 | $1,270 | -$160 | 3 | $128 | n/a |
| 3000 | EUR/USD | kraken_best_tier | 5 | $1,110 | $81 | $1,029 | 4 | $1,035 | n/a |
| 3000 | All pairs | fx_only_account | 5 | $1,110 | $10,998 | -$9,888 | 0 | $0 | n/a |
| 3000 | All pairs | kraken_1m_crypto | 5 | $1,110 | $1,270 | -$160 | 3 | $128 | n/a |
| 3000 | All pairs | kraken_best_tier | 5 | $1,110 | $81 | $1,029 | 4 | $1,035 | n/a |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Gross | fx_only_account net | kraken_1m_crypto net | kraken_best_tier net |
|---|---:|---:|---:|---:|---:|---:|---:|
| -250 ms | 250 | 4144 | 50 | $17,480 | -$92,456 | $4,785 | $16,670 |
| -250 ms | 1000 | 12790 | 16 | $4,870 | -$30,309 | $808 | $4,611 |
| -250 ms | 3000 | 16579 | 6 | $1,480 | -$11,716 | -$44 | $1,383 |
| +250 ms | 250 | 4195 | 49 | $16,350 | -$91,372 | $3,910 | $15,556 |
| +250 ms | 1000 | 12853 | 13 | $4,030 | -$24,546 | $730 | $3,819 |
| +250 ms | 3000 | 16571 | 4 | $1,100 | -$7,692 | $85 | $1,035 |

## 2026-12-07

Input: `research/recordings/2026-12-07` (session, pairs EUR/USD, GBP/USD, USD/CHF, USD/JPY; second leg: Dukascopy).

Command:

```
python -m research.tradable_venue --session "research/recordings/2026-12-07" --max-age-ms 1000 --out research/artifacts/tradable_venue_2026-12-07.json
```

Dukascopy had not published these hours when this was run, so they were skipped: 2026-12-07 11:00 UTC. Crosses cannot appear where Dukascopy has no quote.

### Clock alignment

| Pair | Lag applied (ms) | Correlation | 1-s grid points |
|---|---:|---:|---:|
| EUR/USD | +80 | 0.1498 | 2704 |
| GBP/USD | -30 | 0.3355 | 2703 |
| USD/CHF | +360 | 0.1971 | 2704 |
| USD/JPY | -3060 | 0.0334 | 2704 |

### Quote quality

| Pair | Kraken median spread (pips) | Kraken p10-p90 | Dukascopy median spread (pips) | Kraken quotes over 10x Dukascopy |
|---|---:|---|---:|---:|
| EUR/USD | 0.20 | 0.10 - 0.50 | 0.20 | 0.0% |
| GBP/USD | 0.30 | 0.10 - 0.60 | 0.50 | 0.0% |
| USD/CHF | 1.00 | 0.40 - 1.40 | 0.80 | 0.0% |
| USD/JPY | 429.90 | 429.90 - 440.30 | 0.40 | 100.0% |

Kraken's recorded book is defective for USD/JPY: its quoted spread exceeds ten times Dukascopy's for more than half the quotes, so that pair's lag estimate and cross counts describe the feed, not the market, and are excluded from any conclusion and from every pooled row.

### Venue basis (Kraken mid minus Dukascopy mid)

| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 1299 | -8.14 | 1.10 | -8.21 | -8.06 |
| GBP/USD | 1094 | -6.08 | 0.38 | -5.95 | -6.20 |
| USD/CHF | 1395 | 8.48 | 0.40 | 8.59 | 8.36 |
| USD/JPY | 1517 | 236.95 | 2.78 | 236.01 | 237.90 |

GBP/USD, USD/CHF sit on a near-constant offset from Dukascopy (mean of at least two pips, standard deviation of at most one pip) through the whole sample. The crosses below are that offset, not repeated fleeting dislocations. An offset this stable is more consistent with a venue markup or a feed/recording artifact than with a price that could be picked off, and it needs live simultaneous books to confirm.

### TrueFX control

TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.

| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---|---:|---:|---:|---:|---:|
| EUR/USD | 2887 | -1710 / 0.6465 | 1268 | -0.01 | 0.15 | -0.03 | 0.01 |
| GBP/USD | 2887 | -1720 / 0.5946 | 1114 | -0.01 | 0.18 | -0.01 | -0.01 |
| USD/CHF | 2887 | -1900 / 0.6633 | 1421 | -0.01 | 0.13 | 0.01 | -0.03 |
| USD/JPY | 2887 | -1920 / 0.5785 | 1526 | 0.01 | 0.18 | 0.01 | 0.02 |

| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | Kraken vs TrueFX lag (ms) / corr. |
|---|---:|---:|---:|---:|---:|---|
| EUR/USD | 2887 | -8.12 | 1.04 | -8.37 | -7.87 | +2820 / 0.1637 |
| GBP/USD | 2887 | -6.23 | 0.51 | -5.95 | -6.52 | +2790 / 0.3239 |
| USD/CHF | 2887 | 8.45 | 0.47 | 8.52 | 8.38 | +2800 / 0.3197 |
| USD/JPY | 2887 | 237.85 | 2.81 | 236.72 | 238.98 | -50 / 0.0314 |

On EUR/USD, GBP/USD, USD/CHF, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is 0.01 pip and the largest standard deviation is 0.18 pip. Two independent feeds sitting on top of each other means the Dukascopy data and the clock alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the Kraken - TrueFX table shows the same offset). (USD/JPY left out: Kraken's recorded book is defective there.)

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 4359 | 774 | 7.30 | 8.50 | 10.90 | 100.0% / 100.0% / 89.9% | 745/1726 (43.2%) |
| 1000 | 13962 | 387 | 6.70 | 8.30 | 11.00 | 100.0% / 100.0% / 87.3% | 1041/1726 (60.3%) |
| 3000 | 19275 | 103 | 6.00 | 8.30 | 10.30 | 100.0% / 100.0% / 86.4% | 1148/1726 (66.5%) |

### Break-even fee by pair and max age

Total fee in pips is the episode's gross; the Kraken fee per leg is the fee at which the episode nets zero with Dukascopy at $35 per $1M (0.0035%). Negative means unprofitable even with free Kraken trades.

| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | Break-even Kraken fee per leg, median (% of notional) | p90 (% of notional) |
|---:|---|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 266 | 7.90 | 9.10 | 0.0692% | 0.0803% |
| 250 | GBP/USD | 269 | 5.60 | 6.10 | 0.0396% | 0.0434% |
| 250 | USD/CHF | 239 | 7.70 | 8.32 | 0.0869% | 0.0942% |
| 250 | USD/JPY (defective feed, not pooled) | 204 | 20.60 | 23.67 | 0.1249% | 0.1440% |
| 250 | All pairs (excl. USD/JPY) | 774 | 7.30 | 8.50 | 0.0683% | 0.0904% |
| 1000 | EUR/USD | 123 | 7.80 | 8.88 | 0.0684% | 0.0783% |
| 1000 | GBP/USD | 176 | 5.60 | 6.00 | 0.0396% | 0.0427% |
| 1000 | USD/CHF | 88 | 7.65 | 8.23 | 0.0863% | 0.0931% |
| 1000 | USD/JPY (defective feed, not pooled) | 60 | 20.90 | 23.71 | 0.1267% | 0.1442% |
| 1000 | All pairs (excl. USD/JPY) | 387 | 6.70 | 8.30 | 0.0582% | 0.0880% |
| 3000 | EUR/USD | 30 | 7.65 | 8.91 | 0.0670% | 0.0786% |
| 3000 | GBP/USD | 54 | 5.60 | 5.97 | 0.0396% | 0.0424% |
| 3000 | USD/CHF | 19 | 7.60 | 8.30 | 0.0857% | 0.0939% |
| 3000 | USD/JPY (defective feed, not pooled) | 15 | 20.80 | 23.84 | 0.1261% | 0.1451% |
| 3000 | All pairs (excl. USD/JPY) | 103 | 6.00 | 8.30 | 0.0427% | 0.0876% |

### Share of episodes profitable at each Kraken FX tier (Dukascopy at $35 per $1M)

| Max age | Pair | Episodes | $0+ (0.20%) | $50K+ (0.16%) | $100K+ (0.12%) | $250K+ (0.08%) | $500K+ (0.04%) | $1M+ (0.02%) | $10M+ (0.01%) | $100M+ (0.001%) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 266 | 0.0% | 0.0% | 0.0% | 10.5% | 100.0% | 100.0% | 100.0% | 100.0% |
| 250 | GBP/USD | 269 | 0.0% | 0.0% | 0.0% | 0.0% | 48.0% | 100.0% | 100.0% | 100.0% |
| 250 | USD/CHF | 239 | 0.0% | 0.0% | 0.0% | 84.9% | 100.0% | 100.0% | 100.0% | 100.0% |
| 250 | USD/JPY (defective feed, not pooled) | 204 | 0.0% | 2.5% | 56.4% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 250 | All pairs (excl. USD/JPY) | 774 | 0.0% | 0.0% | 0.0% | 29.8% | 81.9% | 100.0% | 100.0% | 100.0% |
| 1000 | EUR/USD | 123 | 0.0% | 0.0% | 0.0% | 7.3% | 100.0% | 100.0% | 100.0% | 100.0% |
| 1000 | GBP/USD | 176 | 0.0% | 0.0% | 0.0% | 0.0% | 46.6% | 100.0% | 100.0% | 100.0% |
| 1000 | USD/CHF | 88 | 0.0% | 0.0% | 0.0% | 88.6% | 100.0% | 100.0% | 100.0% | 100.0% |
| 1000 | USD/JPY (defective feed, not pooled) | 60 | 0.0% | 0.0% | 56.7% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 1000 | All pairs (excl. USD/JPY) | 387 | 0.0% | 0.0% | 0.0% | 22.5% | 75.7% | 100.0% | 100.0% | 100.0% |
| 3000 | EUR/USD | 30 | 0.0% | 0.0% | 0.0% | 6.7% | 100.0% | 100.0% | 100.0% | 100.0% |
| 3000 | GBP/USD | 54 | 0.0% | 0.0% | 0.0% | 0.0% | 35.2% | 100.0% | 100.0% | 100.0% |
| 3000 | USD/CHF | 19 | 0.0% | 0.0% | 0.0% | 84.2% | 100.0% | 100.0% | 100.0% | 100.0% |
| 3000 | USD/JPY (defective feed, not pooled) | 15 | 0.0% | 0.0% | 53.3% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 3000 | All pairs (excl. USD/JPY) | 103 | 0.0% | 0.0% | 0.0% | 17.5% | 66.0% | 100.0% | 100.0% | 100.0% |

### Depth: Kraken top-of-book quantity on the side taken

| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | Median (USD) | p90 (USD) | Capped net fx_only_account | Capped net kraken_1m_crypto | Capped net kraken_best_tier |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 266 | 266 | 503 | 18,950 | $546 | $20,560 | -$3,333 | $1,311 | $1,878 |
| 250 | GBP/USD | 269 | 269 | 134 | 1,207 | $174 | $1,569 | -$201 | $24 | $51 |
| 250 | USD/CHF | 239 | 239 | 1,963 | 3,958 | $1,963 | $3,958 | -$617 | $355 | $474 |
| 250 | USD/JPY (defective feed, not pooled) | 204 | 204 | 273 | 273 | $273 | $273 | -$45 | $55 | $68 |
| 250 | All pairs (excl. USD/JPY) | 774 | 774 | 323 | 17,888 | $415 | $19,424 | -$4,150 | $1,690 | $2,404 |
| 1000 | EUR/USD | 123 | 123 | 1,406 | 18,879 | $1,527 | $20,486 | -$1,792 | $723 | $1,030 |
| 1000 | GBP/USD | 176 | 176 | 129 | 1,207 | $168 | $1,569 | -$135 | $15 | $34 |
| 1000 | USD/CHF | 88 | 88 | 1,646 | 3,913 | $1,646 | $3,913 | -$221 | $127 | $170 |
| 1000 | USD/JPY (defective feed, not pooled) | 60 | 60 | 273 | 273 | $273 | $273 | -$13 | $17 | $20 |
| 1000 | All pairs (excl. USD/JPY) | 387 | 387 | 270 | 17,933 | $310 | $19,469 | -$2,148 | $866 | $1,234 |
| 3000 | EUR/USD | 30 | 30 | 8,608 | 45,988 | $9,343 | $49,911 | -$543 | $222 | $315 |
| 3000 | GBP/USD | 54 | 54 | 135 | 1,208 | $175 | $1,569 | -$48 | $6 | $12 |
| 3000 | USD/CHF | 19 | 19 | 3,223 | 3,943 | $3,223 | $3,943 | -$59 | $33 | $45 |
| 3000 | USD/JPY (defective feed, not pooled) | 15 | 15 | 273 | 273 | $273 | $273 | -$3 | $4 | $5 |
| 3000 | All pairs (excl. USD/JPY) | 103 | 103 | 480 | 18,252 | $521 | $19,806 | -$650 | $261 | $372 |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | fx_only_account | 266 | $209,390 | $587,634 | -$378,244 | 0 | $0 | -$3,333 |
| 250 | EUR/USD | kraken_1m_crypto | 266 | $209,390 | $67,859 | $141,531 | 266 | $141,531 | $1,311 |
| 250 | EUR/USD | kraken_best_tier | 266 | $209,390 | $4,331 | $205,059 | 266 | $205,059 | $1,878 |
| 250 | GBP/USD | fx_only_account | 269 | $151,840 | $711,330 | -$559,490 | 0 | $0 | -$201 |
| 250 | GBP/USD | kraken_1m_crypto | 269 | $151,840 | $82,144 | $69,696 | 269 | $69,696 | $24 |
| 250 | GBP/USD | kraken_best_tier | 269 | $151,840 | $5,243 | $146,597 | 269 | $146,597 | $51 |
| 250 | USD/CHF | fx_only_account | 239 | $215,753 | $486,365 | -$270,612 | 0 | $0 | -$617 |
| 250 | USD/CHF | kraken_1m_crypto | 239 | $215,753 | $56,165 | $159,588 | 239 | $159,588 | $355 |
| 250 | USD/CHF | kraken_best_tier | 239 | $215,753 | $3,585 | $212,168 | 239 | $212,168 | $474 |
| 250 | USD/JPY (defective feed, not pooled) | fx_only_account | 204 | $251,169 | $415,140 | -$163,971 | 0 | $0 | -$45 |
| 250 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 204 | $251,169 | $47,940 | $203,229 | 204 | $203,229 | $55 |
| 250 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 204 | $251,169 | $3,060 | $248,109 | 204 | $248,109 | $68 |
| 250 | All pairs (excl. USD/JPY) | fx_only_account | 774 | $576,983 | $1,785,330 | -$1,208,347 | 0 | $0 | -$4,150 |
| 250 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 774 | $576,983 | $206,168 | $370,814 | 774 | $370,814 | $1,690 |
| 250 | All pairs (excl. USD/JPY) | kraken_best_tier | 774 | $576,983 | $13,160 | $563,823 | 774 | $563,823 | $2,404 |
| 1000 | EUR/USD | fx_only_account | 123 | $95,960 | $271,698 | -$175,738 | 0 | $0 | -$1,792 |
| 1000 | EUR/USD | kraken_1m_crypto | 123 | $95,960 | $31,375 | $64,585 | 123 | $64,585 | $723 |
| 1000 | EUR/USD | kraken_best_tier | 123 | $95,960 | $2,003 | $93,957 | 123 | $93,957 | $1,030 |
| 1000 | GBP/USD | fx_only_account | 176 | $98,940 | $465,409 | -$366,469 | 0 | $0 | -$135 |
| 1000 | GBP/USD | kraken_1m_crypto | 176 | $98,940 | $53,745 | $45,195 | 176 | $45,195 | $15 |
| 1000 | GBP/USD | kraken_best_tier | 176 | $98,940 | $3,431 | $95,509 | 176 | $95,509 | $34 |
| 1000 | USD/CHF | fx_only_account | 88 | $79,549 | $179,080 | -$99,531 | 0 | $0 | -$221 |
| 1000 | USD/CHF | kraken_1m_crypto | 88 | $79,549 | $20,680 | $58,869 | 88 | $58,869 | $127 |
| 1000 | USD/CHF | kraken_best_tier | 88 | $79,549 | $1,320 | $78,229 | 88 | $78,229 | $170 |
| 1000 | USD/JPY (defective feed, not pooled) | fx_only_account | 60 | $75,007 | $122,100 | -$47,093 | 0 | $0 | -$13 |
| 1000 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 60 | $75,007 | $14,100 | $60,907 | 60 | $60,907 | $17 |
| 1000 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 60 | $75,007 | $900 | $74,107 | 60 | $74,107 | $20 |
| 1000 | All pairs (excl. USD/JPY) | fx_only_account | 387 | $274,449 | $916,186 | -$641,738 | 0 | $0 | -$2,148 |
| 1000 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 387 | $274,449 | $105,800 | $168,648 | 387 | $168,648 | $866 |
| 1000 | All pairs (excl. USD/JPY) | kraken_best_tier | 387 | $274,449 | $6,753 | $267,696 | 387 | $267,696 | $1,234 |
| 3000 | EUR/USD | fx_only_account | 30 | $23,440 | $66,266 | -$42,826 | 0 | $0 | -$543 |
| 3000 | EUR/USD | kraken_1m_crypto | 30 | $23,440 | $7,652 | $15,788 | 30 | $15,788 | $222 |
| 3000 | EUR/USD | kraken_best_tier | 30 | $23,440 | $488 | $22,952 | 30 | $22,952 | $315 |
| 3000 | GBP/USD | fx_only_account | 54 | $30,040 | $142,795 | -$112,755 | 0 | $0 | -$48 |
| 3000 | GBP/USD | kraken_1m_crypto | 54 | $30,040 | $16,490 | $13,550 | 54 | $13,550 | $6 |
| 3000 | GBP/USD | kraken_best_tier | 54 | $30,040 | $1,053 | $28,987 | 54 | $28,987 | $12 |
| 3000 | USD/CHF | fx_only_account | 19 | $17,243 | $38,665 | -$21,422 | 0 | $0 | -$59 |
| 3000 | USD/CHF | kraken_1m_crypto | 19 | $17,243 | $4,465 | $12,778 | 19 | $12,778 | $33 |
| 3000 | USD/CHF | kraken_best_tier | 19 | $17,243 | $285 | $16,958 | 19 | $16,958 | $45 |
| 3000 | USD/JPY (defective feed, not pooled) | fx_only_account | 15 | $18,836 | $30,525 | -$11,689 | 0 | $0 | -$3 |
| 3000 | USD/JPY (defective feed, not pooled) | kraken_1m_crypto | 15 | $18,836 | $3,525 | $15,311 | 15 | $15,311 | $4 |
| 3000 | USD/JPY (defective feed, not pooled) | kraken_best_tier | 15 | $18,836 | $225 | $18,611 | 15 | $18,611 | $5 |
| 3000 | All pairs (excl. USD/JPY) | fx_only_account | 103 | $70,723 | $247,726 | -$177,003 | 0 | $0 | -$650 |
| 3000 | All pairs (excl. USD/JPY) | kraken_1m_crypto | 103 | $70,723 | $28,607 | $42,116 | 103 | $42,116 | $261 |
| 3000 | All pairs (excl. USD/JPY) | kraken_best_tier | 103 | $70,723 | $1,826 | $68,897 | 103 | $68,897 | $372 |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Gross | fx_only_account net | kraken_1m_crypto net | kraken_best_tier net |
|---|---:|---:|---:|---:|---:|---:|---:|
| -250 ms | 250 | 4352 | 770 | $574,282 | -$1,202,198 | $369,135 | $561,187 |
| -250 ms | 1000 | 13928 | 397 | $282,428 | -$656,898 | $173,956 | $275,504 |
| -250 ms | 3000 | 19281 | 103 | $71,084 | -$174,989 | $42,667 | $69,270 |
| +250 ms | 250 | 4307 | 770 | $569,516 | -$1,214,286 | $363,524 | $556,368 |
| +250 ms | 1000 | 13984 | 381 | $271,312 | -$626,146 | $167,675 | $264,697 |
| +250 ms | 3000 | 19256 | 109 | $75,798 | -$184,749 | $45,710 | $73,877 |

## 2026-12-07_bitstamp

Input: `research/recordings/2026-12-07` (session, pairs EUR/USD, GBP/USD; second leg: Bitstamp).

Command:

```
python -m research.tradable_venue --session "research/recordings/2026-12-07" --max-age-ms 1000 --venue-b bitstamp --bitstamp-dir research/recordings_bitstamp --out research/artifacts/tradable_venue_2026-12-07_bitstamp.json
```

Dukascopy had not published these hours when this was run, so they were skipped: 2026-12-07 11:00 UTC. Crosses cannot appear where Dukascopy has no quote.

**Fees are unverified for Bitstamp**, so no fee scenario is applied here; gross and break-even figures only. Kraken and Bitstamp are recorded on the same local clock, so the lag search below is reported but lag 0 is applied.

### Clock alignment

| Pair | Estimated lag (ms, reported only) | Correlation | 1-s grid points | Lag applied (ms) |
|---|---:|---:|---:|---:|
| EUR/USD | +2150 | 0.0673 | 3959 | +0 |
| GBP/USD | +1100 | 0.1804 | 3958 | +0 |

### Quote quality

| Pair | Kraken median spread (pips) | Kraken p10-p90 | Bitstamp median spread (pips) | Kraken quotes over 10x Bitstamp |
|---|---:|---|---:|---:|
| EUR/USD | 0.20 | 0.10 - 0.50 | 0.70 | 0.0% |
| GBP/USD | 0.30 | 0.10 - 0.60 | 14.70 | 0.0% |

### Venue basis (Kraken mid minus Bitstamp mid)

| Pair | Joins | Mean Kraken - Bitstamp (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 2160 | 1.20 | 1.68 | 0.22 | 2.19 |
| GBP/USD | 938 | 0.98 | 0.70 | 0.94 | 1.01 |

### TrueFX control

TrueFX is recorded on the same local clock as Kraken. If Dukascopy's prices and the clock alignment are right, TrueFX minus Dukascopy should be close to zero with little spread.

| Pair | TrueFX quotes | TrueFX vs Dukascopy lag (ms) / corr. | Joins | Mean TrueFX - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---|---:|---:|---:|---:|---:|
| EUR/USD | 2887 | -1710 / 0.6465 | 1268 | -0.01 | 0.15 | -0.03 | 0.01 |
| GBP/USD | 2887 | -1720 / 0.5946 | 1114 | -0.01 | 0.18 | -0.01 | -0.01 |

| Pair | Joins | Mean Kraken - TrueFX (pips) | Std dev | First half | Second half | Kraken vs TrueFX lag (ms) / corr. |
|---|---:|---:|---:|---:|---:|---|
| EUR/USD | 2887 | -8.12 | 1.04 | -8.37 | -7.87 | +2820 / 0.1637 |
| GBP/USD | 2887 | -6.23 | 0.51 | -5.95 | -6.52 | +2790 / 0.3239 |

On EUR/USD, GBP/USD, TrueFX and Dukascopy agree to about 0.1 pip: the largest mean difference is 0.01 pip and the largest standard deviation is 0.18 pip. Two independent feeds sitting on top of each other means the Dukascopy data and the clock alignment are sound, so the offset seen in the venue-basis table belongs to Kraken (the Kraken - TrueFX table shows the same offset).

### Three-way basis: Kraken vs Bitstamp vs Dukascopy

| Pair | Kraken - Bitstamp (pips) | Std dev | Kraken - Dukascopy | Std dev | Bitstamp - Dukascopy | Std dev | Kraken / Bitstamp lag vs Dukascopy (ms) |
|---|---:|---:|---:|---:|---:|---:|---|
| EUR/USD | 1.20 | 1.68 | -8.14 | 1.10 | -8.67 | 1.65 | +80 / -2020 |
| GBP/USD | 0.98 | 0.70 | -6.08 | 0.38 | -6.98 | 0.73 | -30 / -1500 |

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 1502 | 183 | 2.00 | 3.90 | 5.00 | 96.7% / 95.6% / 88.5% | 56/1550 (3.6%) |
| 1000 | 4346 | 84 | 1.30 | 3.45 | 4.80 | 97.6% / 94.0% / 77.4% | 71/1550 (4.6%) |
| 3000 | 5824 | 28 | 0.20 | 2.12 | 3.10 | 89.3% / 82.1% / 67.9% | 78/1550 (5.0%) |

### Break-even fee by pair and max age

Total fee in pips (both legs together) at which the episode nets zero, from its gross; the percentage columns are the same figure as a share of leg notional. No fee scenario (Bitstamp fees unverified).

| Max age | Pair | Episodes | Break-even total fee, median (pips) | p90 (pips) | Median (% of notional, both legs) | p90 (% of notional) |
|---:|---|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 183 | 2.00 | 3.90 | 0.0184% | 0.0359% |
| 250 | GBP/USD | 0 | n/a | n/a | n/a | n/a |
| 250 | All pairs | 183 | 2.00 | 3.90 | 0.0184% | 0.0359% |
| 1000 | EUR/USD | 84 | 1.30 | 3.45 | 0.0120% | 0.0318% |
| 1000 | GBP/USD | 0 | n/a | n/a | n/a | n/a |
| 1000 | All pairs | 84 | 1.30 | 3.45 | 0.0120% | 0.0318% |
| 3000 | EUR/USD | 28 | 0.20 | 2.12 | 0.0018% | 0.0195% |
| 3000 | GBP/USD | 0 | n/a | n/a | n/a | n/a |
| 3000 | All pairs | 28 | 0.20 | 2.12 | 0.0018% | 0.0195% |

### Depth: Kraken top-of-book quantity on the side taken

| Max age | Pair | Episodes | With depth | Median qty taken (base units) | p90 (base units) | Median (USD) | p90 (USD) |
|---:|---|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | 183 | 183 | 1,214 | 45,678 | $1,318 | $49,600 |
| 250 | GBP/USD | 0 | 0 | n/a | n/a | n/a | n/a |
| 250 | All pairs | 183 | 183 | 1,214 | 45,678 | $1,318 | $49,600 |
| 1000 | EUR/USD | 84 | 84 | 1,382 | 46,050 | $1,501 | $50,000 |
| 1000 | GBP/USD | 0 | 0 | n/a | n/a | n/a | n/a |
| 1000 | All pairs | 84 | 84 | 1,382 | 46,050 | $1,501 | $50,000 |
| 3000 | EUR/USD | 28 | 28 | 928 | 24,670 | $1,008 | $26,787 |
| 3000 | GBP/USD | 0 | 0 | n/a | n/a | n/a | n/a |
| 3000 | All pairs | 28 | 28 | 928 | 24,670 | $1,008 | $26,787 |

### Gross by pair and max age

| Max age | Pair | Episodes | Gross |
|---:|---|---:|---:|
| 250 | EUR/USD | 183 | $35,300 |
| 250 | GBP/USD | 0 | $0 |
| 250 | All pairs | 183 | $35,300 |
| 1000 | EUR/USD | 84 | $12,660 |
| 1000 | GBP/USD | 0 | $0 |
| 1000 | All pairs | 84 | $12,660 |
| 3000 | EUR/USD | 28 | $1,700 |
| 3000 | GBP/USD | 0 | $0 |
| 3000 | All pairs | 28 | $1,700 |

## Caveats

- Totals treat every episode as a separate $1M trade. They are not a portfolio return: episodes can overlap in time, and the same capital cannot fund all of them.
- A persistent one-sided cross is a venue basis, not a fleeting dislocation. Harvesting it assumes balances on both venues and ignores capital-transfer, withdrawal and counterparty frictions, which are outside this measurement.
- The session's Kraken recording carries one book level per side, sometimes only tens of units, so the capped net values that thin recorded size (typically a few hundred dollars, not $1M). Read it as a direction check only; it is not a fill estimate. Dukascopy and Bitstamp volumes are carried but never cap size.
- Kraken's lower FX tiers need crypto trading volume (fiat/fiat trades do not count), so the tier results say what an account with that volume would pay, not that such volume is easy to reach.
- Dukascopy ticks are aggregated quote updates rather than every order-book change, so a 250 ms max age rejects most joins by construction. One-second and three-second ages are the meaningful settings for this feed.
- The clock lag is estimated, not observed. The +/-250 ms rerun shows how sensitive the counts are; a larger true offset would change them further.
- The old-detector overlap maps each Kraken-vs-TrueFX gap to the Kraken side and asks whether an executable cross existed within +/-1 s in the same direction. It is a share of old detections, not of old episodes or their P&L.
- Bitstamp fees are unverified; the Bitstamp sections report gross and break-even figures only.

## Reproduction

This markdown is rendered from the per-input JSON artifacts, which are written by the commands printed in each section. Regenerate it with:

```
python -m research.tradable_venue --summary --out research/paper/TRADABLE_VENUE_RESULTS.md
```
