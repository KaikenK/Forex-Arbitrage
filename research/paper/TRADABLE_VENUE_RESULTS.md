# Tradable-venue cross analysis: Kraken vs Dukascopy

This replaces the paper's Kraken-vs-TrueFX comparison. TrueFX is an indicative feed, so its "gaps" are not executable. Here the second leg is Dukascopy, whose bid/ask can be traded, and a cross exists only when one venue's bid exceeds the other venue's ask.

**Method.** Kraken timestamps are local receive times and Dukascopy timestamps are server times. The per-pair clock lag is the shift applied to Dukascopy that maximises the correlation of 1-second mid changes (search -5000..+5000 ms, 10 ms steps), with a +/-250 ms sensitivity run. Quotes are joined as-of every quote update and both must be younger than the max age (250, 1000 and 3000 ms are run). Crosses are grouped into episodes of the same pair and direction no more than 3000 ms apart, and each episode is valued once at its first observation. Persistence at +1, +2 and +5 s re-joins with a fixed 3 s window, so it measures whether the cross is still there rather than whether a quote happened to arrive just before the horizon.

**Fees are ASSUMED and must be verified by the authors.** Retail: Kraken 0.20% per leg, Dukascopy 0.0035% per leg (~$35 per $1M). Institutional: both 0.0005% per leg (~$5 per $1M). Notional is $1M of the base currency. The capped net uses Kraken's recorded top-of-book quantity, where depth exists. No latency, slippage or fill rejection is modelled.

## Headline

- **2026-11-17** (max age 1000 ms): 449 episodes, gross $214,864, retail net -$830,525, institutional net $209,727.
- **busy-eurusd-2026-11-26** (max age 1000 ms): 163 episodes, gross $27,470, retail net -$336,831, institutional net $25,680.
- **us-jobs-report-2026-12-04** (max age 1000 ms): 13 episodes, gross $4,030, retail net -$24,546, institutional net $3,890.

Retail fees (0.20% per leg on Kraken) exceed the measured gap on every input, so nothing here is profitable at retail. Institutional fees leave a positive gross-minus-fee figure, but the crosses come from a near-constant venue basis rather than repeated fleeting dislocations (see the venue-basis section for each input), so that figure is not evidence of a harvestable retail arbitrage.

## 2026-11-17

Input: `C:\dev\Forex-Arbitrage\research\recordings\2026-11-17` (session, pairs EUR/USD, GBP/USD, USD/CHF, USD/JPY).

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

Kraken's recorded book is defective for USD/JPY: its quoted spread exceeds ten times Dukascopy's for more than half the quotes, so that pair's lag estimate and cross counts describe the feed, not the market, and are excluded from any conclusion.

### Venue basis (Kraken mid minus Dukascopy mid)

| Pair | Joins | Mean Kraken - Dukascopy (pips) | Std dev | First half | Second half |
|---|---:|---:|---:|---:|---:|
| EUR/USD | 708 | -3.70 | 0.24 | -3.64 | -3.76 |
| GBP/USD | 651 | -4.82 | 0.32 | -4.80 | -4.84 |
| USD/CHF | 642 | 6.22 | 0.39 | 6.41 | 6.04 |
| USD/JPY | 784 | -95.40 | 12.20 | -97.57 | -93.22 |

EUR/USD, GBP/USD, USD/CHF sit on a near-constant offset from Dukascopy (mean of at least two pips, standard deviation of at most one pip) through the whole sample. The crosses below are that offset, not repeated fleeting dislocations. An offset this stable is more consistent with a venue markup or a feed/recording artifact than with a price that could be picked off, and it needs live simultaneous books to confirm.

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 1815 | 574 | 4.40 | 5.60 | 6.90 | 100.0% / 100.0% / 76.1% | 147/292 (50.3%) |
| 1000 | 6076 | 449 | 4.50 | 5.60 | 6.70 | 100.0% / 100.0% / 76.2% | 223/292 (76.4%) |
| 3000 | 8796 | 202 | 4.60 | 5.60 | 6.60 | 100.0% / 100.0% / 79.2% | 259/292 (88.7%) |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | retail | 187 | $64,700 | $418,763 | -$354,063 | 0 | $0 | -$388 |
| 250 | EUR/USD | institutional | 187 | $64,700 | $2,058 | $62,642 | 187 | $62,642 | $66 |
| 250 | GBP/USD | retail | 197 | $85,270 | $529,564 | -$444,294 | 0 | $0 | -$281 |
| 250 | GBP/USD | institutional | 197 | $85,270 | $2,602 | $82,668 | 197 | $82,668 | $49 |
| 250 | USD/CHF | retail | 190 | $122,207 | $386,650 | -$264,443 | 0 | $0 | -$449 |
| 250 | USD/CHF | institutional | 190 | $122,207 | $1,900 | $120,307 | 190 | $120,307 | $214 |
| 250 | USD/JPY | retail | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 250 | USD/JPY | institutional | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 1000 | EUR/USD | retail | 133 | $46,180 | $297,835 | -$251,655 | 0 | $0 | -$259 |
| 1000 | EUR/USD | institutional | 133 | $46,180 | $1,464 | $44,716 | 133 | $44,716 | $44 |
| 1000 | GBP/USD | retail | 160 | $69,430 | $430,095 | -$360,665 | 0 | $0 | -$218 |
| 1000 | GBP/USD | institutional | 160 | $69,430 | $2,113 | $67,317 | 160 | $67,317 | $37 |
| 1000 | USD/CHF | retail | 156 | $99,254 | $317,460 | -$218,206 | 0 | $0 | -$356 |
| 1000 | USD/CHF | institutional | 156 | $99,254 | $1,560 | $97,694 | 156 | $97,694 | $175 |
| 1000 | USD/JPY | retail | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 1000 | USD/JPY | institutional | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 3000 | EUR/USD | retail | 58 | $20,320 | $129,880 | -$109,560 | 0 | $0 | -$85 |
| 3000 | EUR/USD | institutional | 58 | $20,320 | $638 | $19,682 | 58 | $19,682 | $15 |
| 3000 | GBP/USD | retail | 67 | $29,480 | $180,103 | -$150,623 | 0 | $0 | -$51 |
| 3000 | GBP/USD | institutional | 67 | $29,480 | $885 | $28,595 | 67 | $28,595 | $9 |
| 3000 | USD/CHF | retail | 77 | $49,424 | $156,695 | -$107,271 | 0 | $0 | -$181 |
| 3000 | USD/CHF | institutional | 77 | $49,424 | $770 | $48,654 | 77 | $48,654 | $88 |
| 3000 | USD/JPY | retail | 0 | $0 | $0 | $0 | 0 | $0 | n/a |
| 3000 | USD/JPY | institutional | 0 | $0 | $0 | $0 | 0 | $0 | n/a |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Retail net | Institutional net |
|---|---:|---:|---:|---:|---:|
| -250 ms | 250 | 1847 | 586 | -$1,073,664 | $272,838 |
| -250 ms | 1000 | 6056 | 447 | -$822,640 | $210,068 |
| -250 ms | 3000 | 8798 | 205 | -$374,046 | $97,673 |
| +250 ms | 250 | 1782 | 579 | -$1,064,377 | $270,711 |
| +250 ms | 1000 | 6085 | 458 | -$841,230 | $214,972 |
| +250 ms | 3000 | 8821 | 202 | -$370,407 | $95,682 |

## busy-eurusd-2026-11-26

Input: `arbex-web\public\replays\busy-eurusd-2026-11-26.json` (replay, pairs EUR/USD).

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

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 1027 | 287 | 1.60 | 2.20 | 2.80 | 100.0% / 100.0% / 88.5% | 156/345 (45.2%) |
| 1000 | 3539 | 163 | 1.60 | 2.20 | 2.60 | 100.0% / 100.0% / 84.0% | 272/345 (78.8%) |
| 3000 | 5151 | 52 | 1.65 | 2.39 | 2.60 | 100.0% / 100.0% / 86.5% | 317/345 (91.9%) |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | retail | 287 | $47,920 | $641,432 | -$593,512 | 0 | $0 | n/a |
| 250 | EUR/USD | institutional | 287 | $47,920 | $3,152 | $44,768 | 287 | $44,768 | n/a |
| 1000 | EUR/USD | retail | 163 | $27,470 | $364,301 | -$336,831 | 0 | $0 | n/a |
| 1000 | EUR/USD | institutional | 163 | $27,470 | $1,790 | $25,680 | 163 | $25,680 | n/a |
| 3000 | EUR/USD | retail | 52 | $8,930 | $116,218 | -$107,288 | 0 | $0 | n/a |
| 3000 | EUR/USD | institutional | 52 | $8,930 | $571 | $8,359 | 52 | $8,359 | n/a |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Retail net | Institutional net |
|---|---:|---:|---:|---:|---:|
| -250 ms | 250 | 1043 | 293 | -$605,565 | $46,062 |
| -250 ms | 1000 | 3560 | 170 | -$351,176 | $26,903 |
| -250 ms | 3000 | 5140 | 48 | -$98,940 | $7,813 |
| +250 ms | 250 | 1052 | 282 | -$582,933 | $44,223 |
| +250 ms | 1000 | 3494 | 166 | -$342,847 | $26,337 |
| +250 ms | 3000 | 5137 | 52 | -$107,198 | $8,449 |

## us-jobs-report-2026-12-04

Input: `arbex-web\public\replays\us-jobs-report-2026-12-04.json` (replay, pairs EUR/USD).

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

### Executable crosses and episodes

| Max age (ms) | Crosses | Episodes | Median pips | p90 pips | Max pips | Persists 1s / 2s / 5s | Old gaps matched |
|---:|---:|---:|---:|---:|---:|---|---:|
| 250 | 4252 | 48 | 3.25 | 4.33 | 4.80 | 100.0% / 100.0% / 97.9% | 671/739 (90.8%) |
| 1000 | 12842 | 13 | 3.00 | 3.84 | 4.20 | 100.0% / 100.0% / 100.0% | 725/739 (98.1%) |
| 3000 | 16573 | 5 | 2.90 | 3.02 | 3.10 | 80.0% / 80.0% / 80.0% | 736/739 (99.6%) |

### Gross, costs and net by pair, fee scenario and max age

| Max age | Pair | Scenario | Episodes | Gross | Costs | Net | Profitable | Net of profitable | Capped net |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 250 | EUR/USD | retail | 48 | $16,150 | $105,531 | -$89,381 | 0 | $0 | n/a |
| 250 | EUR/USD | institutional | 48 | $16,150 | $519 | $15,631 | 48 | $15,631 | n/a |
| 1000 | EUR/USD | retail | 13 | $4,030 | $28,576 | -$24,546 | 0 | $0 | n/a |
| 1000 | EUR/USD | institutional | 13 | $4,030 | $140 | $3,890 | 13 | $3,890 | n/a |
| 3000 | EUR/USD | retail | 5 | $1,110 | $10,998 | -$9,888 | 0 | $0 | n/a |
| 3000 | EUR/USD | institutional | 5 | $1,110 | $54 | $1,056 | 4 | $1,057 | n/a |

### Clock sensitivity (applied lag +/-250 ms)

| Clock shift | Max age (ms) | Crosses | Episodes | Retail net | Institutional net |
|---|---:|---:|---:|---:|---:|
| -250 ms | 250 | 4144 | 50 | -$92,456 | $16,940 |
| -250 ms | 1000 | 12790 | 16 | -$30,309 | $4,697 |
| -250 ms | 3000 | 16579 | 6 | -$11,716 | $1,415 |
| +250 ms | 250 | 4195 | 49 | -$91,372 | $15,821 |
| +250 ms | 1000 | 12853 | 13 | -$24,546 | $3,890 |
| +250 ms | 3000 | 16571 | 4 | -$7,692 | $1,057 |

## Caveats

- Totals treat every episode as a separate $1M trade. They are not a portfolio return: episodes can overlap in time, and the same capital cannot fund all of them.
- A persistent one-sided cross is a venue basis, not a fleeting dislocation. Harvesting it assumes balances on both venues and ignores capital-transfer, withdrawal and counterparty frictions, which are outside this measurement.
- The session's Kraken recording carries one book level per side, sometimes only tens of units, so the capped net values that thin recorded size (typically a few hundred dollars, not $1M). Read it as a direction check only; it is not a fill estimate. Dukascopy volumes are carried but never cap size.
- Dukascopy ticks are aggregated quote updates rather than every order-book change, so a 250 ms max age rejects most joins by construction. One-second and three-second ages are the meaningful settings for this feed.
- The clock lag is estimated, not observed. The +/-250 ms rerun shows how sensitive the counts are; a larger true offset would change them further.
- The old-detector overlap maps each Kraken-vs-TrueFX gap to the Kraken side and asks whether an executable Kraken-vs-Dukascopy cross existed within +/-1 s in the same direction. It is a share of old detections, not of old episodes or their P&L.
- Fee figures are assumptions from the task brief and have not been checked against live schedules.

## Reproduction

This markdown is rendered from the three per-input JSON artifacts above, which are written by the commands printed in each section. Regenerate it with:

```
python -m research.tradable_venue --summary --out research/paper/TRADABLE_VENUE_RESULTS.md
```
