'use client';

import { useEffect, useMemo, useState } from 'react';
import { useRetail } from '@/lib/retail/store';
import { getJson, symOf, type OppRow } from '@/lib/retail/api';
import type { Quote } from '@/lib/retail/store';
import { HourlyBars, OppTimeline, VenueGap } from '../charts';
import { Chip, GLOSS, Term, fmtPrice, hhmm, pct, releaseRank } from '../ui';
import { PriceStatusChip, useNow } from './Market';
import { PnlSection } from './Ledger';

const PAIRS = ['All pairs', 'EUR/USD', 'GBP/USD', 'USD/JPY', 'USD/CHF'];
const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
const median = (xs: number[]) => { if (!xs.length) return null; const s = xs.slice().sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
const penalised = (r: OppRow) => r.risk_penalty > 0 || (!r.applied && r.shadow_penalty > 0);

function Waterfall({ r }: { r: OppRow }) {
  const raw = Math.round(r.raw_confidence * 100);
  const risk = Math.round((r.applied ? r.risk_penalty : 0) * 100), stale = Math.round((r.applied ? r.stale_caution : 0) * 100);
  const fin = Math.round(r.confidence * 100);
  const steps: [string, string, number, number, string, string][] = [
    ['Price-gap score', 'How big and clean the gap is', 0, raw, 'accent', String(raw)],
    ['News risk', risk
      ? `${r.risk_reason}${r.applied ? '' : ' (recorded, not applied)'}`
      : r.news_state === 'unavailable' ? 'The news service was not answering: nothing taken off'
        : r.news_state === 'learning' ? 'Arbex was still learning normal news for this pair: nothing taken off'
          : 'News was calm: nothing taken off', raw - risk, risk, 'busy', risk ? `−${risk}` : '0'],
    ['Old quote', stale ? `One price was ${((r.older_leg_age_ms || 0) / 1000).toFixed(1)} s old` : 'Both prices were fresh', raw - risk - stale, stale, 'text-3', stale ? `−${stale}` : '0'],
    ['Final confidence', 'What you see on the card', 0, fin, 'up', String(fin)],
  ];
  return (
    <>
      {steps.map(([l, why, st, len, tok, v]) => (
        <div className="wf-row" key={l}>
          <div className="row"><div className="grow"><b>{l}</b><div className="why">{why}</div></div><span className="v num" style={{ color: `var(--${tok === 'text-3' ? 'text-2' : tok})` }}>{v}</span></div>
          <div className="wf-track"><i style={{ left: `${st}%`, width: `${Math.max(len, 1)}%`, background: `var(--${tok})` }} /></div>
        </div>
      ))}
      <p className="small muted" style={{ margin: '4px 0 0' }}>Arbex starts from the price gap itself, then takes points off when the news or an old quote makes the gap more likely to vanish. It never adds points for news.</p>
    </>
  );
}

// The busy-news measure was corrected on 27 Nov 2026 (retail-ui 350083c / f7d9516); gaps recorded
// before then carry the old, inflated ratio, so they are not split into busy and calm.
const RATIO_FIX_MS = Date.UTC(2026, 10, 27, 15, 21);
const dayLabel = (day: string) => new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });

/** Measured: how gaps behaved inside release windows and busy news, against the rest. */
function NewsVsGaps({ rows, note }: { rows: OppRow[]; note: string }) {
  const m = useMemo(() => {
    const inRel = rows.filter((r) => r.release_proximity != null), outRel = rows.filter((r) => r.release_proximity == null);
    const fixed = rows.filter((r) => r.ts_ms >= RATIO_FIX_MS);
    const busy = fixed.filter((r) => (r.risk_ratio ?? 0) >= 1.5), calm = fixed.filter((r) => r.risk_ratio != null && r.risk_ratio < 1.5);
    const med = (xs: OppRow[]) => median(xs.map((r) => r.gap_pips));
    return { inRel, outRel, busy, calm, medIn: med(inRel), medOut: med(outRel), medBusy: med(busy), medCalm: med(calm),
      oldOnly: rows.length > 0 && fixed.length === 0, learning: fixed.length > 0 && fixed.every((r) => r.risk_ratio == null) };
  }, [rows]);
  const line = (tone: 'release' | 'busy', title: string, a: OppRow[], b: OppRow[], ma: number | null, mb: number | null, aName: string, bName: string, empty: string) => (
    <div className="row" style={{ alignItems: 'flex-start', gap: 10, marginBottom: 14 }}><Chip tone={tone}>{tone === 'release' ? 'Release' : 'News'}</Chip><div><b style={{ fontSize: 13 }}>{title}</b>
      <div className="small" style={{ color: 'var(--text-2)' }}>{a.length && b.length
        ? `${a.length.toLocaleString()} gaps ${aName} (typical ${ma?.toFixed(2)} pips) against ${b.length.toLocaleString()} ${bName} (typical ${mb?.toFixed(2)} pips).`
        : empty}</div></div></div>
  );
  return (
    <div className="card"><h3 style={{ marginBottom: 14 }}>What the news did to the gaps</h3>
      {line('release', 'Around big releases', m.inRel, m.outRel, m.medIn, m.medOut, 'within 15 min before to 10 min after a high-impact release', 'at other times', 'No gaps inside a release window yet (15 min before to 10 min after a high-impact release).')}
      {line('busy', 'Busy news against calm news', m.busy, m.calm, m.medBusy, m.medCalm, 'while news ran at 1.5× normal or more', 'while it was calmer',
        m.oldOnly ? 'These gaps were recorded before 27 Nov, when Arbex’s busy-news measure was corrected, so they are not split into busy and calm.'
          : m.learning ? 'Arbex is still learning what normal news looks like for these pairs, so busy and calm periods cannot be told apart yet.'
            : 'Not enough gaps in both busy and calm periods yet to compare.')}
      <p className="small muted" style={{ margin: 0 }}>Measured on {note}. Arbex trusts gaps a little less in these periods; the numbers show whether that was warranted.</p>
    </div>
  );
}

export function OpportunitiesScreen() {
  const oppPair = useRetail((s) => s.oppPair);
  const all = useRetail((s) => s.opps);
  const hourlyAll = useRetail((s) => s.hourly);
  const selectedId = useRetail((s) => s.selectedOppId);
  const cal = useRetail((s) => s.calendar);
  const today = useRetail((s) => s.snapshot?.opportunities_today);
  const lastOpps = useRetail((s) => s.lastSessionOpps);
  const ledgerToday = useRetail((s) => s.ledger);
  const lastEpisodes = useRetail((s) => s.lastSession);
  const now = useNow(5000);
  const set = useRetail((s) => s.set);

  // no gaps yet today (weekends, early mornings): show the last recorded trading session, labelled
  const isLast = all.length === 0 && !!lastOpps && lastOpps.rows.length > 0;
  const base = isLast ? lastOpps!.rows : all;
  const lastDay = isLast ? dayLabel(lastOpps!.day) : '';
  const rows = useMemo(() => (oppPair === 'All pairs' ? base : base.filter((r) => r.pair === oppPair)), [base, oppPair]);
  const sel = rows.find((r) => r.id === selectedId) || rows[rows.length - 1] || null;
  const quotes = useRetail((s) => (sel ? s.quotes[symOf(sel.pair)] : undefined));

  // the stat cards count each gap once (a gap seen on 30 price updates is one gap, not 30)
  const gapsShown = useMemo(() => {
    const dayStartMs = now ? Date.UTC(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth(), new Date(now).getUTCDate()) : 0;
    const eps = isLast ? (lastEpisodes?.episodes || []) : ledgerToday.filter((e) => e.start_ms >= dayStartMs);
    return oppPair === 'All pairs' ? eps : eps.filter((e) => e.pair === oppPair);
  }, [isLast, lastEpisodes, ledgerToday, oppPair, now]);
  const stats = useMemo(() => {
    const n = gapsShown.length;
    return {
      count: n, gap: median(gapsShown.map((e) => e.gap_pips)),
      lasted: n ? gapsShown.filter((e) => e.end_ms - e.start_ms >= 1000).length / n : null,
      pen: n ? gapsShown.filter((e) => e.risk_penalty > 0).length / n : null,
    };
  }, [gapsShown]);

  const endMs = isLast ? (base.length ? base[base.length - 1].ts_ms : now) : now;
  // ONE DOT PER GAP (the gaps the stat cards count), at the moment Arbex first found it: a dot per detection
  // drew a gap seen on 10 price checks as 10 dots, 2,500 of them on 4 Dec, and the chart was unreadable.
  const gapDots = useMemo(() => gapsShown.map((e) => ({
    id: e.id, ts_ms: e.start_ms, pair: e.pair, buy_venue: e.buy_venue, sell_venue: e.sell_venue, buy_price: e.buy_price,
    sell_price: e.sell_price, gap_pips: e.gap_pips, confidence: e.confidence ?? 0, raw_confidence: e.confidence ?? 0,
    risk_penalty: e.risk_penalty, stale_caution: 0, older_leg_age_ms: null, applied: true, risk_ratio: e.risk_ratio,
    expected_move_bps: null, release_proximity: null, risk_reason: null, shadow_penalty: 0, lag: e.lag ?? null,
  }) as OppRow).sort((a, b) => a.ts_ms - b.ts_ms), [gapsShown]);
  // after more than an hour with no gaps at all (Arbex off, or a dead market), start at the later run of
  // gaps, but only when fewer gaps came before the quiet hour than after it: a day axis with hours of
  // nothing squeezed a morning session into the right edge, yet cutting at the LAST quiet hour hid 1,414
  // evening gaps behind a 22-gap restart on 4 Dec. The longest quiet hour left in the chart is named.
  const { shown, quietFrom, quietTo, cutAt } = useMemo(() => {
    const dots = gapDots;
    const n = dots.length;
    let cut = -1;
    for (let k = 1; k < n; k++) if (dots[k].ts_ms - dots[k - 1].ts_ms > 60 * 60_000 && k < n - k) cut = k;
    const kept = cut < 0 ? dots : dots.slice(cut);
    let hole = -1;
    for (let k = 1; k < kept.length; k++) {
      const len = kept[k].ts_ms - kept[k - 1].ts_ms;
      if (len > 60 * 60_000 && (hole < 0 || len > kept[hole].ts_ms - kept[hole - 1].ts_ms)) hole = k;
    }
    return {
      shown: kept,
      cutAt: cut < 0 ? null : { from: dots[cut - 1].ts_ms, to: dots[cut].ts_ms },
      quietFrom: hole < 0 ? null : kept[hole - 1].ts_ms, quietTo: hole < 0 ? null : kept[hole].ts_ms,
    };
  }, [gapDots]);
  // the axis starts at the first dot drawn, so a capped list never leaves an empty left half
  const startMs = shown.length ? shown[0].ts_ms : now - 3_600_000;
  const dayStart = now ? Date.UTC(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth(), new Date(now).getUTCDate()) : 0;
  const pairToday = useMemo(() => (isLast ? rows.length : rows.filter((r) => r.ts_ms >= dayStart).length), [rows, dayStart, isLast]);
  // high-impact releases from the calendar (it keeps the last 72 hours), one line per minute: a US jobs
  // report is three numbers at once, and each pair's "last release" repeated the same moment
  const releases = useMemo(() => {
    const byTime = new Map<number, { r: { currency: string; event: string; impact: string }; n: number }>();
    for (const r of cal?.releases || []) {
      if (!r.impact?.toLowerCase().startsWith('high')) continue;
      const at = Date.parse(r.utc), g = byTime.get(at);
      if (!g) byTime.set(at, { r, n: 1 }); else { g.n++; if (releaseRank(r) < releaseRank(g.r)) g.r = r; }
    }
    return [...byTime.entries()].map(([atMs, { r, n }]) => ({ atMs, label: `${r.currency} ${r.event}${n > 1 ? ` +${n - 1}` : ''}` }));
  }, [cal]);
  const hourly = oppPair === 'All pairs' ? (isLast ? lastOpps!.hourly : hourlyAll) : null;
  const hourlyForPair = useMemo(() => {
    if (hourly) return hourly;
    const m = new Map<string, { hour: string; count: number; penalised: number; median_gap_pips: number | null }>();
    for (const r of rows) {
      const d = new Date(r.ts_ms); d.setUTCMinutes(0, 0, 0);
      const k = d.toISOString();
      const e = m.get(k) || { hour: k, count: 0, penalised: 0, median_gap_pips: null };
      e.count++; if (penalised(r)) e.penalised++;
      m.set(k, e);
    }
    return [...m.values()].sort((a, b) => a.hour.localeCompare(b.hour)).slice(-12);
  }, [hourly, rows]);

  // the browser keeps ten minutes of prices; for an older gap, ask the backend (it keeps a day of quotes)
  const selId = sel?.id, selTs = sel?.ts_ms, selPair = sel?.pair;
  const [older, setOlder] = useState<{ id: string; by: Record<string, Quote[]> } | null>(null);
  const isOld = selTs != null && now > 0 && now - selTs > 9 * 60_000;
  const fromDay = isLast ? lastOpps!.day : null;
  useEffect(() => {
    if (!selId || !selTs || !selPair || !isOld) return;
    let live = true;
    getJson<{ series: { venue: string; points: Quote[] }[] }>(`/ui/quotes/${symOf(selPair)}?from_ms=${selTs - 15_000}&to_ms=${selTs + 10_000}${fromDay ? `&day=${fromDay}` : ''}`)
      .then((r) => { if (live) setOlder({ id: selId, by: Object.fromEntries(r.data.series.map((x) => [x.venue, x.points])) }); })
      .catch(() => { /* display only */ });
    return () => { live = false; };
  }, [selId, selTs, selPair, isOld, fromDay]);
  const source = sel && isOld ? (older?.id === sel.id ? older.by : undefined) : quotes;
  const sellQ = sel && source ? source[sel.sell_venue] || [] : [];
  const buyQ = sel && source ? source[sel.buy_venue] || [] : [];
  const latest = rows.slice(-8).reverse();

  return (
    <main className="main">
      <div className="header">
        <div className="title"><h1>Opportunities</h1>
          <p className="sub">Moments when one venue will buy for more than another will sell for. Arbex finds them, explains them and shows how the news changed its <Term word="confidence" def={GLOSS.confidence} />.</p></div>
        <div className="tabs">{PAIRS.map((t) => <button key={t} className={`tab ${t === oppPair ? 'on' : ''}`} onClick={() => set({ oppPair: t, selectedOppId: null })}>{t}</button>)}</div>
      </div>
      {isLast && <div className="banner" style={{ background: 'var(--bg-subtle)' }}><div className="txt"><b>No gaps yet today: showing {lastDay}, the last trading session</b>
        <p>Every number and chart below comes from the gaps Arbex recorded on {lastDay}. Live gaps replace them as soon as the market produces one.</p></div></div>}
      <div className="grid g4">
        <div className="card stat"><div className="lbl">{isLast ? `Gaps found on ${lastDay}` : 'Gaps found today'}</div><div className="val num">{stats.count.toLocaleString()}</div><div className="cap">{oppPair === 'All pairs' ? 'all pairs' : oppPair} · seen in {(oppPair === 'All pairs' ? (isLast ? lastOpps!.count : today ?? pairToday) : pairToday).toLocaleString()} price checks</div></div>
        <div className="card stat"><div className="lbl">Typical gap</div><div className="val num">{stats.gap != null ? `${stats.gap.toFixed(2)} pips` : '—'}</div><div className="cap">Half of the gaps were smaller than this when first seen (unusual part)</div></div>
        <div className="card stat"><div className="lbl">Lasted over 1 second</div><div className="val num">{pct(stats.lasted)}</div><div className="cap">of the gaps; the rest were gone by the next price update</div></div>
        <div className="card stat"><div className="lbl">Trusted less due to news</div><div className="val num">{pct(stats.pen)}</div><div className="cap">of the gaps, when first seen</div></div>
      </div>
      <div className="card">
        <div className="card-head"><div><h3>{isLast ? `Every opportunity on ${lastDay}, with the news around it` : 'Every opportunity today, with the news around it'}</h3>
          <p className="lead">Each dot is one gap, placed when Arbex first found it. Higher = bigger gap. Bigger dot = more confidence. Orange dots were trusted less because the news was busy or a big release was close; hollow dots look like one venue lagging the other and are not counted in the money. Shaded periods had news at 1.5× normal or more. Click a dot to see why.{cutAt ? ` Showing from ${hhmm(cutAt.to)}: no gaps were recorded between ${hhmm(cutAt.from)} and ${hhmm(cutAt.to)}.` : ''}{quietFrom && quietTo ? ` No gaps were recorded between ${hhmm(quietFrom)} and ${hhmm(quietTo)} (Arbex was off or the market was quiet).` : ''}</p></div>
          <Chip>{`${shown.length.toLocaleString()} gap${shown.length === 1 ? '' : 's'}`}</Chip></div>
        {shown.length ? <OppTimeline rows={shown} startMs={startMs} endMs={endMs} selectedId={sel?.id ?? null} releases={isLast ? [] : releases} onSelect={(id) => set({ selectedOppId: id })} />
          : <div className="empty">No opportunities yet for {oppPair === 'All pairs' ? 'any pair' : oppPair}. They appear here the moment Arbex finds one.</div>}
        <div className="legend"><span><i className="round" style={{ background: 'var(--accent)', opacity: 0.8 }} />Opportunity (bigger = more confident)</span><span><i className="round" style={{ background: 'var(--busy)', opacity: 0.8 }} />Trusted less: news risk</span><span><i style={{ background: 'var(--busy-soft)' }} />Busy news</span><span><i className="line" style={{ background: 'var(--release)' }} />Scheduled release</span></div>
      </div>
      <PnlSection pair={oppPair === 'All pairs' ? undefined : oppPair} />
      <div className="grid split-420">
        <div className="card">
          <h3>Where a gap comes from{sel ? `: ${sel.pair} at ${hhmm(sel.ts_ms, true)}` : ''}</h3>
          <p className="lead" style={{ marginBottom: 12 }}>{sel ? `${venueName(sel.sell_venue)}’s sell price usually sits about ${Math.abs(sel.usual_gap_pips ?? 0).toFixed(1)} pips ${(sel.usual_gap_pips ?? 0) >= 0 ? 'above' : 'below'} ${venueName(sel.buy_venue)}’s buy price. A gap is when it is higher than usual: shaded where the solid line is above the dashed one.` : 'Pick an opportunity to see the two venues’ prices around it.'}</p>
          {sel ? <VenueGap sell={sellQ} buy={buyQ} sellName={venueName(sel.sell_venue)} buyName={venueName(sel.buy_venue)} sellVenue={sel.sell_venue} buyVenue={sel.buy_venue} centerMs={sel.ts_ms} pair={sel.pair} usualPips={sel.usual_gap_pips ?? 0} /> : <div className="empty">No opportunity selected.</div>}
          {sel && <div className="legend"><span><i className="line" style={{ background: `var(--${sel.sell_venue === 'kraken' ? 'kraken' : 'truefx'})` }} />{venueName(sel.sell_venue)}: price you can sell at (bid)</span><span><i className="line" style={{ background: `var(--${sel.buy_venue === 'kraken' ? 'kraken' : 'truefx'})` }} />{venueName(sel.buy_venue)}: price you can buy at (ask)</span><span><i className="line" style={{ background: `var(--${sel.buy_venue === 'kraken' ? 'kraken' : 'truefx'})`, opacity: 0.6 }} />{venueName(sel.buy_venue)} buy price + usual offset (dashed)</span><span><i style={{ background: 'var(--accent-soft)' }} />Gap: above usual</span></div>}
          {sel && sel.full_diff_pips != null && sel.usual_gap_pips != null && <p className="small muted" style={{ margin: '8px 0 0' }}>At the gap the sell price was {sel.full_diff_pips.toFixed(1)} pips {sel.full_diff_pips >= 0 ? 'above' : 'below'} the buy price, against a usual {sel.usual_gap_pips.toFixed(1)}; Arbex counts the {sel.gap_pips.toFixed(2)} pips above usual as the gap.</p>}
        </div>
        <div className="card"><h3>Why this confidence?</h3>
          <p className="lead" style={{ marginBottom: 16 }}>{sel ? `How Arbex scored the ${hhmm(sel.ts_ms, true)} ${sel.pair} gap of ${sel.gap_pips.toFixed(1)} pips, step by step.` : 'Select a dot on the timeline.'}</p>
          {sel ? <Waterfall r={sel} /> : null}
        </div>
      </div>
      <div className="grid split-420">
        <div className="card"><h3>Gap detections per hour</h3><p className="lead" style={{ marginBottom: 12 }}>Price checks that saw a gap, per hour. Coloured by the share Arbex trusted less because of news (blue: few, orange: some, red: most).</p><HourlyBars hourly={hourlyForPair} /></div>
        <NewsVsGaps rows={rows} note={isLast ? `the gaps recorded on ${lastDay}` : 'the gaps shown on this screen (up to the last 8 hours)'} />
      </div>
      <div className="card list">
        <div className="list-head" style={{ flexWrap: 'wrap', gap: 8 }}><h3>Latest opportunities</h3><div className="row" style={{ flexWrap: 'wrap' }}><Chip>Newest first</Chip><PriceStatusChip /></div></div>
        <div className="table-wrap"><table><thead><tr><th>Time</th><th>Pair</th><th>Buy on</th><th>Sell on</th><th>Gap</th><th>Lasted</th><th>Confidence</th><th style={{ textAlign: 'right' }}>News effect</th></tr></thead><tbody>
          {latest.map((r) => (
            <tr key={r.id} onClick={() => set({ selectedOppId: r.id })} style={{ cursor: 'pointer' }}>
              <td className="num muted">{hhmm(r.ts_ms, true)}</td><td><b>{r.pair}</b></td>
              <td className="num">{venueName(r.buy_venue)} {fmtPrice(r.buy_price, r.pair)}</td><td className="num">{venueName(r.sell_venue)} {fmtPrice(r.sell_price, r.pair)}</td>
              <td className="num">{r.gap_pips.toFixed(2)} pips{r.full_diff_pips != null && r.usual_gap_pips != null ? <span className="muted"> above usual</span> : null}</td><td className="num muted">{r.lasted_ms == null ? '—' : r.lasted_ms < 500 ? 'one update' : `${(r.lasted_ms / 1000).toFixed(1)} s`}</td>
              <td><div className="row"><div className="bar" style={{ width: 80 }}><i style={{ width: `${Math.round(r.confidence * 100)}%` }} /></div><span className="num" style={{ fontWeight: 500 }}>{Math.round(r.confidence * 100)}%</span></div></td>
              <td style={{ textAlign: 'right' }}>{r.applied && r.risk_penalty > 0 ? <Chip tone="busy">{`News risk −${Math.round(r.risk_penalty * 100)}`}</Chip> : !r.applied && r.shadow_penalty > 0 ? <Chip tone="busy">{`News risk (not applied)`}</Chip> : r.news_state === 'unavailable' ? <Chip>News unavailable</Chip> : <Chip tone="calm">No news effect</Chip>}</td>
            </tr>
          ))}
          {!latest.length && <tr><td colSpan={8} className="muted">Waiting for the first opportunity.</td></tr>}
        </tbody></table></div>
      </div>
    </main>
  );
}
