// Hypothetical P&L under IDEAL execution (owner's specification, 29 Nov 2026). Mirrors
// backend/server/paper_ledger.py: each gap is taken once, at its first detection, at exactly the bid and
// ask seen then; no latency, slippage, partial fills or orders. Fees are linear, so they are applied here
// and the controls recompute instantly.
import type { LedgerEpisode } from './api';

export type GrossBasis = 'quoted' | 'unusual';
export interface LedgerSettings {
  notional: number;      // units of the base currency per trade
  krakenFee: number;     // fraction of notional per Kraken leg (0.002 = 0.20%)
  otherFee: number;      // fraction per leg at the other venue (an assumed institutional cost)
  basis: GrossBasis;     // gross at the exact quoted prices, or on the detected (unusual) gap only
  /** count gaps that look like a lagging venue (owner's choice 4 Dec 2026: left out by default) */
  includeLagged: boolean;
}

// Owner's choice (29 Nov): the demo shows what the detected gaps make, after ONE assumed trading fee, the
// same at both venues and shown on screen as an assumption. Default $5 per $1M traded per leg.
export const DEFAULT_FEE_PER_MILLION = 5;
export const FEE_PRESETS: [number, string][] = [[0, '$0'], [2, '$2'], [5, '$5'], [10, '$10']];   // per $1M per leg
export const feeFromPerMillion = (dollars: number) => dollars / 1_000_000;
export const feePerMillion = (s: LedgerSettings) => s.krakenFee * 1_000_000;

// Value = the unusual part of each gap (above the venues' permanent 2-4 pip offset), owner's choice 29 Nov.
export const DEFAULT_SETTINGS: LedgerSettings = {
  notional: 1_000_000, krakenFee: feeFromPerMillion(DEFAULT_FEE_PER_MILLION), otherFee: feeFromPerMillion(DEFAULT_FEE_PER_MILLION), basis: 'unusual',
  includeLagged: false,
};
export const NOTIONALS: [number, string][] = [[100_000, '$100k'], [1_000_000, '$1M'], [10_000_000, '$10M']];
export const SETTINGS_KEY = 'arbex-ledger-v3';

const legFee = (venue: string, s: LedgerSettings) => (venue === 'kraken' ? s.krakenFee : s.otherFee);

export interface TradeValue { gross: number; costs: number; net: number }

export function tradeValue(e: LedgerEpisode, s: LedgerSettings): TradeValue {
  const perUnit = s.basis === 'quoted' ? e.gross_usd_per_unit : e.unusual_usd_per_unit;
  const gross = perUnit * s.notional;
  const costs = e.notional_usd_per_unit * s.notional * (legFee(e.buy_venue, s) + legFee(e.sell_venue, s));
  return { gross, costs, net: gross - costs };
}

export interface LedgerSummary {
  /** gaps taken (worth more than their fees) and gaps skipped (too small), out of `detected` */
  trades: number; skipped: number; detected: number;
  gross: number; costs: number; net: number; profitable: number;
  /** fee per leg (fraction) at which the median trade would break even, both legs charged alike */
  breakEvenFee: number | null;
  series: { t: number; gross: number; costs: number; net: number }[];   // cumulative, oldest first
  /** the part of `net` (and how many trades) from gaps found 15 min before to 10 min after a big release,
   *  when one venue often lags the other: shown separately, never hidden or removed */
  releaseNet: number; releaseTrades: number;
  /** gaps that looked like a lagging venue and were left out, and what they would have added */
  lagged: number; laggedNet: number;
}

/** Left out of the money: the gap looks like one venue still showing an old price (and they are not counted). */
export const isLagged = (e: LedgerEpisode, s: LedgerSettings) => !!e.lag && !s.includeLagged;

/**
 * The trading rule (owner's choice, 3 Dec 2026): a gap is taken only if it is worth more than its fees.
 * Both are known the moment the gap is found (its size at first detection and the fee setting), so this
 * is a decision made at detection time, not hindsight. Smaller gaps are skipped and counted. Gaps that
 * look like a lagging venue (backend paper_ledger.flag_lags) are left out unless the owner counts them.
 */
export const isTaken = (e: LedgerEpisode, s: LedgerSettings) => !isLagged(e, s) && tradeValue(e, s).net > 0;

export function summarise(episodes: LedgerEpisode[], s: LedgerSettings): LedgerSummary {
  const sorted = episodes.slice().sort((a, b) => a.start_ms - b.start_ms);
  let gross = 0, costs = 0, net = 0, profitable = 0, skipped = 0, releaseNet = 0, releaseTrades = 0, lagged = 0, laggedNet = 0;
  const series: LedgerSummary['series'] = [];
  const be: number[] = [];
  for (const e of sorted) {
    const v = tradeValue(e, s);
    if (isLagged(e, s)) { lagged++; laggedNet += Math.max(0, v.net); continue; }
    if (v.net <= 0) { skipped++; continue; }
    gross += v.gross; costs += v.costs; net += v.net;
    if (v.net > 0) profitable++;
    if (e.release) { releaseNet += v.net; releaseTrades++; }
    series.push({ t: e.start_ms, gross, costs, net });
    const perUnit = s.basis === 'quoted' ? e.gross_usd_per_unit : e.unusual_usd_per_unit;
    if (e.notional_usd_per_unit > 0) be.push(perUnit / e.notional_usd_per_unit / 2);
  }
  be.sort((a, b) => a - b);
  return { trades: sorted.length - skipped - lagged, skipped, detected: sorted.length, gross, costs, net, profitable,
    breakEvenFee: be.length ? be[Math.floor(be.length / 2)] : null, series, releaseNet, releaseTrades, lagged, laggedNet };
}

export const usd = (v: number, digits = 0) => {
  const sign = v < 0 ? '−' : '';
  return `${sign}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
};
export const feeText = (f: number) => `${(f * 100).toFixed(f !== 0 && f < 0.0001 ? 4 : 2)}%`;
