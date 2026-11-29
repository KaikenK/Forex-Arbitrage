'use client';

// Value of the price gaps Arbex finds (hypothetical, ideal execution) for the Market and Opportunities
// screens. Values come from /ui/ledger (one trade per gap episode, priced at the bid and ask seen at its
// first detection); costs are applied here (lib/retail/ledger.ts). The headline is the value of the gaps
// before costs, compared at professional costs and at retail Kraken fees (owner's choice, 29 Nov 2026).
import Link from 'next/link';
import { useMemo, useState } from 'react';
import { useRetail } from '@/lib/retail/store';
import type { LedgerEpisode } from '@/lib/retail/api';
import { KRAKEN_PRESETS, NOTIONALS, SCENARIOS, feeText, summarise, tradeValue, usd, type LedgerSettings, type LedgerSummary } from '@/lib/retail/ledger';
import { CumulativePnl } from '../charts';
import { Chip, GLOSS, Term, fmtPrice, hhmm } from '../ui';
import { useNow } from './Market';

export const HYPO_NOTE = 'Hypothetical: each gap is taken once, instantly, at the prices seen when it was found. No delay, price movement, slippage or partial fills are modelled, and no orders are placed.';
const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
const notionalText = (n: number) => (n >= 1_000_000 ? `$${n / 1_000_000}M` : `$${n / 1000}k`);
const utcDayStart = (now: number) => { const d = new Date(now); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()); };
const dayLabel = (day: string) => new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });

/** The gaps to value: today's, or the last recorded trading day's when today has none yet. */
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
  const s = settings.basis;
  const summary = useMemo(() => summarise(episodes, settings), [episodes, settings]);
  const pro = useMemo(() => summarise(episodes, { ...settings, ...SCENARIOS.professional, basis: s }), [episodes, settings, s]);
  const retail = useMemo(() => summarise(episodes, { ...settings, ...SCENARIOS.retail, basis: s }), [episodes, settings, s]);
  return {
    episodes, summary, pro, retail, settings, now, dayStart,
    detections: useLast ? last!.detections : detectionsToday,
    when: useLast ? `on ${dayLabel(last!.day)} (last trading session)` : 'today',
    isLast: useLast,
  };
}

export function verdict(pro: LedgerSummary, retail: LedgerSummary, gross: number) {
  if (!pro.trades) return 'No price gaps yet.';
  const n = pro.trades.toLocaleString();
  const proPart = pro.profitable
    ? `At professional trading costs ${pro.profitable.toLocaleString()} of ${n} would have paid (net ${usd(pro.net)})`
    : `Even at professional trading costs none of the ${n} would have paid (net ${usd(pro.net)})`;
  const retailPart = retail.profitable
    ? `at retail Kraken fees ${retail.profitable.toLocaleString()} would (net ${usd(retail.net)})`
    : `at retail Kraken fees none would (net ${usd(retail.net)})`;
  const close = pro.net > 0 && retail.net < 0 ? ' The gaps are real, but only low-cost traders could capture them.' : '';
  return `Arbex found ${n} price gaps worth ${usd(gross)} before costs. ${proPart}; ${retailPart}.${close}`;
}

function Scenario({ label, note, s, tone }: { label: string; note: string; s: LedgerSummary; tone?: string }) {
  return (
    <div style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}>
      <div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>{label}</div>
      <div className="num" style={{ fontSize: 20, fontWeight: 700, color: `var(--${tone || (s.net >= 0 ? 'up' : 'down')})` }}>{usd(s.net)}</div>
      <div className="small muted">{note} · {s.profitable.toLocaleString()} of {s.trades.toLocaleString()} pay</div>
    </div>
  );
}

/** Market screen: value of the gaps found, and what it becomes at professional and retail costs. */
export function PnlCard() {
  const { summary, pro, retail, settings: st, when, episodes } = useLedger();
  return (
    <div className="card">
      <div className="card-head"><div><h3>Value of the gaps found {when}</h3>
        <p className="lead">{episodes.length ? `${episodes.length.toLocaleString()} gaps, each taken once at ${notionalText(st.notional)}, at the prices Arbex saw.` : 'Each gap is valued the moment Arbex finds it.'}</p></div><Chip>Hypothetical</Chip></div>
      <div className="row" style={{ alignItems: 'baseline', gap: 10, margin: '2px 0 12px' }}>
        <span className="num" style={{ fontSize: 30, fontWeight: 700, color: 'var(--up)' }}>{usd(summary.gross)}</span>
        <span className="small muted">before trading costs{st.basis === 'unusual' ? ' (the unusual part of each gap)' : ' (at the exact quoted prices)'}</span>
      </div>
      <div className="grid" style={{ gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 12 }}>
        <Scenario label={SCENARIOS.professional.label} note={SCENARIOS.professional.note} s={pro} />
        <Scenario label={SCENARIOS.retail.label} note={SCENARIOS.retail.note} s={retail} />
      </div>
      <p className="small" style={{ color: 'var(--text-2)', margin: '0 0 8px' }}>{verdict(pro, retail, summary.gross)}</p>
      <p className="small muted" style={{ margin: '0 0 12px' }}>{HYPO_NOTE}</p>
      <Link className="btn full" href="/opportunities#pnl">See every gap and try your own costs →</Link>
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
      <b style={{ fontSize: 14 }}>Try your own costs</b>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Trade size</div>
        <Seg value={st.notional} options={NOTIONALS} onChange={(notional) => set({ notional })} /></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Cost per leg at Kraken</div>
        <div className="row" style={{ flexWrap: 'wrap' }}><Seg value={st.krakenFee} options={KRAKEN_PRESETS} onChange={(krakenFee) => set({ krakenFee })} />
          <span className="field" style={{ margin: 0 }}><PercentInput label="Kraken cost per leg, percent" value={st.krakenFee} onChange={(krakenFee) => set({ krakenFee })} /></span><span className="small muted">%</span></div></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Cost per leg at the other venue</div>
        <div className="row"><span className="field" style={{ margin: 0 }}><PercentInput label="Other venue cost per leg, percent" value={st.otherFee} onChange={(otherFee) => set({ otherFee })} /></span><span className="small muted">% · TrueFX itself cannot be traded; this is an assumed professional cost</span></div></div>
      <div><div className="small" style={{ fontWeight: 600, marginBottom: 6 }}>Value based on</div>
        <Seg value={st.basis} options={[['unusual', 'Unusual part of the gap'], ['quoted', 'Whole price difference']]} onChange={(basis) => set({ basis })} />
        <div className="small muted" style={{ marginTop: 6 }}>Kraken and TrueFX prices always sit about 2–4 pips apart. Arbex counts only the unusual part above that as the gap; the whole difference includes the permanent offset.</div></div>
    </div>
  );
}

/** Opportunities screen: the comparison, a running total at your chosen costs, and the gap list. */
export function PnlSection({ pair }: { pair?: string }) {
  const { episodes, summary: s, pro, retail, settings: st, detections, now, when, isLast } = useLedger(pair);
  const latest = useMemo(() => episodes.slice(-12).reverse(), [episodes]);
  const endMs = isLast && episodes.length ? episodes[episodes.length - 1].end_ms : now;
  return (
    <div className="card" id="pnl">
      <div className="card-head"><div><h3>What the gaps were worth {when}</h3>
        <p className="lead">Each gap is taken once, the moment Arbex first sees it, at {notionalText(st.notional)} a trade. {HYPO_NOTE}</p></div><Chip>Hypothetical</Chip></div>
      <div className="grid g4" style={{ marginBottom: 14 }}>
        <div className="card stat"><div className="lbl">Gaps found</div><div className="val num">{s.trades.toLocaleString()}</div><div className="cap">{pair || 'all pairs'} · from {detections.toLocaleString()} price checks that saw a gap</div></div>
        <div className="card stat"><div className="lbl">Value before costs</div><div className="val num" style={{ color: 'var(--up)' }}>{usd(s.gross)}</div><div className="cap">{st.basis === 'unusual' ? 'unusual part of each gap' : 'whole price difference'}</div></div>
        <div className="card stat"><div className="lbl">{SCENARIOS.professional.label}</div><div className="val num" style={{ color: `var(--${pro.net >= 0 ? 'up' : 'down'})` }}>{usd(pro.net)}</div><div className="cap">{SCENARIOS.professional.note} · {pro.profitable.toLocaleString()} of {pro.trades.toLocaleString()} pay</div></div>
        <div className="card stat"><div className="lbl">{SCENARIOS.retail.label}</div><div className="val num" style={{ color: `var(--${retail.net >= 0 ? 'up' : 'down'})` }}>{usd(retail.net)}</div><div className="cap">{SCENARIOS.retail.note} · {retail.profitable.toLocaleString()} of {retail.trades.toLocaleString()} pay</div></div>
      </div>
      <p style={{ margin: '0 0 12px' }}><b>{verdict(pro, retail, s.gross)}</b>{s.breakEvenFee != null ? <span className="small muted"> A typical gap pays only while costs stay below about {feeText(s.breakEvenFee)} per leg.</span> : null}</p>
      <div className="grid split-420" style={{ alignItems: 'start' }}>
        <div><CumulativePnl series={s.series} startMs={s.series[0]?.t ?? now} endMs={endMs || now} />
          <div className="legend"><span><i className="line" style={{ background: 'var(--up)' }} />Value before costs, running total</span><span><i className="line" style={{ background: 'var(--down)' }} />Costs (below zero)</span><span><i className="line" style={{ background: 'var(--accent)' }} />Net at your chosen costs (Kraken {feeText(st.krakenFee)}, other {feeText(st.otherFee)})</span></div></div>
        <Settings />
      </div>
      <div className="table-wrap" style={{ marginTop: 16 }}><table><thead><tr><th>Time</th><th>Pair</th><th>Buy at</th><th>Sell at</th>
        <th><Term word="Gap" def={GLOSS.gap} /></th><th className="hide-sm">Prices differ by</th>
        <th style={{ textAlign: 'right' }}>Value</th><th style={{ textAlign: 'right' }}>Costs</th><th style={{ textAlign: 'right' }}>Net</th><th className="hide-sm">Seen</th></tr></thead><tbody>
        {latest.map((e: LedgerEpisode) => { const v = tradeValue(e, st); return (
          <tr key={e.id}><td className="num muted">{hhmm(e.start_ms, true)}</td><td><b>{e.pair}</b></td>
            <td className="num">{venueName(e.buy_venue)} {fmtPrice(e.buy_price, e.pair)}</td><td className="num">{venueName(e.sell_venue)} {fmtPrice(e.sell_price, e.pair)}</td>
            <td className="num">{e.gap_pips.toFixed(2)} <Term word="pips" def={GLOSS.pip} /></td>
            <td className="num muted hide-sm">{e.full_diff_pips.toFixed(1)} ({e.usual_gap_pips.toFixed(1)} usual)</td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--up)' }}>{usd(v.gross, 2)}</td>
            <td className="num" style={{ textAlign: 'right', color: 'var(--down)' }}>{usd(-v.costs, 2)}</td>
            <td className="num" style={{ textAlign: 'right', fontWeight: 700, color: `var(--${v.net >= 0 ? 'up' : 'down'})` }}>{usd(v.net, 2)}</td>
            <td className="num muted hide-sm">{e.detections}× · {((e.end_ms - e.start_ms) / 1000).toFixed(1)} s</td></tr>); })}
        {!latest.length && <tr><td colSpan={10} className="muted">No gaps yet. A gap appears here the moment Arbex finds one.</td></tr>}
      </tbody></table></div>
    </div>
  );
}

/** One line for the Best-opportunity card: what this gap is worth, and at the two cost levels. */
export function GapValue({ buy, sell, pair, buyVenue, sellVenue, gapPips }: { buy: number | null; sell: number | null; pair: string; buyVenue: string; sellVenue: string; gapPips: number }) {
  const st = useRetail((s) => s.ledgerSettings);
  if (buy == null || sell == null) return null;
  const [b, q] = pair.split('/'), mid = (buy + sell) / 2;
  const upq = q === 'USD' ? 1 : b === 'USD' ? 1 / mid : NaN, perUnitUsd = b === 'USD' ? 1 : q === 'USD' ? mid : NaN;
  const pip = pair.includes('JPY') ? 0.01 : 0.0001;
  const ep = { gross_usd_per_unit: (sell - buy) * upq, unusual_usd_per_unit: gapPips * pip * upq, notional_usd_per_unit: perUnitUsd, buy_venue: buyVenue, sell_venue: sellVenue } as LedgerEpisode;
  const at = (x: Partial<LedgerSettings>) => tradeValue(ep, { ...st, ...x });
  const pro = at(SCENARIOS.professional), retail = at(SCENARIOS.retail);
  if (!Number.isFinite(pro.net)) return null;
  return (
    <div className="small" style={{ color: 'var(--text-2)', marginBottom: 8 }}><Chip>Hypothetical</Chip>{' '}
      On {notionalText(st.notional)}: worth <b style={{ color: 'var(--up)' }}>{usd(pro.gross, 2)}</b> before costs · professional costs: <b style={{ color: `var(--${pro.net >= 0 ? 'up' : 'down'})` }}>{usd(pro.net, 2)}</b> · retail Kraken fees: <b style={{ color: `var(--${retail.net >= 0 ? 'up' : 'down'})` }}>{usd(retail.net, 2)}</b></div>
  );
}
