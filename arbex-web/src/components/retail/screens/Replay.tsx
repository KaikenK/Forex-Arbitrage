'use client';

// Replay of a recorded window (tools/build_replay_case.py -> /replays/<id>.json). Plays both venues'
// prices, the headlines Arbex received, the scheduled releases and every gap it detected, with a running
// tally of what the gaps were worth. Needs no backend: a fallback for the demo if live feeds are quiet.
import { memo, useEffect, useMemo, useState } from 'react';
import { useRetail } from '@/lib/retail/store';
import type { LedgerEpisode } from '@/lib/retail/api';
import { summarise, usd, type LedgerSettings } from '@/lib/retail/ledger';
import { CrossReadout, niceTicks, timeTicks, useHoverX } from '../charts';
import { Chip, hhmm, releaseRank } from '../ui';

type Q = [number, number, number];
interface Gap { id: string; ts_ms: number; buy_venue: string; sell_venue: string; buy_price: number; sell_price: number; gap_pips: number; full_diff_pips: number | null; usual_gap_pips: number | null; confidence: number; risk_penalty: number }
interface Headline { headline: string; source: string | null; published_ms: number | null; received_ms: number | null; basis: string | null; release_event: string | null; standardized_surprise: number | null; release_direction: number | null; p_direction: number | null; expected_move_bps: number | null }
interface Release { utc_ms: number; currency: string; event: string; impact: string; forecast: string | null; previous: string | null }
interface Case {
  id: string; title: string; subtitle: string; note: string; recorded: string; pair: string; symbol: string;
  start_ms: number; end_ms: number; center_ms: number; quotes: Record<string, Q[]>; gaps: Gap[]; episodes: LedgerEpisode[];
  headlines: Headline[]; releases: Release[];
}
interface IndexRow { id: string; title: string; subtitle: string; recorded: string; pair: string }

const SPEEDS: [number, string][] = [[10, '10×'], [30, '30×'], [60, '60×'], [120, '120×']];
const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
const venueColour = (v: string) => (v === 'kraken' ? 'var(--kraken)' : v === 'truefx' ? 'var(--truefx)' : 'var(--accent)');
const utc = (ms: number) => new Date(ms).toISOString().slice(11, 19);
const midAt = (q: Q[], t: number) => { let m: number | null = null; for (const p of q) { if (p[0] <= t) m = (p[1] + p[2]) / 2; else break; } return m; };
// releases at the same minute (a US jobs report is three numbers) share one line and one label
const releaseLines = (rs: Release[]) => {
  const byTime = new Map<number, { r: Release; n: number }>();
  for (const r of rs) { const g = byTime.get(r.utc_ms); if (!g) byTime.set(r.utc_ms, { r, n: 1 }); else { g.n++; if (releaseRank(r) < releaseRank(g.r)) g.r = r; } }
  return [...byTime.values()].map(({ r, n }) => ({ utc_ms: r.utc_ms, label: `${r.currency} ${r.event}${n > 1 ? ` +${n - 1}` : ''}` }));
};

const ReplayChart = memo(function ReplayChart({ c, t }: { c: Case; t: number }) {
  const W = 1060, H = 320, top = 18, bot = 250, strip = 290, L = 64, R = W - 8;
  const [hx, hover] = useHoverX(W);
  const venues = Object.entries(c.quotes).filter(([, q]) => q.length > 1);
  const mids = venues.flatMap(([, q]) => q.map((p) => (p[1] + p[2]) / 2));
  const lo = Math.min(...mids), hi = Math.max(...mids), pad = (hi - lo || 1e-4) * 0.08;
  const y0 = lo - pad, y1 = hi + pad, dp = c.pair.includes('JPY') ? 3 : 5, pip = c.pair.includes('JPY') ? 0.01 : 0.0001;
  const x = (ms: number) => L + (ms - c.start_ms) / (c.end_ms - c.start_ms) * (R - L), y = (v: number) => bot - (v - y0) / (y1 - y0) * (bot - top);
  const shownGaps = c.gaps.filter((g) => g.ts_ms <= t);
  const maxGap = Math.max(0.5, ...c.gaps.map((g) => g.gap_pips));
  const ht = hx != null && hx >= L && hx <= R ? c.start_ms + (hx - L) / (R - L) * (c.end_ms - c.start_ms) : null;
  const hv = ht != null && ht <= t ? venues.map(([v, q]) => [v, midAt(q, ht)] as [string, number | null]) : [];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" style={{ display: 'block', overflow: 'visible', ...hover.style }} onPointerMove={hover.onPointerMove} onPointerDown={hover.onPointerDown} onPointerLeave={hover.onPointerLeave}>
      {niceTicks(y0, y1, 5).filter((v) => v >= y0 && v <= y1).map((v) => <g key={v}><line x1={L} x2={R} y1={y(v)} y2={y(v)} stroke="var(--grid)" /><text x={L - 6} y={y(v) + 4} fontSize={11} fill="var(--text-3)" textAnchor="end">{v.toFixed(dp)}</text></g>)}
      {timeTicks(c.start_ms, c.end_ms).map((ms) => <text key={ms} x={x(ms)} y={H - 4} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(ms)}</text>)}
      <rect x={x(t)} y={top} width={Math.max(0, R - x(t))} height={strip + 10 - top} fill="var(--bg-subtle)" opacity={0.55} />
      {releaseLines(c.releases).map((r, i) => <g key={`r${i}`}><line x1={x(r.utc_ms)} x2={x(r.utc_ms)} y1={top} y2={strip + 10} stroke="var(--release)" strokeWidth={2} strokeDasharray="5 4" />
        <text x={x(r.utc_ms) > R - 260 ? x(r.utc_ms) - 6 : x(r.utc_ms) + 6} y={top + 12 + (i % 2) * 14} textAnchor={x(r.utc_ms) > R - 260 ? 'end' : 'start'} fontSize={11} fontFamily="Inter" fontWeight={600} fill="var(--release)">{r.label}</text></g>)}
      {c.headlines.map((h, i) => { const at = h.published_ms ?? h.received_ms; if (!at || at > t) return null; return <g key={`h${i}`}>
        <line x1={x(at)} x2={x(at)} y1={top} y2={bot} stroke="var(--busy)" strokeWidth={1.5} opacity={0.7} />
        <circle cx={x(at)} cy={top + 4} r={5} fill="var(--bg-surface)" stroke="var(--busy)" strokeWidth={2.5}><title>{`${hhmm(at)} ${h.headline}`}</title></circle></g>; })}
      {venues.map(([v, q]) => {
        const upTo = q.filter((p) => p[0] <= t), step = Math.max(1, Math.floor(upTo.length / 1200));
        const pts = upTo.filter((_, i) => i % step === 0 || i === upTo.length - 1).map((p) => `${x(p[0]).toFixed(1)},${y((p[1] + p[2]) / 2).toFixed(1)}`).join(' ');
        return <polyline key={v} points={pts} fill="none" stroke={venueColour(v)} strokeWidth={2} strokeLinejoin="round" />;
      })}
      <text x={L} y={strip - 14} fontSize={11} fontFamily="Inter" fill="var(--text-3)">Gaps Arbex detected (bigger = larger gap)</text>
      <line x1={L} x2={R} y1={strip} y2={strip} stroke="var(--grid)" />
      {shownGaps.map((g) => <circle key={g.id} cx={x(g.ts_ms)} cy={strip} r={2.5 + 6 * Math.min(1, g.gap_pips / maxGap)} fill="var(--accent)" fillOpacity={0.75}><title>{`${utc(g.ts_ms)} UTC · ${venueName(g.buy_venue)} → ${venueName(g.sell_venue)} · ${g.gap_pips.toFixed(2)} pips`}</title></circle>)}
      <line x1={x(t)} x2={x(t)} y1={top} y2={strip + 10} stroke="var(--text)" strokeWidth={2} />
      {ht != null && hv.length > 0 && <CrossReadout x={x(ht)} y={null} top={top} bot={bot} left={L} right={R} W={W} lines={[
        ['', `${hhmm(ht, true)}`],
        ...hv.map(([v, m]) => [venueName(v), m != null ? m.toFixed(dp) : '—'] as [string, string]),
        ...(hv.length === 2 && hv[0][1] != null && hv[1][1] != null ? [['Difference', `${((hv[1][1]! - hv[0][1]!) / pip).toFixed(1)} pips`] as [string, string]] : [])]} />}
    </svg>
  );
});

function eventsUpTo(c: Case, t: number, st: LedgerSettings) {
  const ev: { at: number; tone: string; label: string; text: string }[] = [];
  for (const r of c.releases) if (r.utc_ms <= t) ev.push({ at: r.utc_ms, tone: 'release', label: 'Release', text: `${r.currency} ${r.event}${r.forecast ? ` · forecast ${r.forecast}` : ''}` });
  for (const h of c.headlines) {
    if (h.published_ms && h.published_ms <= t) ev.push({ at: h.published_ms, tone: 'busy', label: 'Published', text: h.headline });
    if (h.received_ms && h.received_ms <= t) ev.push({ at: h.received_ms, tone: '', label: 'Arbex read it', text: `${h.headline}${h.release_event ? ` · matched ${h.release_event}${h.standardized_surprise != null ? `, surprise ${h.standardized_surprise > 0 ? '+' : ''}${h.standardized_surprise.toFixed(1)}σ` : ''}` : ''}${h.published_ms && h.received_ms - h.published_ms > 60_000 ? ` (${Math.round((h.received_ms - h.published_ms) / 60_000)} min after publication)` : ''}` });
  }
  for (const e of c.episodes) if (e.start_ms <= t) {
    const v = summarise([e], st);
    ev.push({ at: e.start_ms, tone: v.lagged ? 'busy' : 'accent', label: 'Gap', text: `${venueName(e.buy_venue)} → ${venueName(e.sell_venue)} · ${e.gap_pips.toFixed(2)} pips · ${v.trades
      ? `taken: worth ${usd(v.gross, 2)}, net ${usd(v.net, 2)}`
      : v.lagged ? `not counted: looks like one venue lagging the other (${e.lag})` : 'skipped: smaller than the fee'}` });
  }
  return ev.sort((a, b) => b.at - a.at).slice(0, 40);
}

export function ReplayScreen() {
  const st = useRetail((s) => s.ledgerSettings);
  const [index, setIndex] = useState<IndexRow[] | null>(null);
  const [caseId, setCaseId] = useState<string | null>(null);
  const [c, setC] = useState<Case | null>(null);
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(30);

  useEffect(() => {
    fetch('/replays/index.json', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : [])).then((rows: IndexRow[]) => {
      setIndex(rows);
      if (rows.length) setCaseId((cur) => cur ?? rows[rows.length - 1].id);
    }).catch(() => setIndex([]));
  }, []);
  useEffect(() => {
    if (!caseId) return;
    let live = true;
    fetch(`/replays/${caseId}.json`, { cache: 'no-store' }).then((r) => r.json()).then((d: Case) => {
      if (!live) return;
      setC(d); setT(d.start_ms); setPlaying(false);
    }).catch(() => { /* missing case file */ });
    return () => { live = false; };
  }, [caseId]);
  useEffect(() => {
    if (!playing || !c) return;
    const id = setInterval(() => setT((prev) => {
      const next = prev + speed * 100;
      if (next >= c.end_ms) { setPlaying(false); return c.end_ms; }
      return next;
    }), 100);
    return () => clearInterval(id);
  }, [playing, speed, c]);

  const sofar = useMemo(() => (c ? c.episodes.filter((e) => e.start_ms <= t) : []), [c, t]);
  const tally = useMemo(() => summarise(sofar, st), [sofar, st]);
  const detections = useMemo(() => (c ? c.gaps.filter((g) => g.ts_ms <= t).length : 0), [c, t]);
  const events = useMemo(() => (c ? eventsUpTo(c, t, st) : []), [c, t, st]);
  // measured move: from the first release in the window (or the window's start) to the playhead
  const anchor = c ? (c.releases.find((r) => r.utc_ms >= c.start_ms)?.utc_ms ?? c.start_ms) : 0;
  const ref = c ? (c.quotes.truefx?.length ? c.quotes.truefx : Object.values(c.quotes)[0] || []) : [];
  // the price in force at the anchor (or the first recorded one, if the window starts before any quote)
  const m0 = c ? (midAt(ref, anchor) ?? (ref[0] ? (ref[0][1] + ref[0][2]) / 2 : null)) : null, m1 = c && t >= anchor ? midAt(ref, t) : null;
  const move = m0 && m1 ? (m1 - m0) / m0 * 1e4 : null;

  if (index && !index.length) return (
    <main className="main"><div className="header"><div className="title"><h1>Replay</h1><p className="sub">Recorded moments played back.</p></div></div>
      <div className="card"><div className="empty">No recorded cases yet. Build one with tools/build_replay_case.py.</div></div></main>
  );
  return (
    <main className="main">
      <div className="header"><div className="title"><h1>Replay</h1>
        <p className="sub">A recorded moment played back: both venues’ prices, the news Arbex read and every gap it found. Nothing on this screen is live.</p></div>
        {c && <Chip tone="release">{`Recorded ${c.recorded}`}</Chip>}</div>
      {index && index.length > 1 && <div className="tabs">{index.map((r) => <button key={r.id} className={`tab ${r.id === caseId ? 'on' : ''}`} onClick={() => setCaseId(r.id)}>{r.title}</button>)}</div>}
      {!c ? <div className="card"><div className="empty">Loading the recording…</div></div> : <>
        <div className="card">
          <div className="card-head"><div><h3>{c.title}</h3><p className="lead">{c.subtitle}{c.note ? ` · ${c.note}` : ''}</p></div>
            <div className="num" style={{ textAlign: 'right' }}><b style={{ fontSize: 20 }}>{hhmm(t, true)}</b><div className="small muted">{utc(t)} UTC</div></div></div>
          <div className="row" style={{ flexWrap: 'wrap', gap: 10, marginBottom: 10 }}>
            <button className="btn" onClick={() => { if (t >= c.end_ms) setT(c.start_ms); setPlaying((p) => !p); }} aria-label={playing ? 'Pause' : 'Play'}>{playing ? 'Pause' : t >= c.end_ms ? 'Play again' : 'Play'}</button>
            <button className="btn ghost" onClick={() => { setPlaying(false); setT(c.start_ms); }}>Restart</button>
            <div className="tabs">{SPEEDS.map(([v, l]) => <button key={v} className={`tab ${v === speed ? 'on' : ''}`} onClick={() => setSpeed(v)}>{l}</button>)}</div>
            <input type="range" min={c.start_ms} max={c.end_ms} step={1000} value={t} onChange={(e) => { setPlaying(false); setT(Number(e.target.value)); }} style={{ flex: 1, minWidth: 160 }} aria-label="Replay position" />
          </div>
          <ReplayChart c={c} t={t} />
          <div className="legend">{Object.keys(c.quotes).map((v) => <span key={v}><i className="line" style={{ background: venueColour(v) }} />{venueName(v)} price</span>)}
            <span><i className="round" style={{ border: '2px solid var(--busy)', background: 'transparent' }} />Headline published</span><span><i className="line" style={{ background: 'var(--release)' }} />Scheduled release</span><span><i className="round" style={{ background: 'var(--accent)' }} />Gap detected</span></div>
        </div>
        <div className="grid split-420">
          <div className="card list"><div className="list-head"><h3>What happened</h3><Chip>newest first</Chip></div>
            {events.length ? events.map((e, i) => (
              <div key={i} className="article" style={{ gridTemplateColumns: '64px minmax(0,1fr)' }}><span className="t num">{hhmm(e.at, true)}</span>
                <span><span style={{ display: 'block', marginBottom: 4 }}><Chip tone={e.tone as never}>{e.label}</Chip></span><span className="h" style={{ fontWeight: 500 }}>{e.text}</span></span></div>))
              : <div className="empty">Press Play: events appear here as the recording reaches them.</div>}
          </div>
          <div className="stack">
            <div className="card"><h3 style={{ marginBottom: 10 }}>So far</h3>
              <div className="grid" style={{ gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                {([['Gaps taken', `${tally.trades.toLocaleString()} of ${tally.detected.toLocaleString()}`, ''], ['Price checks with a gap', detections.toLocaleString(), ''],
                  ['Value of the gaps', usd(tally.gross), 'up'], ['Net after assumed fees', usd(tally.net), tally.net >= 0 ? 'up' : 'down']] as const).map(([k, v, tone]) => (
                  <div key={k} style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}><div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>{k}</div>
                    <div className="num" style={{ fontSize: 20, fontWeight: 700, color: tone ? `var(--${tone})` : undefined }}>{v}</div></div>))}
              </div>
              <p className="small muted" style={{ margin: '10px 0 0' }}>Hypothetical: a gap is taken once, at the prices seen, only if it is worth more than its fees ({usd(st.notional)} a trade, fees as set on the Opportunities screen).</p></div>
            <div className="card"><h3 style={{ marginBottom: 6 }}>{c.releases.length ? 'Price move since the release' : 'Price move since the start'}</h3>
              <div className="num" style={{ fontSize: 28, fontWeight: 700 }}>{move != null ? `${move > 0 ? '+' : move < 0 ? '−' : ''}${Math.abs(move).toFixed(1)} bps` : '—'}</div>
              <p className="small muted" style={{ margin: '6px 0 0' }}>{c.pair}, measured from the recorded {c.quotes.truefx?.length ? 'TrueFX' : 'venue'} price{c.releases.length ? ` at ${hhmm(anchor)} (${c.releases[0].currency} ${c.releases[0].event})` : ''} to the playhead.</p></div>
          </div>
        </div>
      </>}
    </main>
  );
}
