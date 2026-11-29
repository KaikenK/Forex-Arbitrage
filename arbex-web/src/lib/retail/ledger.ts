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
}

/** About $5 per $1M per leg: a typical professional (prime-broker / ECN) FX commission. An assumption, labelled as one. */
export const PRO_FEE = 0.000005;
/** Kraken's entry-tier fee on its FX pairs, per leg (research notes, checked 26 Nov 2026). */
export const RETAIL_KRAKEN_FEE = 0.002;
export const SCENARIOS = {
  professional: { krakenFee: PRO_FEE, otherFee: PRO_FEE, label: 'At professional costs', note: 'about $5 per $1M per leg' },
  retail: { krakenFee: RETAIL_KRAKEN_FEE, otherFee: PRO_FEE, label: 'At retail Kraken fees', note: '0.20% per Kraken leg' },
} as const;

// Headline = value of the gaps found (the unusual part above the venues' usual offset), owner's choice 29 Nov.
export const DEFAULT_SETTINGS: LedgerSettings = { notional: 1_000_000, krakenFee: PRO_FEE, otherFee: PRO_FEE, basis: 'unusual' };
export const KRAKEN_PRESETS: [number, string][] = [[PRO_FEE, '0.0005% (professional)'], [0.001, '0.10%'], [RETAIL_KRAKEN_FEE, '0.20% (Kraken retail)'], [0, '0%']];
export const NOTIONALS: [number, string][] = [[100_000, '100k'], [1_000_000, '1M'], [10_000_000, '10M']];
export const SETTINGS_KEY = 'arbex-ledger-v2';

const legFee = (venue: string, s: LedgerSettings) => (venue === 'kraken' ? s.krakenFee : s.otherFee);

export interface TradeValue { gross: number; costs: number; net: number }

export function tradeValue(e: LedgerEpisode, s: LedgerSettings): TradeValue {
  const perUnit = s.basis === 'quoted' ? e.gross_usd_per_unit : e.unusual_usd_per_unit;
  const gross = perUnit * s.notional;
  const costs = e.notional_usd_per_unit * s.notional * (legFee(e.buy_venue, s) + legFee(e.sell_venue, s));
  return { gross, costs, net: gross - costs };
}

export interface LedgerSummary {
  trades: number; gross: number; costs: number; net: number; profitable: number;
  /** fee per leg (fraction) at which the median trade would break even, both legs charged alike */
  breakEvenFee: number | null;
  series: { t: number; gross: number; costs: number; net: number }[];   // cumulative, oldest first
}

export function summarise(episodes: LedgerEpisode[], s: LedgerSettings): LedgerSummary {
  const sorted = episodes.slice().sort((a, b) => a.start_ms - b.start_ms);
  let gross = 0, costs = 0, net = 0, profitable = 0;
  const series: LedgerSummary['series'] = [];
  const be: number[] = [];
  for (const e of sorted) {
    const v = tradeValue(e, s);
    gross += v.gross; costs += v.costs; net += v.net;
    if (v.net > 0) profitable++;
    series.push({ t: e.start_ms, gross, costs, net });
    const perUnit = s.basis === 'quoted' ? e.gross_usd_per_unit : e.unusual_usd_per_unit;
    if (e.notional_usd_per_unit > 0) be.push(perUnit / e.notional_usd_per_unit / 2);
  }
  be.sort((a, b) => a - b);
  return { trades: sorted.length, gross, costs, net, profitable, breakEvenFee: be.length ? be[Math.floor(be.length / 2)] : null, series };
}

export const usd = (v: number, digits = 0) => {
  const sign = v < 0 ? '−' : '';
  return `${sign}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
};
export const feeText = (f: number) => `${(f * 100).toFixed(f !== 0 && f < 0.0001 ? 4 : 2)}%`;
