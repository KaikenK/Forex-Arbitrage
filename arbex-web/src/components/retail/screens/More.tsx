'use client';

import Link from 'next/link';
import { useMemo, useState } from 'react';
import { useRetail, refMid } from '@/lib/retail/store';
import { API_BASE, decimals, symOf } from '@/lib/retail/api';
import { useInterest } from '@/lib/retail/live';
import { PairChart, ReactionSpeed } from '../charts';
import { Chip, GLOSS, Icon, Term, ago, fxClosed, hhmm, levelName, levelRank, levelTone, fmtFigure, minutesText, nextRelease, noFreshNews, releaseJustOut, releaseName, releaseRank } from '../ui';
import { impactLabel } from './shared';
import { bpsText, useReaction } from './Reaction';
import { pairForCurrency } from '@/lib/retail/reaction';
import type { CalRelease, NewsItem } from '@/lib/retail/api';
import { pairSentence, useNow } from './Market';

const PAIRS = ['EUR/USD', 'GBP/USD', 'USD/JPY', 'USD/CHF'];

// ------------------------------------------------------------------------------------------------
export function PairsScreen() {
  const pair = useRetail((s) => s.pair);
  const set = useRetail((s) => s.set);
  const p = useRetail((s) => s.snapshot?.pairs.find((x) => x.pair === pair));
  const bars = useRetail((s) => s.bars[symOf(pair)]);
  const quotes = useRetail((s) => s.quotes[symOf(pair)]);
  const news = useRetail((s) => s.news);
  const cal = useRetail((s) => s.calendar);
  const now = useNow(5000);
  const mid = refMid(quotes, pair) ?? p?.mid ?? null;
  // after a long stretch with no prices (Arbex not running), chart the current session only: a day axis
  // with hours of nothing squeezed the session into a sliver at the right edge
  const view = useMemo(() => {
    const ref = bars?.bars || [], byVenue = bars?.by_venue || {};
    const mins = [...new Set([...ref, ...Object.values(byVenue).flat()].map((b) => b[0]))].sort((a, b) => a - b);
    let cut: number | null = null, offFrom: number | null = null;
    for (let k = 1; k < mins.length; k++) if (mins[k] - mins[k - 1] > 60 * 60_000) { cut = mins[k]; offFrom = mins[k - 1] + 60_000; }
    if (cut == null) return { bars: ref, byVenue: bars?.by_venue, cut: null, offFrom: null };
    const keep = (xs: typeof ref) => xs.filter((b) => b[0] >= cut!);
    return { bars: keep(ref), byVenue: Object.fromEntries(Object.entries(byVenue).map(([v, xs]) => [v, keep(xs)])), cut, offFrom };
  }, [bars]);
  // a venue whose bid and ask are hundreds of pips apart has no usable price (Kraken's USD/JPY book)
  const unusable = (p?.venues || []).filter((v) => (v.spread_pips ?? 0) > 20).map((v) => v.venue);
  // newest first by publication time, as on the News screen: by arrival, a restart's backlog of the day's
  // headlines all read as the restart minute
  const items = useMemo(() => (news?.items || []).filter((a) => a.relevant_pairs.includes(pair))
    .sort((x, y) => (y.published_ms ?? y.received_ms ?? 0) - (x.published_ms ?? x.received_ms ?? 0)), [news, pair]);
  // Placed at publication time, as the news pulse is: when the news service starts it reads every feed's
  // backlog at once, so placing headlines by arrival stacked the whole day's news at the start-up minute
  // (a fake "busy" spike). Headlines without a publication time are left out, as in the pulse.
  const headlines = items.filter((a) => a.published_ms).map((a) => {
    const at = Math.min(a.published_ms!, a.received_ms ?? a.published_ms!);
    const late = a.received_ms != null && a.received_ms - at > 2 * 60_000;
    return { atMs: at, tone: levelTone(a.level) || 'calm', title: `${hhmm(at)} ${a.headline}${late ? ` (Arbex received it at ${hhmm(a.received_ms)})` : ''}` };
  });
  const [b, q] = pair.split('/');
  const releases = (cal?.releases || []).filter((r) => (r.currency === b || r.currency === q) && r.impact?.toLowerCase().startsWith('high'));
  // today's high- and medium-impact releases for this pair's currencies (the calendar keeps the last 72 h);
  // releases at the same minute share one line
  const marks = useMemo(() => {
    const byTime = new Map<number, { atMs: number; label: string; high: boolean; n: number; rank: number }>();
    for (const r of cal?.releases || []) {
      const imp = (r.impact || '').toLowerCase(), at = Date.parse(r.utc);
      if (!(r.currency === b || r.currency === q) || !(imp.startsWith('high') || imp.startsWith('medium')) || !(at <= now)) continue;
      const m = byTime.get(at), rank = releaseRank(r);
      // the label names the headline number (payrolls before hourly earnings in a jobs report)
      if (!m) byTime.set(at, { atMs: at, label: `${r.currency} ${r.event}`, high: imp.startsWith('high'), n: 1, rank });
      else { m.n++; m.high = m.high || imp.startsWith('high'); if (rank < m.rank) { m.rank = rank; m.label = `${r.currency} ${r.event}`; } }
    }
    return [...byTime.values()].sort((x, y) => x.atMs - y.atMs).map((m) => ({ atMs: m.atMs, high: m.high, label: m.n > 1 ? `${m.label} +${m.n - 1}` : m.label }));
  }, [cal, b, q, now]);
  const nx = nextRelease(releases, now), next = nx?.r;
  const change = p?.open && mid ? (mid - p.open.mid) / p.open.mid * 100 : null;
  const quiet = noFreshNews(p?.news);
  const lv = quiet ? 0 : levelRank(p?.news.level);
  return (
    <main className="main">
      <div className="header"><div className="title"><h1>{pair}</h1><p className="sub">How the news has moved with the price today.</p></div>
        <div className="tabs">{PAIRS.map((x) => <button key={x} className={`tab ${x === pair ? 'on' : ''}`} onClick={() => set({ pair: x })}>{x}</button>)}</div></div>
      <div className="grid g4">
        <div className="card stat"><div className="lbl">Price now</div><div className="val num">{mid ? mid.toFixed(decimals(pair)) : '—'}</div><div className="cap">{change != null ? `${change >= 0 ? '+' : '−'}${Math.abs(change).toFixed(2)}% since ${hhmm(p?.open?.ts_ms)}` : 'waiting for prices'}</div></div>
        <div className="card stat"><div className="lbl">News activity</div><div className="val num" style={{ color: `var(--${(!quiet && levelTone(p?.news.level)) || 'text'})` }}>{quiet ? '—' : p?.news.ratio != null ? `${p.news.ratio.toFixed(1)}×` : '—'}</div><div className="cap">{quiet ? 'No fresh headlines in the last hour' : p?.news.ratio != null ? `${levelName(p.news.level)}, compared with normal` : 'Still learning what normal is'}</div></div>
        <div className="card stat"><div className="lbl">Expected move, next hour</div><div className="val num">{quiet ? '—' : p?.news.expected_move_bps != null ? `${p.news.expected_move_bps.toFixed(0)} bps` : '—'}</div><div className="cap">{quiet ? 'no fresh headlines to go on' : p?.news.normal_move_bps != null ? `Normal is about ${p.news.normal_move_bps.toFixed(0)} bps` : 'model estimate of size, not direction'}</div></div>
        <div className="card stat"><div className="lbl">Next big release</div><div className="val" style={{ fontSize: 18, margin: '6px 0' }}>{nx ? releaseName(nx) : '—'}</div><div className="cap">{next ? `in ${minutesText((Date.parse(next.utc) - now) / 60000)}` : 'none this week for these currencies'}</div></div>
      </div>
      <div className="grid split">
        <div className="card"><div className="card-head"><div><h3>Price and news, today</h3><p className="lead">Both venues’ prices: they always sit a few pips apart, and Arbex flags a gap when they move further apart than usual. Circles mark headlines about {pair} at the time they were published, and the bars underneath count them; shaded periods had at least twice the usual number. Dashed lines are today’s scheduled releases.{view.cut && view.offFrom ? ` Showing ${hhmm(view.cut)} – now: Arbex was not running from ${hhmm(view.offFrom)} to ${hhmm(view.cut)}.` : ''}{fxClosed(now).closed ? ' The main currency market is closed: Kraken keeps trading at weekends in thin volume, so its line can jump.' : ''}</p></div><Chip>{view.bars.length ? `${hhmm(view.bars[0][0])} – now` : 'building'}</Chip></div>
          <PairChart bars={view.bars} byVenue={view.byVenue} pair={pair} unusable={unusable} headlines={headlines} releases={marks} />
          <div className="legend">{(['kraken', 'truefx'] as const).map((v) => { const b = bars?.by_venue?.[v] || []; const last = b.length ? b[b.length - 1][0] : null; const stale = !last || now - last > 10 * 60_000; return (
            <span key={v}><i className="line" style={{ background: `var(--${v})` }} />{v === 'truefx' ? 'TrueFX' : 'Kraken'}{unusable.includes(v) ? ': not drawn, no usable price (its buy and sell prices are far apart)' : stale ? (v === 'truefx' && fxClosed(now).closed ? ': no prices (FX market closed)' : last ? `: no prices since ${hhmm(last)}` : ': no prices yet') : ''}</span>); })}<span><i className="round" style={{ border: '2px solid var(--busy)', background: 'transparent' }} />Headline (colour: expected move vs normal)</span><span><i className="round" style={{ border: '2px solid var(--release)', background: 'transparent' }} />Headline reporting a release</span><span><i style={{ background: 'var(--busy-soft)' }} />At least twice the usual number of headlines</span><span><i className="line" style={{ background: 'var(--release)' }} />Release (fainter: medium impact)</span></div></div>
        <div className="stack">
          <div className="card"><h3>Right now</h3><p className="lead" style={{ marginBottom: 12 }}>{p ? pairSentence(p) : 'Loading…'}</p>
            <div className="row"><span className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>News activity</span><span className="grow" /><Chip tone={releaseJustOut(p?.news) ? 'release' : quiet ? undefined : levelTone(p?.news.level)}>{releaseJustOut(p?.news) ? 'Release just out' : quiet ? 'No fresh news' : p?.news.ratio != null ? `${levelName(p.news.level)} · ${p.news.ratio.toFixed(1)}×` : 'Learning'}</Chip></div>
            <div className="meter"><i className={lv >= 1 ? 'on1' : ''} /><i className={lv >= 2 ? 'on2' : ''} /><i className={lv >= 3 ? 'on3' : ''} /></div>
            <div className="note" style={{ marginTop: 4 }}>Busy news means bigger moves are likely, in either direction. Arbex trusts {pair} price gaps a little less until it calms down.</div></div>
          <div className="card list"><div className="list-head"><h3>Latest {pair} headlines</h3></div>
            {items.slice(0, 5).map((a) => (
              <Link key={a.id} href="/news" className="article" style={{ gridTemplateColumns: '44px minmax(0,1fr)', color: 'inherit' }} onClick={() => set({ articleId: a.id, panelOpen: true })}>
                <span className="t num">{hhmm(a.published_ms ?? a.received_ms)}</span><span><span className="h">{a.headline}</span><span style={{ display: 'block', marginTop: 6 }}><Chip tone={levelTone(a.level)}>{impactLabel(a)}</Chip></span></span></Link>))}
            {!items.length && <div className="empty">No headlines about {pair} in the recent feed.</div>}</div>
        </div>
      </div>
      <div className="card"><h3>What usually happens on news like today’s</h3><p className="lead" style={{ marginBottom: 12 }}>From Arbex’s research on 2018–2025 history.</p>
        <div className="grid g3">
          <div className="step"><b className="num" style={{ fontSize: 22 }}>1 min</b><p>Prices finish reacting to a big release within about one minute, then stay at the new level.</p></div>
          <div className="step"><b className="num" style={{ fontSize: 22 }}>49%</b><p>How often the direction of a move could be guessed from a news article: no better than a coin flip.</p></div>
          <div className="step"><b className="num" style={{ fontSize: 22 }}>More news → bigger moves</b><p>Busy half-hours are followed by larger price moves. This held on 18 months of new data too.</p></div>
        </div></div>
    </main>
  );
}

// ------------------------------------------------------------------------------------------------
function RecentReleaseRow({ r, news }: { r: CalRelease; news: NewsItem[] }) {
  const ms = Date.parse(r.utc);
  const pair = pairForCurrency(r.currency);
  const rows = useReaction(pair || undefined, ms);
  // the actual figure, when a headline about THIS release was matched by the release model. The event must
  // match too: a US jobs report is three releases at one minute, and all three used to show payrolls' figure.
  const matched = news.find((a) => a.release && a.release.release_currency === r.currency && a.release.release_event === r.event
    && a.release.release_utc && Math.abs(Date.parse(a.release.release_utc) - ms) < 60_000);
  const cell = (m: number) => { const x = rows?.find((y) => y.minutes === m); return x?.pending ? 'running' : x?.moveBps != null ? `${bpsText(x.moveBps)}${x.ratio != null ? ` · ${x.ratio.toFixed(1)}×` : ''}` : 'not recorded'; };
  return (
    <tr><td className="num">{new Date(ms).toLocaleDateString(undefined, { weekday: 'short' })} {hhmm(ms)}</td><td><div className="row"><Chip>{r.currency}</Chip><b style={{ fontWeight: 500 }}>{r.event}</b>{r.impact?.toLowerCase().startsWith('high') ? null : <span className="small muted">medium</span>}</div></td>
      <td className="num hide-sm">{r.forecast || '—'}</td><td className="num hide-sm">{matched?.release?.actual != null ? fmtFigure(matched.release.actual, r.forecast) : '—'}</td>
      <td className="num hide-sm">{matched?.release?.standardized_surprise != null ? `${matched.release.standardized_surprise > 0 ? '+' : ''}${matched.release.standardized_surprise.toFixed(1)}σ` : '—'}</td>
      <td>{pair || '—'}</td><td className="num" style={{ textAlign: 'right' }}>{cell(1)}</td><td className="num" style={{ textAlign: 'right' }}>{cell(15)}</td></tr>
  );
}

function RecentReleases() {
  const cal = useRetail((s) => s.calendar);
  const news = useRetail((s) => s.news?.items);
  const now = useNow(30_000);
  const recent = useMemo(() => (cal?.releases || []).filter((r) => /^(high|medium)/i.test(r.impact || '') && Date.parse(r.utc) <= now && now - Date.parse(r.utc) < 72 * 3_600_000 && pairForCurrency(r.currency))
    .sort((a, b) => Date.parse(b.utc) - Date.parse(a.utc)).slice(0, 15), [cal, now]);
  return (
    <div className="card list"><div className="list-head"><h3>Recent releases: what the price did</h3><Chip>measured, not predicted</Chip></div>
      <div className="table-wrap"><table><thead><tr><th>Time</th><th>Release</th><th className="hide-sm">Expected</th><th className="hide-sm">Actual</th><th className="hide-sm"><Term word="Surprise" def={GLOSS.surprise} /></th><th>Pair</th><th style={{ textAlign: 'right' }}>1 min after</th><th style={{ textAlign: 'right' }}>15 min after</th></tr></thead><tbody>
        {recent.map((r) => <RecentReleaseRow key={`${r.utc}${r.event}`} r={r} news={news || []} />)}
        {!recent.length && <tr><td colSpan={8} className="muted">No high- or medium-impact release for these currencies yet in this week’s calendar.</td></tr>}
      </tbody></table></div>
      <p className="small muted" style={{ padding: '0 16px 12px', margin: 0 }}>High- and medium-impact releases of this calendar week. Moves are measured from the one-minute prices Arbex recorded (× = times a normal move over the same minutes); “not recorded” means Arbex was not running then. “Actual” and “Surprise” appear when Arbex matched a headline carrying the number.</p></div>
  );
}

export function ReleasesScreen() {
  const cal = useRetail((s) => s.calendar);
  const now = useNow(15_000);
  const upcoming = useMemo(() => (cal?.releases || []).filter((r) => Date.parse(r.utc) > now - 600_000).sort((a, b) => Date.parse(a.utc) - Date.parse(b.utc)), [cal, now]);
  const high = upcoming.filter((r) => r.impact?.toLowerCase().startsWith('high'));
  const nx = nextRelease(high, now), next = nx?.r;
  const toCome = high.filter((r) => Date.parse(r.utc) > now).length;
  const day = (ms: number) => { const d = new Date(ms), t = new Date(now); const diff = Math.round((new Date(d.toDateString()).getTime() - new Date(t.toDateString()).getTime()) / 86_400_000); return diff === 0 ? 'TODAY' : diff === 1 ? 'TOMORROW' : d.toLocaleDateString(undefined, { weekday: 'long' }).toUpperCase(); };
  return (
    <main className="main">
      <div className="header"><div className="title"><h1>Releases</h1><p className="sub">Scheduled economic numbers that move currencies. Prices react within about a minute, so Arbex is extra careful from 15 minutes before to 10 minutes after each big one.</p></div><Chip tone="release">{toCome ? `${toCome} high-impact still to come this week` : 'No more high-impact releases this week'}</Chip></div>
      {next && nx && <div className="banner"><Icon name="bolt" /><div className="txt"><b>Next: {releaseName(nx)} in {minutesText((Date.parse(next.utc) - now) / 60000)}</b><p>{next.forecast ? `Expected ${next.forecast}${next.previous ? `, previous ${next.previous}` : ''}. ` : ''}A big surprise usually moves prices within the first minute.</p></div><Chip tone="release">{`${new Date(next.utc).toISOString().slice(11, 16)} UTC`}</Chip></div>}
      <div className="card list"><div className="list-head"><h3>Coming up</h3><Chip>{cal?.available === false ? 'Calendar unavailable' : 'Times in your time zone'}</Chip></div>
        <div className="table-wrap"><table><thead><tr><th>Time</th><th>Release</th><th className="hide-sm">Expected</th><th className="hide-sm">Previous</th><th>Impact</th><th style={{ textAlign: 'right' }}>When</th></tr></thead><tbody>
          {upcoming.slice(0, 60).map((r, i, arr) => {
            const ms = Date.parse(r.utc), d = day(ms), head = i === 0 || day(Date.parse(arr[i - 1].utc)) !== d;
            const mins = (ms - now) / 60000, isHigh = r.impact?.toLowerCase().startsWith('high');
            return [head ? <tr key={`d${i}`}><td colSpan={6} className="group" style={{ padding: '8px 16px' }}>{d}</td></tr> : null,
              <tr key={i}><td className="num">{hhmm(ms)}</td><td><div className="row"><Chip>{r.currency}</Chip><b style={{ fontWeight: 500 }}>{r.event}</b></div></td>
                <td className="num hide-sm">{r.forecast || '—'}</td><td className="num hide-sm muted">{r.previous || '—'}</td>
                <td><Chip tone={isHigh ? 'release' : ''}>{r.impact || '—'}</Chip></td>
                <td style={{ textAlign: 'right' }}><Chip tone={mins > 0 && mins < 60 ? 'release' : ''}>{mins <= 0 ? 'just out' : mins < 60 * 24 ? `in ${minutesText(mins)}` : new Date(ms).toLocaleDateString(undefined, { weekday: 'short' })}</Chip></td></tr>];
          })}
          {!upcoming.length && <tr><td colSpan={6} className="muted">{cal ? cal.detail || 'No releases in the calendar for the rest of the week.' : 'Loading the calendar…'}</td></tr>}
        </tbody></table></div></div>
      <RecentReleases />
      <div className="grid g2">
        <div className="card"><h3>How fast do prices react?</h3><p className="lead" style={{ marginBottom: 12 }}>Average move after US releases, 2018–2025 (Arbex research). The whole move happens in the first minute, then holds for two hours.</p>
          <ReactionSpeed /><div className="note">That is why an article written 20 minutes after a release cannot tell you where the price goes next: the reaction is already in the price.</div></div>
        <div className="card"><h3>Which releases move prices most?</h3><p className="lead" style={{ marginBottom: 16 }}>Average size of the move one minute after a surprise, US releases 2018–2025.</p>
          {([['Inflation (CPI, PPI)', 17.3, 'vbusy'], ['Employment (payrolls, claims)', 7.6, 'busy'], ['Growth (GDP, retail sales)', 5.4, 'calm']] as const).map(([n, v, t]) => (
            <div key={n} style={{ marginBottom: 16 }}><div className="row" style={{ marginBottom: 6 }}><b style={{ fontWeight: 500 }}>{n}</b><span className="grow" /><span className="num" style={{ fontWeight: 700 }}>{v} <Term word="bps" def={GLOSS.bps} /></span></div>
              <div className="bar" style={{ height: 12, borderRadius: 6 }}><i style={{ width: `${v / 18 * 100}%`, background: `var(--${t})`, borderRadius: 6 }} /></div></div>))}
          <p className="small muted" style={{ margin: '6px 0 0' }}>Size, not direction: a bigger surprise means a bigger jump, and the jump is over within about a minute.</p></div>
      </div>
    </main>
  );
}

// ------------------------------------------------------------------------------------------------
export function ConnectScreen() {
  const pairs = useRetail((s) => s.snapshot?.pairs);
  const asOf = useRetail((s) => s.snapshot?.as_of);
  const now = useNow(2000);
  const venues = useMemo(() => {
    const m = new Map<string, { n: number; healthy: number; age: number | null }>();
    for (const p of pairs || []) for (const v of p.venues) {
      const e = m.get(v.venue) || { n: 0, healthy: 0, age: null };
      e.n++; if (v.healthy) e.healthy++;
      if (v.age_ms != null) e.age = e.age == null ? v.age_ms : Math.min(e.age, v.age_ms);
      m.set(v.venue, e);
    }
    return m;
  }, [pairs]);
  const card = (key: string, name: string, letter: string, color: string, desc: string) => {
    const v = venues.get(key);
    const ok = !!v && v.healthy > 0;
    return (
      <div className="venue-card" key={key}><div className="logo-sq" style={{ background: color }}>{letter}</div>
        <div style={{ flex: 1 }}><b>{name}</b><div className="small muted">{v ? `${v.healthy} of ${v.n} pairs healthy · last quote ${((v.age ?? 0) / 1000).toFixed(1)} s ago` : desc}</div></div>
        <Chip tone={ok ? 'up' : v ? 'busy' : ''}>{ok ? 'Connected' : v ? 'Delayed' : 'Not connected'}</Chip></div>
    );
  };
  return (
    <main className="main" style={{ maxWidth: 1100 }}>
      <div className="header"><div className="title"><h1>Connect venues</h1><p className="sub">Arbex compares prices between the venues you connect. Keys are read-only: Arbex can see prices, it can never trade or move money.</p></div><span className="small muted">{asOf ? `updated ${ago(asOf, now)}` : 'waiting for the backend'}</span></div>
      <div className="grid g3">
        {card('kraken', 'Kraken', 'K', 'var(--kraken)', 'Public prices, no key needed')}
        {card('truefx', 'TrueFX', 'T', 'var(--truefx)', 'Indicative prices, no key needed')}
        {card('upstox', 'Upstox (NSE/BSE)', 'U', '#7A5AF8', 'Adds USD/INR currency futures')}
      </div>
      <div className="grid split-420">
        <div className="card"><h3 style={{ marginBottom: 10 }}>How venues are added</h3>
          <div className="steps">
            <div className="step"><div className="n" style={{ background: 'var(--accent)' }}>1</div><b>Public prices need no key</b><p>Kraken and TrueFX publish prices openly, so Arbex reads them directly, once a second.</p></div>
            <div className="step"><div className="n" style={{ background: 'var(--busy)' }}>2</div><b>Broker venues need a read-only key</b><p>Upstox (NSE/BSE currency futures, for USD/INR) needs a key with “read market data” permission only, set up by the operator on the server.</p></div>
            <div className="step"><div className="n" style={{ background: 'var(--release)' }}>3</div><b>Checked continuously</b><p>Each venue’s quotes are checked for age and spread; a venue that stops answering is paused automatically, and shown here.</p></div>
          </div></div>
        <div className="card"><div className="row" style={{ marginBottom: 10 }}><Icon name="shield" /><h3>Your keys stay safe</h3></div>
          {['Read-only: Arbex never places trades or moves money.', 'Keys are only used to read prices.', 'Keys are set up by the operator on the server; nothing is stored in this browser.', 'Opportunities shown are information, not advice. Money values are hypothetical.'].map((t) => (
            <div key={t} className="row small" style={{ color: 'var(--text-2)', marginBottom: 8, alignItems: 'flex-start' }}><span className="dot" style={{ marginTop: 5 }} />{t}</div>))}</div>
      </div>
    </main>
  );
}

// ------------------------------------------------------------------------------------------------
type Leg = { id: string; symbol: string; provider: string; bid: number | null; ask: number | null; age_ms: number | null; healthy: boolean; spread_pips: number | null };
type Hub = { name: string; running: boolean; polls: number; errors: number; last_latency_ms: number | null; poll_interval_s: number | null };

export function StatusScreen() {
  useInterest('status');
  const ls = useRetail((s) => s.liveStatus) as { mode?: string; legs?: Leg[]; hubs?: Record<string, Hub>; opportunities_seen?: number; recorded_rows?: number; error?: string } | null;
  const metrics = useRetail((s) => s.semMetrics) as { available?: boolean; metrics?: { metrics?: { timings_ms?: Record<string, { p50: number; p95: number; count: number }>; history_size?: number; last_analysis_at?: string } } } | null;
  const sem = useRetail((s) => s.semStatus) as { news_stream?: { available?: boolean; last_latency_ms?: number; last_success_at?: string }; runtime?: { finbert_enabled?: boolean } } | null;
  const perf = useRetail((s) => s.perf);
  const ws = useRetail((s) => s.wsConnected);
  const lastTick = useRetail((s) => s.lastTickAt);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [switchMsg, setSwitchMsg] = useState<string | null>(null);
  const [replayDay, setReplayDay] = useState<string | null>(null);
  const [replayChoices, setReplayChoices] = useState<{ day: string; gaps: boolean; today: boolean }[]>([]);
  const now = useNow(1000);
  const legs = ls?.legs || [];
  const healthy = legs.filter((l) => l.healthy).length;
  const timings = metrics?.metrics?.metrics?.timings_ms || {};
  const tickAges = typeof window !== 'undefined' ? window.__arbexPerf?.tickAgeMs || [] : [];
  const p = (xs: number[], q: number) => { if (!xs.length) return null; const s = xs.slice().sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(s.length * q))]; };
  return (
    <main className="main">
      <div className="header"><div className="title"><h1>System status</h1><p className="sub">Is everything Arbex depends on working right now, and how fast is it?</p></div>
        <Chip tone={healthy === legs.length && legs.length && ws && sem?.news_stream?.available ? 'up' : 'busy'}>{healthy === legs.length && legs.length && ws && sem?.news_stream?.available ? 'All systems normal' : 'Check below'}</Chip></div>
      <div className="grid g4">
        <div className="card stat"><div className="lbl">Price feeds</div><div className="val" style={{ fontSize: 22, margin: '4px 0' }}>{legs.length ? `${healthy} of ${legs.length}` : '—'}</div><div className="cap">{ls?.error ? ls.error : 'venue legs healthy'}</div></div>
        <div className="card stat"><div className="lbl">News service</div><div className="val" style={{ fontSize: 22, margin: '4px 0' }}>{sem?.news_stream?.available ? 'Live' : sem ? 'Unavailable' : '—'}</div><div className="cap">{sem?.runtime?.finbert_enabled ? 'FinBERT on' : 'keyword scorer'} · {metrics?.metrics?.metrics?.history_size ?? '—'} analysed</div></div>
        <div className="card stat"><div className="lbl">Live stream to this page</div><div className="val" style={{ fontSize: 22, margin: '4px 0' }}>{ws ? 'Connected' : 'Reconnecting'}</div><div className="cap">last price {lastTick ? ago(lastTick, now) : '—'}</div></div>
        <div className="card stat"><div className="lbl">Data source</div><div className="val" style={{ fontSize: 22, margin: '4px 0', textTransform: 'capitalize' }}>{ls?.mode || '—'}</div><div className="cap">{ls?.recorded_rows != null ? `${ls.recorded_rows.toLocaleString()} quotes recorded` : ''}</div></div>
      </div>
      <div className="card list"><div className="list-head"><h3>Venue prices</h3><Chip>Updated every 3 s</Chip></div>
        <div className="table-wrap"><table><thead><tr><th>Venue</th><th>Pair</th><th>Bid</th><th>Ask</th><th>Spread</th><th>Quote age</th><th style={{ textAlign: 'right' }}>Status</th></tr></thead><tbody>
          {legs.map((l) => { const pair = `${l.symbol.slice(0, 3)}/${l.symbol.slice(3)}`, slow = (l.age_ms ?? 0) > 2000; return (
            <tr key={l.id}><td><span className="dot" style={{ background: `var(--${l.provider === 'kraken' ? 'kraken' : 'truefx'})` }} />{l.provider === 'truefx' ? 'TrueFX' : l.provider}</td><td><b style={{ fontWeight: 500 }}>{pair}</b></td>
              <td className="num">{l.bid?.toFixed(decimals(pair)) ?? '—'}</td><td className="num">{l.ask?.toFixed(decimals(pair)) ?? '—'}</td><td className="num muted">{l.spread_pips != null ? `${l.spread_pips.toFixed(1)} pips` : '—'}</td>
              <td className="num" style={slow ? { color: 'var(--busy)' } : undefined}>{l.age_ms != null ? `${(l.age_ms / 1000).toFixed(1)} s` : '—'}</td>
              <td style={{ textAlign: 'right' }}><Chip tone={!l.healthy ? 'down' : slow ? 'busy' : 'up'}>{!l.healthy ? 'Paused' : slow ? 'Slow' : 'Healthy'}</Chip></td></tr>); })}
          {!legs.length && <tr><td colSpan={7} className="muted">{ls?.error || 'Loading…'}</td></tr>}
        </tbody></table></div></div>
      <div className="grid g2">
        <div className="card list"><div className="list-head"><h3>Speed: this page</h3><Chip>measured in your browser</Chip></div>
          <div className="table-wrap"><table><thead><tr><th>Data</th><th>Last</th><th>p95</th><th>Server</th><th>Requests</th></tr></thead><tbody>
            {Object.entries(perf).sort().map(([k, v]) => <tr key={k}><td>{k}</td><td className="num">{v.ms.toFixed(0)} ms</td><td className="num">{v.p95 != null ? `${v.p95.toFixed(0)} ms` : '—'}</td><td className="num muted">{v.serverMs != null ? `${v.serverMs.toFixed(1)} ms` : '—'}</td><td className="num muted">{v.n}{v.errors ? ` (${v.errors} failed)` : ''}</td></tr>)}
            <tr><td>price tick age on arrival</td><td className="num">{p(tickAges, 0.5)?.toFixed(0) ?? '—'} ms</td><td className="num">{p(tickAges, 0.95)?.toFixed(0) ?? '—'} ms</td><td className="num muted">—</td><td className="num muted">{tickAges.length}</td></tr>
          </tbody></table></div></div>
        <div className="card list"><div className="list-head"><h3>Speed: news service</h3><Chip>per headline</Chip></div>
          <div className="table-wrap"><table><thead><tr><th>Stage</th><th>p50</th><th>p95</th><th>Count</th></tr></thead><tbody>
            {Object.entries(timings).map(([k, v]) => <tr key={k}><td>{k.replace(/_/g, ' ')}</td><td className="num">{v.p50?.toFixed(1)} ms</td><td className="num">{v.p95?.toFixed(1)} ms</td><td className="num muted">{v.count}</td></tr>)}
            {!Object.keys(timings).length && <tr><td colSpan={4} className="muted">{metrics?.available === false ? 'News service metrics unavailable' : 'Loading…'}</td></tr>}
            {(ls?.hubs ? Object.values(ls.hubs) : []).map((h) => <tr key={h.name}><td>{h.name} price poll</td><td className="num">{h.last_latency_ms?.toFixed(0) ?? '—'} ms</td><td className="num muted">every {h.poll_interval_s ?? '—'} s</td><td className="num muted">{h.polls}{h.errors ? ` (${h.errors} errors)` : ''}</td></tr>)}
          </tbody></table></div></div>
      </div>
      <div className="card"><h3>Data source</h3><p className="lead" style={{ marginBottom: 14 }}>Switching the source stops live recording, so it sits behind a confirmation.</p>
        <div className="tabs">{[['live', 'Live prices'], ['replay', 'Replay a recorded day'], ['synthetic', 'Practice data']].map(([m, t]) => <button key={m} className={`tab ${ls?.mode === m ? 'on' : ''}`} onClick={async () => {
          if (ls?.mode === m) return;
          if (m === 'replay') {
            // the newest recorded day before today (today's folder is usually near-empty)
            try {
              const r = await fetch(`${API_BASE}/feeds/mode`, { cache: 'no-store' });
              const sessions: string[] = (await r.json())?.available?.replay?.sessions || [];
              const today = new Date().toISOString().slice(0, 10);
              // the newest earlier day that recorded gaps (weekend days have one venue and none)
              const days: { day: string; bytes: number }[] = (await (await fetch(`${API_BASE}/ui/ledger/days`, { cache: 'no-store' })).json())?.days || [];
              const withGaps = days.find((d) => d.day < today && d.bytes > 100_000 && sessions.includes(d.day));
              const day = withGaps?.day || sessions.find((d) => d < today) || sessions[0] || null;
              if (!day) { setSwitchMsg('No recorded day to replay yet.'); return; }
              // every recorded day can be chosen; the label says whether gaps were recorded that day
              const size = new Map(days.map((d) => [d.day, d.bytes]));
              setReplayChoices(sessions.map((d) => ({ day: d, gaps: (size.get(d) || 0) > 100_000, today: d === today })));
              setReplayDay(day);
            } catch { setSwitchMsg('Could not reach the backend.'); return; }
          }
          setConfirm(m);
        }}>{t}</button>)}</div>
        {switchMsg && <p className="small" style={{ marginTop: 10, color: 'var(--text-2)' }}>{switchMsg}</p>}</div>
      {confirm && <div className="modal-bg" onClick={() => setConfirm(null)}><div className="modal" onClick={(e) => e.stopPropagation()}><h3>{confirm === 'replay' && replayDay ? `Replay ${replayDay}?` : 'Switch the data source?'}</h3>
        {confirm === 'replay' && replayChoices.length > 0 && <div className="field" style={{ marginBottom: 12 }}><label htmlFor="replay-day">Recorded day</label>
          <select id="replay-day" value={replayDay ?? ''} onChange={(e) => setReplayDay(e.target.value)}>
            {replayChoices.map((c) => <option key={c.day} value={c.day}>{`${new Date(`${c.day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}${c.today ? ' (today, so far)' : ''}${c.gaps ? ' · gaps recorded' : ' · few or no gaps'}`}</option>)}
          </select></div>}
        <p className="sub" style={{ marginBottom: 18 }}>{confirm === 'replay' ? `Plays back the prices recorded on ${replayDay} on today’s clock. The recordings themselves are only read, never changed. ` : ''}This stops recording live prices until you switch back. Opportunities on screen will come from the new source.</p>
        <div className="row" style={{ justifyContent: 'flex-end' }}><button className="btn ghost" onClick={() => setConfirm(null)}>Cancel</button>
          <button className="btn" onClick={async () => {
            const m = confirm; setConfirm(null); setSwitchMsg('Switching…');
            try {
              const body = m === 'replay' && replayDay ? { mode: m, session: replayDay } : { mode: m };
              const r = await fetch(`${API_BASE}/feeds/mode`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
              setSwitchMsg(r.ok ? `Switched to ${m === 'replay' ? `a replay of ${replayDay}` : m}.` : `The backend refused the switch (HTTP ${r.status}); the current source keeps running.`);
            } catch { setSwitchMsg('Could not reach the backend; the current source keeps running.'); }
          }}>Switch source</button></div></div></div>}
    </main>
  );
}
