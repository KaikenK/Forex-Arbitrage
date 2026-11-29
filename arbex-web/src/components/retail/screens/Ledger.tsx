'use client';

// Hypothetical P&L (ideal execution) for the Market and Opportunities screens. Values come from
// /ui/ledger (one trade per gap episode, priced at the bid and ask seen at its first detection) with
// the fees and notional chosen here applied in the browser (lib/retail/ledger.ts).
import Link from 'next/link';
import { useMemo, useState } from 'react';
import { useRetail } from '@/lib/retail/store';
import type { LedgerEpisode } from '@/lib/retail/api';
import { KRAKEN_PRESETS, NOTIONALS, feeText, summarise, tradeValue, usd, type LedgerSettings } from '@/lib/retail/ledger';
import { CumulativePnl } from '../charts';
import { Chip, GLOSS, Term, fmtPrice, hhmm } from '../ui';
import { useNow } from './Market';

export const HYPO_NOTE = 'Hypothetical. Assumes instant execution at the bid and ask seen when the gap was detected, with no delay, price movement, slippage or partial fills. No orders are placed or simulated.';
const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
const notionalText = (n: number) => (n >= 1_000_000 ? `${n / 1_000_000}M` : `${n / 1000}k`);

const utcDayStart = (now: number) => { const d = new Date(now); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()); };

/** Today's hypothetical trades (UTC day), optionally for one pair, with the summary at the chosen fees. */
export function useLedger(pair?: string) {
  const all = useRetail((s) => s.ledger);
  const settings = useRetail((s) => s.ledgerSettings);
  const detections = useRetail((s) => s.ledgerDetections);
  const now = useNow(10_000);
  const dayStart = now ? utcDayStart(now) : 0;
  const episodes = useMemo(() => all.filter((e) => e.start_ms >= dayStart && (!pair || e.pair === pair)), [all, dayStart, pair]);
  const summary = useMemo(() => summarise(episodes, settings), [episodes, settings]);
  return { episodes, summary, settings, detections, dayStart, now };
}

export function verdict(s: ReturnType<typeof summarise>, st: LedgerSettings) {
  if (!s.trades) return 'No price gaps yet today.';
  const be = s.breakEvenFee;
  return `Before costs: ${usd(s.gross)}. After ${feeText(st.krakenFee)} Kraken fees and ${feeText(st.otherFee)} at the other venue: ${usd(s.net)}. `
    + `${s.profitable.toLocaleString()} of ${s.trades.toLocaleString()} gaps would have paid.`
    + (be != null && s.profitable < s.trades ? ` A typical gap pays only if fees are below about ${feeText(be)} per leg.` : '');
}

/** Market screen: today's totals at the chosen fees. */
export function PnlCard() {
  const { summary: s, settings: st } = useLedger();
  return (
    <div className="card">
      <div className="card-head"><div><h3>Hypothetical P&amp;L today</h3><p className="lead">If every price gap had been taken once, at {notionalText(st.notional)} a trade, under ideal execution.</p></div><Chip>Hypothetical</Chip></div>
      <div className="grid" style={{ gridTemplateColumns: 'repeat(3, 1fr)', gap: 10, margin: '4px 0 12px' }}>
        {([['Gross', s.gross, 'up'], ['Costs', -s.costs, 'down'], ['Net', s.net, s.net >= 0 ? 'up' : 'down']] as const).map(([k, v, t]) => (
          <div key={k} style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}>
            <div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>{k}</div>
            <div className="num" style={{ fontSize: 20, fontWeight: 700, color: `var(--${t})` }}>{usd(v)}</div></div>))}
      </div>
      <p className="small" style={{ color: 'var(--text-2)', margin: '0 0 8px' }}>{verdict(s, st)}</p>
      <p className="small muted" style={{ margin: '0 0 12px' }}>{HYPO_NOTE}</p>
      <Link className="btn full" href="/opportunities#pnl">Change fees and see every trade →</Link>
    </div>
  );
}

function Seg<T extends string | number>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return <div className="tabs">{options.map(([v, label]) => <button key={String(v)} className={`tab ${v === value ? 'on' : ''}`} onClick={() => onChange(v)}>{label}</button>)}</div>;
}

function PercentInput({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  const [text, setText] = useState<string | null>(null);
  return (
    <input aria-label={label} inputMode="decimal" value={text ?? String(+(value * 100).toFixed(4))} style={{ width: 90 }}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => { const v = Number(text); if (text != null && Number.isFinite(v) && v >= 0 && v <= 5) onChange(v / 100); setText(null); }}
      onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }} />
  );
}

function Settings() {
  const st = useRetail((s) => s.ledgerSettings);
  const set = useRetail((s) => s.setLedgerSettings);
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Trade size (base currency)</div>
        <Seg value={st.notional} options={NOTIONALS} onChange={(notional) => set({ notional })} /></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Kraken fee per leg</div>
        <div className="row" style={{ flexWrap: 'wrap' }}><Seg value={st.krakenFee} options={KRAKEN_PRESETS} onChange={(krakenFee) => set({ krakenFee })} />
          <span className="small muted">or</span><span className="field" style={{ margin: 0 }}><PercentInput label="Kraken fee, percent" value={st.krakenFee} onChange={(krakenFee) => set({ krakenFee })} /></span><span className="small muted">%</span></div></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Other venue fee per leg</div>
        <div className="row"><span className="field" style={{ margin: 0 }}><PercentInput label="Other venue fee, percent" value={st.otherFee} onChange={(otherFee) => set({ otherFee })} /></span><span className="small muted">% · TrueFX itself cannot be traded; this is an assumed institutional cost</span></div></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Gross based on</div>
        <Seg value={st.basis} options={[['quoted', 'Exact quoted prices'], ['unusual', 'Unusual part only']]} onChange={(basis) => set({ basis })} />
        <div className="small muted" style={{ marginTop: 6 }}>At the quoted prices the difference includes the venues’ usual offset (about 2–4 pips between Kraken and TrueFX). Arbex’s gap is only the unusual part above it.</div></div>
    </div>
  );
}

/** Opportunities screen: controls, running total and the trade list. */
export function PnlSection({ pair }: { pair?: string }) {
  const { episodes, summary: s, settings: st, detections, dayStart, now } = useLedger(pair);
  const latest = useMemo(() => episodes.slice(-12).reverse(), [episodes]);
  return (
    <div className="card" id="pnl">
      <div className="card-head"><div><h3>Hypothetical P&amp;L: what the gaps would have been worth</h3>
        <p className="lead">Each gap is taken once, the moment it is first seen, at {notionalText(st.notional)} a trade. {HYPO_NOTE}</p></div><Chip>Hypothetical</Chip></div>
      <div className="grid g4" style={{ marginBottom: 14 }}>
        <div className="card stat"><div className="lbl">Trades (one per gap)</div><div className="val num">{s.trades.toLocaleString()}</div><div className="cap">{pair ? pair : 'all pairs'} today · from {detections.toLocaleString()} detections</div></div>
        <div className="card stat"><div className="lbl">Gross</div><div className="val num" style={{ color: 'var(--up)' }}>{usd(s.gross)}</div><div className="cap">{st.basis === 'quoted' ? 'at the exact quoted prices' : 'unusual part of each gap only'}</div></div>
        <div className="card stat"><div className="lbl">Costs</div><div className="val num" style={{ color: 'var(--down)' }}>{usd(-s.costs)}</div><div className="cap">Kraken {feeText(st.krakenFee)} + other {feeText(st.otherFee)} per leg</div></div>
        <div className="card stat"><div className="lbl">Net</div><div className="val num" style={{ color: `var(--${s.net >= 0 ? 'up' : 'down'})` }}>{usd(s.net)}</div><div className="cap">{s.profitable.toLocaleString()} of {s.trades.toLocaleString()} gaps would have paid</div></div>
      </div>
      <p style={{ margin: '0 0 12px' }}><b>{verdict(s, st)}</b></p>
      <div className="grid split-420" style={{ alignItems: 'start' }}>
        <div><CumulativePnl series={s.series} startMs={s.series[0]?.t ?? dayStart} endMs={now || dayStart} />
          <div className="legend"><span><i className="line" style={{ background: 'var(--up)' }} />Gross, running total</span><span><i className="line" style={{ background: 'var(--down)' }} />Costs (shown below zero)</span><span><i className="line" style={{ background: 'var(--accent)' }} />Net = gross − costs</span></div></div>
        <Settings />
      </div>
      <div className="table-wrap" style={{ marginTop: 16 }}><table><thead><tr><th>Time</th><th>Pair</th><th>Buy at</th><th>Sell at</th>
        <th><Term word="Price difference" def="Sell price minus buy price at the moment the gap was seen, in pips." /></th><th className="hide-sm">Usual / unusual</th>
        <th style={{ textAlign: 'right' }}>Gross</th><th style={{ textAlign: 'right' }}>Costs</th><th style={{ textAlign: 'right' }}>Net</th><th className="hide-sm">Seen</th></tr></thead><tbody>
        {latest.map((e: LedgerEpisode) => { const v = tradeValue(e, st); return (
          <tr key={e.id}><td className="num muted">{hhmm(e.start_ms, true)}</td><td><b>{e.pair}</b></td>
            <td className="num">{venueName(e.buy_venue)} {fmtPrice(e.buy_price, e.pair)}</td><td className="num">{venueName(e.sell_venue)} {fmtPrice(e.sell_price, e.pair)}</td>
            <td className="num">{e.full_diff_pips.toFixed(1)} <Term word="pips" def={GLOSS.pip} /></td>
            <td className="num muted hide-sm">{e.usual_gap_pips.toFixed(1)} + {e.gap_pips.toFixed(2)}</td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--up)' }}>{usd(v.gross, 2)}</td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--down)' }}>{usd(-v.costs, 2)}</td>
            <td className="num" style={{ textAlign: 'right', fontWeight: 700, color: `var(--${v.net >= 0 ? 'up' : 'down'})` }}>{usd(v.net, 2)}</td>
            <td className="num muted hide-sm">{e.detections}× · {((e.end_ms - e.start_ms) / 1000).toFixed(1)} s</td></tr>); })}
        {!latest.length && <tr><td colSpan={10} className="muted">No gaps yet today. A trade appears here the moment Arbex finds one.</td></tr>}
      </tbody></table></div>
    </div>
  );
}

/** One line for the Best-opportunity card: what this gap would be worth at the chosen fees. */
export function GapValue({ buy, sell, pair, buyVenue, sellVenue, gapPips }: { buy: number | null; sell: number | null; pair: string; buyVenue: string; sellVenue: string; gapPips: number }) {
  const st = useRetail((s) => s.ledgerSettings);
  if (buy == null || sell == null) return null;
  const [b, q] = pair.split('/'), mid = (buy + sell) / 2;
  const upq = q === 'USD' ? 1 : b === 'USD' ? 1 / mid : NaN, perUnitUsd = b === 'USD' ? 1 : q === 'USD' ? mid : NaN;
  const pip = pair.includes('JPY') ? 0.01 : 0.0001;
  const ep = { gross_usd_per_unit: (sell - buy) * upq, unusual_usd_per_unit: gapPips * pip * upq, notional_usd_per_unit: perUnitUsd, buy_venue: buyVenue, sell_venue: sellVenue } as LedgerEpisode;
  const v = tradeValue(ep, st);
  if (!Number.isFinite(v.net)) return null;
  return (
    <div className="row small" style={{ color: 'var(--text-2)', marginBottom: 8, flexWrap: 'wrap' }}><Chip>Hypothetical</Chip>
      {`On ${notionalText(st.notional)}: gross ${usd(v.gross, 2)}, costs ${usd(-v.costs, 2)}, net `}<b style={{ color: `var(--${v.net >= 0 ? 'up' : 'down'})` }}>{usd(v.net, 2)}</b></div>
  );
}
