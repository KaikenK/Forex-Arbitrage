'use client';

// Money made from the price gaps Arbex detects (hypothetical, ideal execution) for the Market and
// Opportunities screens. Values come from /ui/ledger (one trade per gap episode, priced at the bid and ask
// seen at its first detection, unusual part of the gap only); one assumed trading fee is applied here
// (lib/retail/ledger.ts). Owner's choice, 29 Nov 2026: show detection and what it makes; the fee is an
// assumption shown on screen.
import Link from 'next/link';
import { useMemo, useState } from 'react';
import { useRetail } from '@/lib/retail/store';
import type { LedgerEpisode } from '@/lib/retail/api';
import { FEE_PRESETS, NOTIONALS, feeFromPerMillion, feePerMillion, isLagged, isTaken, summarise, tradeValue, usd, type LedgerSettings, type LedgerSummary } from '@/lib/retail/ledger';
import { CumulativePnl } from '../charts';
import { Chip, GLOSS, Term, fmtPrice, hhmm } from '../ui';
import { useNow } from './Market';

export const HYPO_NOTE = 'Hypothetical: each gap is taken once, instantly, at the prices seen when Arbex found it. No orders are placed.';
const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
const notionalText = (n: number) => (n >= 1_000_000 ? `$${n / 1_000_000}M` : `$${n / 1000}k`);
const utcDayStart = (now: number) => { const d = new Date(now); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()); };
const dayLabel = (day: string) => new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
export const feeText = (s: LedgerSettings) => `$${+feePerMillion(s).toFixed(2)} per $1M traded per leg`;

/** The detected gaps to value: today's, or the last recorded trading day's when today has none yet. */
export function useLedger(pair?: string) {
  const all = useRetail((s) => s.ledger);
  const last = useRetail((s) => s.lastSession);
  const settings = useRetail((s) => s.ledgerSettings);
  const detectionsToday = useRetail((s) => s.ledgerDetections);
  const now = useNow(10_000);
  const dayStart = now ? utcDayStart(now) : 0;
  const today = useMemo(() => all.filter((e) => e.start_ms >= dayStart && (!pair || e.pair === pair)), [all, dayStart, pair]);
  const lastEps = useMemo(() => (last?.episodes || []).filter((e) => !pair || e.pair === pair), [last, pair]);
  const useLast = today.length === 0 && lastEps.length > 0;
  const episodes = useLast ? lastEps : today;
  const summary = useMemo(() => summarise(episodes, settings), [episodes, settings]);
  return {
    episodes, summary, settings, now,
    // detections behind the shown gaps (per pair when a pair is selected)
    detections: pair ? episodes.reduce((n, e) => n + e.detections, 0) : (useLast ? last!.detections : detectionsToday),
    when: useLast ? `on ${dayLabel(last!.day)} (last trading session)` : 'today',
    isLast: useLast,
  };
}

export function verdict(s: LedgerSummary, st: LedgerSettings) {
  if (!s.detected) return 'No price gaps detected yet.';
  return `Arbex detected ${s.detected.toLocaleString()} price gaps and takes one only when it is worth more than its fees at that moment. `
    + `${s.trades.toLocaleString()} were taken at ${notionalText(st.notional)}, worth ${usd(s.gross)}, ${usd(s.net)} after an assumed fee of ${feeText(st)}; `
    + `${s.skipped.toLocaleString()} were smaller than the fee and skipped`
    + (s.lagged ? `; ${s.lagged.toLocaleString()} looked like one venue lagging the other and are not counted.` : '.');
}

/** The gaps left out because they look like one venue still showing an old price (paper_ledger.flag_lags). */
export function laggedNote(s: LedgerSummary, st: LedgerSettings) {
  if (st.includeLagged || !s.lagged) return null;
  return `${s.lagged.toLocaleString()} gap${s.lagged === 1 ? '' : 's'} that looked like one venue lagging the other ${s.lagged === 1 ? 'is' : 'are'} not counted `
    + `(${usd(s.laggedNet)} if they were): in a sudden jump the slower venue still shows its old price for a few seconds, which no one could trade.`;
}

/** How much of the net came from gaps around a big release (one venue often lags the other in the jump). */
export function releaseShare(s: LedgerSummary) {
  if (!s.releaseTrades || s.net <= 0) return null;
  return `${usd(s.releaseNet)} of this (${Math.round(s.releaseNet / s.net * 100)}%) comes from ${s.releaseTrades.toLocaleString()} gap${s.releaseTrades === 1 ? '' : 's'} found from 15 minutes before to 10 minutes after a big release. In the jump one venue often lags the other, so those gaps were trusted less and are the least likely to be real.`;
}

/** Market screen: money made from the gaps detected. */
export function PnlCard() {
  const { summary: s, settings: st, when } = useLedger();
  return (
    <div className="card">
      <div className="card-head"><div><h3>Money made from detected gaps {when}</h3>
        <p className="lead">{s.detected ? `${s.trades.toLocaleString()} gaps taken at ${notionalText(st.notional)}; ${s.skipped.toLocaleString()} smaller than the fee were skipped.` : 'Every gap Arbex detects is valued the moment it is found.'}</p></div><Chip>Hypothetical</Chip></div>
      <div className="row" style={{ alignItems: 'baseline', gap: 10, margin: '2px 0 12px' }}>
        <span className="num" style={{ fontSize: 32, fontWeight: 700, color: `var(--${s.net >= 0 ? 'up' : 'down'})` }}>{usd(s.net)}</span>
        <span className="small muted">net, after fees</span>
      </div>
      <div className="grid" style={{ gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 12 }}>
        <div style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}><div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>Value of the gaps</div><div className="num" style={{ fontSize: 20, fontWeight: 700, color: 'var(--up)' }}>{usd(s.gross)}</div></div>
        <div style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}><div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>Trading fees (assumed)</div><div className="num" style={{ fontSize: 20, fontWeight: 700, color: 'var(--down)' }}>{usd(-s.costs)}</div></div>
      </div>
      <p className="small muted" style={{ margin: '0 0 12px' }}>Assumed fee: {feeText(st)}. {HYPO_NOTE}</p>
      {laggedNote(s, st) && <p className="small" style={{ margin: '0 0 12px', color: 'var(--busy)' }}>{laggedNote(s, st)}</p>}
      {releaseShare(s) && <p className="small" style={{ margin: '0 0 12px', color: 'var(--release)' }}>{releaseShare(s)}</p>}
      <Link className="btn full" href="/opportunities#pnl">See every gap →</Link>
    </div>
  );
}

function Seg<T extends string | number>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return <div className="tabs">{options.map(([v, label]) => <button key={String(v)} className={`tab ${v === value ? 'on' : ''}`} onClick={() => onChange(v)}>{label}</button>)}</div>;
}

function DollarInput({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  const [text, setText] = useState<string | null>(null);
  return (
    <input aria-label={label} inputMode="decimal" value={text ?? String(+value.toFixed(2))} style={{ width: 80 }}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => { const v = Number(text); if (text != null && Number.isFinite(v) && v >= 0 && v <= 50_000) onChange(v); setText(null); }}
      onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }} />
  );
}

function Assumptions() {
  const st = useRetail((s) => s.ledgerSettings);
  const set = useRetail((s) => s.setLedgerSettings);
  const fee = feePerMillion(st);
  const setFee = (dollars: number) => set({ krakenFee: feeFromPerMillion(dollars), otherFee: feeFromPerMillion(dollars) });
  return (
    <div className="stack" style={{ gap: 12 }}>
      <b style={{ fontSize: 14 }}>Assumptions</b>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Trade size per gap</div>
        <Seg value={st.notional} options={NOTIONALS} onChange={(notional) => set({ notional })} /></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Trading fee, per $1M traded per leg</div>
        <div className="row" style={{ flexWrap: 'wrap' }}><Seg value={+fee.toFixed(2)} options={FEE_PRESETS} onChange={setFee} />
          <span className="small muted">or $</span><span className="field" style={{ margin: 0 }}><DollarInput label="Trading fee in dollars per million per leg" value={fee} onChange={setFee} /></span></div>
        <div className="small muted" style={{ marginTop: 6 }}>Each gap is two trades (buy on one venue, sell on the other), so the fee is paid twice.</div></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Gaps that look like a lagging venue</div>
        <Seg value={st.includeLagged ? 1 : 0} options={[[0, 'Leave out'], [1, 'Count them']]} onChange={(v) => set({ includeLagged: v === 1 })} />
        <div className="small muted" style={{ marginTop: 6 }}>One venue moved 3+ pips in 3 seconds while the other stood still, the first minute of a big release, or a gap 10× the usual size.</div></div>
    </div>
  );
}

/** Opportunities screen: money made, a running total and the list of detected gaps. */
export function PnlSection({ pair }: { pair?: string }) {
  const { episodes, summary: s, settings: st, detections, now, when, isLast } = useLedger(pair);
  const latest = useMemo(() => episodes.slice(-12).reverse(), [episodes]);
  const endMs = isLast && episodes.length ? episodes[episodes.length - 1].end_ms : now;
  return (
    <div className="card" id="pnl">
      <div className="card-head"><div><h3>Money made from detected gaps {when}</h3>
        <p className="lead">Each gap is taken once, the moment Arbex first detects it, at {notionalText(st.notional)}. {HYPO_NOTE}</p></div><Chip>Hypothetical</Chip></div>
      <div className="grid g4" style={{ marginBottom: 14 }}>
        <div className="card stat"><div className="lbl">Gaps taken</div><div className="val num">{s.trades.toLocaleString()}</div><div className="cap">of {s.detected.toLocaleString()} detected ({pair || 'all pairs'}); {s.skipped.toLocaleString()} smaller than the fee skipped</div></div>
        <div className="card stat"><div className="lbl">Value of the gaps taken</div><div className="val num" style={{ color: 'var(--up)' }}>{usd(s.gross)}</div><div className="cap">price difference captured · seen in {detections.toLocaleString()} price checks</div></div>
        <div className="card stat"><div className="lbl">Trading fees (assumed)</div><div className="val num" style={{ color: 'var(--down)' }}>{usd(-s.costs)}</div><div className="cap">{feeText(st)}</div></div>
        <div className="card stat"><div className="lbl">Net made</div><div className="val num" style={{ color: `var(--${s.net >= 0 ? 'up' : 'down'})` }}>{usd(s.net)}</div><div className="cap">only gaps worth more than their fees are taken</div></div>
      </div>
      <p style={{ margin: '0 0 12px' }}><b>{verdict(s, st)}</b></p>
      {laggedNote(s, st) && <p className="small" style={{ margin: '-4px 0 12px', color: 'var(--busy)' }}>{laggedNote(s, st)}</p>}
      {releaseShare(s) && <p className="small" style={{ margin: '-4px 0 12px', color: 'var(--release)' }}>{releaseShare(s)}</p>}
      <div className="grid split-420" style={{ alignItems: 'start' }}>
        <div><CumulativePnl series={s.series} startMs={s.series[0]?.t ?? now} endMs={endMs || now} />
          <div className="legend"><span><i className="line" style={{ background: 'var(--up)' }} />Value of the gaps, running total</span><span><i className="line" style={{ background: 'var(--down)' }} />Fees (below zero)</span><span><i className="line" style={{ background: 'var(--accent)' }} />Net made</span></div></div>
        <Assumptions />
      </div>
      <div className="table-wrap" style={{ marginTop: 16 }}><table><thead><tr><th>Time</th><th>Pair</th><th>Buy at</th><th>Sell at</th>
        <th><Term word="Gap" def={GLOSS.gap} /></th>
        <th style={{ textAlign: 'right' }}>Value</th><th style={{ textAlign: 'right' }}>Fee</th><th style={{ textAlign: 'right' }}>Net</th><th className="hide-sm">Seen</th></tr></thead><tbody>
        {latest.map((e: LedgerEpisode) => { const v = tradeValue(e, st), taken = isTaken(e, st), lagged = isLagged(e, st); return (
          <tr key={e.id}><td className="num muted">{hhmm(e.start_ms, true)}</td><td><b>{e.pair}</b></td>
            <td className="num">{venueName(e.buy_venue)} {fmtPrice(e.buy_price, e.pair)}</td><td className="num">{venueName(e.sell_venue)} {fmtPrice(e.sell_price, e.pair)}</td>
            <td className="num">{e.gap_pips.toFixed(2)} <Term word="pips" def={GLOSS.pip} /></td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--up)' }}>{usd(v.gross, 2)}</td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--down)' }}>{usd(-v.costs, 2)}</td>
            <td className="num" style={{ textAlign: 'right', fontWeight: 700, color: taken ? 'var(--up)' : 'var(--text-3)' }}>{taken ? usd(v.net, 2) : lagged ? <span title={e.lag || ''} style={{ color: 'var(--busy)' }}>lag: not counted</span> : <span title={`Worth ${usd(v.gross, 2)}, less than the ${usd(v.costs, 2)} fee`}>skipped</span>}</td>
            <td className="num muted hide-sm">{e.detections}× · {((e.end_ms - e.start_ms) / 1000).toFixed(1)} s</td></tr>); })}
        {!latest.length && <tr><td colSpan={9} className="muted">No gaps yet. A gap appears here the moment Arbex detects one.</td></tr>}
      </tbody></table></div>
    </div>
  );
}

/** One line for the Best-opportunity card: what this gap makes at the assumed fee. */
export function GapValue({ buy, sell, pair, buyVenue, sellVenue, gapPips, lag }: { buy: number | null; sell: number | null; pair: string; buyVenue: string; sellVenue: string; gapPips: number; lag?: string | null }) {
  const st = useRetail((s) => s.ledgerSettings);
  if (buy == null || sell == null) return null;
  const [b, q] = pair.split('/'), mid = (buy + sell) / 2;
  const upq = q === 'USD' ? 1 : b === 'USD' ? 1 / mid : NaN, perUnitUsd = b === 'USD' ? 1 : q === 'USD' ? mid : NaN;
  const pip = pair.includes('JPY') ? 0.01 : 0.0001;
  const ep = { gross_usd_per_unit: (sell - buy) * upq, unusual_usd_per_unit: gapPips * pip * upq, notional_usd_per_unit: perUnitUsd, buy_venue: buyVenue, sell_venue: sellVenue } as LedgerEpisode;
  const v = tradeValue(ep, st);
  if (!Number.isFinite(v.net)) return null;
  return (
    <div className="small" style={{ color: 'var(--text-2)', marginBottom: 8 }}><Chip>Hypothetical</Chip>{' '}
      On {notionalText(st.notional)}: worth <b style={{ color: 'var(--up)' }}>{usd(v.gross, 2)}</b> · fee {usd(-v.costs, 2)} · {lag && !st.includeLagged
        ? <b style={{ color: 'var(--busy)' }} title={lag}>not counted: looks like one venue lagging the other</b>
        : v.net > 0
          ? <>net <b style={{ color: 'var(--up)' }}>{usd(v.net, 2)}</b></>
          : <b>skipped: smaller than the fee</b>}</div>
  );
}
