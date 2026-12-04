'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { useRetail, refMid } from '@/lib/retail/store';
import { decimals, type NewsItem, type PairSnap } from '@/lib/retail/api';
import { NewsVsMovement, Sparkline } from '../charts';
import { ArticleRowWide } from './shared';
import { GapValue, PnlCard } from './Ledger';
import { Chip, CCY_NAME, GLOSS, Icon, Term, ago, fmtPrice, fxClosed, hhmm, levelName, levelRank, levelTone, minutesText, nextRelease, noFreshNews, releaseJustOut, releaseName, releaseRank, whenText } from '../ui';

let hydrated = false;

/** Current time, ticking. 0 during server rendering and hydration (so no clock text can mismatch);
 *  after the first hydration, screens mounted by client navigation start with the real time. */
export function useNow(every = 1000) {
  const [now, setNow] = useState(() => (hydrated ? Date.now() : 0));
  useEffect(() => {
    hydrated = true;
    const first = setTimeout(() => setNow(Date.now()), 0);
    const t = setInterval(() => setNow(Date.now()), every);
    return () => { clearTimeout(first); clearInterval(t); };
  }, [every]);
  return now;
}

export function pairSentence(p: PairSnap) {
  const [b, q] = p.pair.split('/');
  const who = b === 'USD' ? CCY_NAME[q] : CCY_NAME[b];
  const r = p.news.ratio;
  const rel = releaseJustOut(p.news);
  if (rel) return `A big ${rel.currency ?? ''} release came out ${Math.max(0, Math.round(rel.minutes ?? 0))} min ago. Prices usually jump within the first minute; Arbex trusts gaps less until 10 minutes after it.`;
  if (noFreshNews(p.news)) return `No fresh headlines about the ${who} in the last hour, so there is no news-based expectation right now.`;
  if (r == null) return `Arbex is still learning what normal news looks like for the ${who} today (it needs about 20 scored headlines).`;
  if (p.news.level === 'very_busy') return `Very heavy ${who} and dollar news (${r.toFixed(1)}× normal). Large swings are possible, in either direction.`;
  if (p.news.level === 'busy') return `Busier news than usual (${r.toFixed(1)}× normal). Expect bigger price swings than usual, in either direction.`;
  return `News is about normal (${r.toFixed(1)}×). Prices should move about as much as usual.`;
}

function PairCard({ p }: { p: PairSnap }) {
  const quotes = useRetail((s) => s.quotes[p.symbol]);
  const mid = refMid(quotes, p.pair) ?? p.mid;
  const spark = useMemo(() => {
    const arr = quotes ? (quotes.truefx?.length >= 4 ? quotes.truefx : Object.values(quotes).sort((a, b) => b.length - a.length)[0]) : undefined;
    if (!arr || arr.length < 4) return p.spark;
    const step = Math.max(1, Math.floor(arr.length / 40));
    return arr.filter((_, i) => i % step === 0).map((q) => (q[1] + q[2]) / 2);
  }, [quotes, p.spark]);
  const change = p.open && mid ? (mid - p.open.mid) / p.open.mid * 100 : p.change_pct;
  const since = p.open ? new Date(p.open.ts_ms) : null;
  const sinceMidnight = since && since.getUTCHours() === 0 && since.getUTCMinutes() < 5;
  const lv = levelRank(p.news.level);
  return (
    <Link href="/pairs" className="card pair" onClick={() => useRetail.getState().set({ pair: p.pair })} style={{ color: 'inherit' }}>
      <div className="head"><b>{p.pair}</b>{change != null && <Chip tone={change >= 0 ? 'up' : 'down'}>{`${change >= 0 ? '+' : '−'}${Math.abs(change).toFixed(2)}%`}</Chip>}</div>
      <div className="price num">{mid ? mid.toFixed(decimals(p.pair)) : '—'}</div>
      <div className="small muted" style={{ marginTop: -4, marginBottom: 4 }}>{change != null ? `change since ${sinceMidnight ? 'midnight UTC' : hhmm(p.open?.ts_ms)}` : 'waiting for prices'}</div>
      <Sparkline values={spark} />
      <div className="row" style={{ marginTop: 12 }}>
        <span className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}>News activity</span><span className="grow" />
        <Chip tone={releaseJustOut(p.news) ? 'release' : noFreshNews(p.news) ? undefined : levelTone(p.news.level)}>{releaseJustOut(p.news) ? 'Release just out' : noFreshNews(p.news) ? 'No fresh news' : p.news.ratio != null ? `${levelName(p.news.level)} · ${p.news.ratio.toFixed(1)}×`: 'Learning'}</Chip>
      </div>
      <div className="meter"><i className={lv >= 1 ? 'on1' : ''} /><i className={lv >= 2 ? 'on2' : ''} /><i className={lv >= 3 ? 'on3' : ''} /></div>
      <p>{pairSentence(p)}</p>
    </Link>
  );
}

function ReleaseBanner() {
  const nr = useRetail((s) => s.snapshot?.next_release);
  const cal = useRetail((s) => s.calendar);
  const now = useNow(15_000);
  // releases at the same minute are one moment, named by its main number ("and 2 more")
  const nx = useMemo(() => nextRelease((cal?.releases || []).filter((r) => r.impact?.toLowerCase().startsWith('high')), now), [cal, now]);
  const next = nx?.r ?? null;
  // up to 10 minutes after a big release: say it is out (the countdown used to fall back to the backend's
  // "in under a minute" for a release that had already happened)
  const justOut = useMemo(() => {
    const past = (cal?.releases || []).filter((r) => r.impact?.toLowerCase().startsWith('high') && Date.parse(r.utc) <= now && now - Date.parse(r.utc) < 10 * 60_000);
    if (!past.length) return null;
    const t = Math.max(...past.map((r) => Date.parse(r.utc)));
    const same = past.filter((r) => Date.parse(r.utc) === t).sort((a, b) => releaseRank(a) - releaseRank(b));
    return { r: same[0], others: same.length - 1, atMs: t };
  }, [cal, now]);
  if (justOut) {
    const ago = Math.max(0, Math.floor((now - justOut.atMs) / 60_000));
    return (
      <div className="banner">
        <Icon name="bolt" />
        <div className="txt">
          <b>{`Just released: ${releaseName(justOut)}, ${ago ? `${ago} min ago` : 'under a minute ago'}`}</b>
          <p>Prices usually jump within the first minute and then hold. Arbex trusts price gaps less until {hhmm(justOut.atMs + 10 * 60_000)}, because one venue can lag the other.</p>
        </div>
        <Chip tone="release">{`${new Date(justOut.atMs).toISOString().slice(11, 16)} UTC${justOut.r.forecast ? ` · expected ${justOut.r.forecast}` : ''}`}</Chip>
      </div>
    );
  }
  const mins = next ? (Date.parse(next.utc) - now) / 60_000 : nr?.minutes != null && nr.minutes > 1 ? nr.minutes : null;
  const name = nx ? releaseName(nx) : nr?.event;
  if (mins == null || !name) return null;
  const soon = mins <= 60;
  return (
    <div className="banner" style={soon ? undefined : { background: 'var(--bg-subtle)' }}>
      <Icon name="bolt" />
      <div className="txt">
        <b>{soon ? `${name} ${nx?.others ? 'are' : 'is'} released in ${minutesText(mins)}` : `Next high-impact release: ${name} in ${minutesText(mins)}`}</b>
        <p>{soon ? <>Prices usually jump within the first minute after a big <Term word="release" def={GLOSS.release} />. Price gaps may close faster than usual, so Arbex lowers its confidence from 15 minutes before to 10 minutes after.</>
          : 'Nothing scheduled in the next hour. Arbex becomes more careful from 15 minutes before a big release.'}</p>
      </div>
      {next && <Chip tone="release">{`${new Date(next.utc).toISOString().slice(11, 16)} UTC${next.forecast ? ` · expected ${next.forecast}` : ''}`}</Chip>}
    </div>
  );
}

function NewsMovementCard() {
  const news = useRetail((s) => s.news);
  const bars = useRetail((s) => s.bars.EURUSD);
  const now = useNow(30_000);
  const counts = news?.counts.pulse_5min_2h ?? new Array(24).fill(0);
  const endMs = Math.floor(now / 300_000) * 300_000 + 300_000;
  const moves = useMemo(() => {
    const out: (number | null)[] = [];
    const b = bars?.bars || [];
    for (let i = 0; i < 24; i++) {
      const s0 = endMs - (24 - i) * 300_000, s1 = s0 + 300_000;
      const inB = b.filter((x) => x[0] >= s0 && x[0] < s1);
      if (inB.length < 2) { out.push(null); continue; }
      const hi = Math.max(...inB.map((x) => x[2])), lo = Math.min(...inB.map((x) => x[3]));
      out.push((hi - lo) / inB[0][1] * 1e4);
    }
    return out;
  }, [bars, endMs]);
  const cal = useRetail((s) => s.calendar);
  // one label per minute: a US jobs report is three releases at once, and their labels overlapped
  const ann = useMemo(() => {
    const byTime = new Map<number, { r: { currency: string; event: string; impact: string }; n: number }>();
    for (const r of cal?.releases || []) {
      const at = Date.parse(r.utc);
      if (!(Math.abs(at - now) < 7_200_000 && r.impact?.toLowerCase().startsWith('high'))) continue;
      const g = byTime.get(at);
      if (!g) byTime.set(at, { r, n: 1 }); else { g.n++; if (releaseRank(r) < releaseRank(g.r)) g.r = r; }
    }
    return [...byTime.entries()].map(([atMs, { r, n }]) => ({ atMs, label: `${hhmm(atMs)} ${r.currency} ${r.event}${n > 1 ? ` +${n - 1}` : ''}`, tone: 'release' }));
  }, [cal, now]);
  return (
    <div className="card">
      <div className="card-head"><div><h3>News activity and price movement · last 2 hours</h3>
        <p className="lead">Bars count FX headlines every 5 minutes; the line is how far EUR/USD moved in each 5 minutes. Busier news tends to come with bigger moves. News tells you when to expect movement, not which way.</p></div>
        <Chip>{news ? `${news.counts.last_30_min} headlines in 30 min` : 'loading'}</Chip></div>
      <NewsVsMovement counts={counts} moves={moves} endMs={endMs} annotations={ann} />
      <div className="legend"><span><i style={{ background: 'var(--calm)', opacity: 0.5 }} />Headlines (normal)</span><span><i style={{ background: 'var(--busy)' }} />Busier</span><span><i style={{ background: 'var(--vbusy)' }} />Much busier</span><span><i className="line" style={{ background: 'var(--accent)' }} />EUR/USD range in 5 min (<Term word="bps" def={GLOSS.bps} />)</span><span><i className="line" style={{ background: 'var(--release)' }} />Scheduled release</span></div>
    </div>
  );
}

function BestOpportunity() {
  const best = useRetail((s) => s.snapshot?.best_opportunity);
  const today = useRetail((s) => s.snapshot?.opportunities_today);
  const now = useNow(1000);
  const market = fxClosed(now);
  if (!best) return (
    <div className="card"><h3>Best opportunity right now</h3>
      <p className="lead" style={{ margin: '10px 0 14px' }}>{market.closed && market.reopensMs
        ? `The currency market is closed, so there are no live gaps until it reopens (${whenText(market.reopensMs)}).`
        : 'No price gap in the last two minutes. Gaps between venues are short; Arbex shows one here the moment it appears.'}</p>
      <div className="small muted">{today ? `${today.toLocaleString()} found so far today.` : 'None found yet today.'}</div>
      <Link className="btn full" href="/opportunities" style={{ marginTop: 14 }}>See today’s opportunities →</Link></div>
  );
  const venueName = (v: string) => (v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1));
  const pen = best.applied ? best.risk_penalty : 0, stale = best.applied ? best.stale_caution : 0;
  return (
    <div className="card">
      <div className="card-head"><div><h3>Best opportunity right now</h3><p className="lead">{ago(best.ts_ms, now)}</p></div><Chip tone="accent">{best.pair}</Chip></div>
      <div className="grid" style={{ gridTemplateColumns: '1fr 1fr', gap: 10 }}>
        <div style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}><div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}><span className="dot" style={{ background: `var(--${best.buy_venue === 'kraken' ? 'kraken' : 'truefx'})` }} />Buy on {venueName(best.buy_venue)}</div><div className="num" style={{ fontSize: 18, fontWeight: 700 }}>{fmtPrice(best.buy_price, best.pair)}</div></div>
        <div style={{ background: 'var(--bg-subtle)', borderRadius: 12, padding: 12 }}><div className="small" style={{ color: 'var(--text-2)', fontWeight: 500 }}><span className="dot" style={{ background: `var(--${best.sell_venue === 'kraken' ? 'kraken' : 'truefx'})` }} />Sell on {venueName(best.sell_venue)}</div><div className="num" style={{ fontSize: 18, fontWeight: 700 }}>{fmtPrice(best.sell_price, best.pair)}</div></div>
      </div>
      <div className="row" style={{ margin: '14px 0 4px' }}><span style={{ color: 'var(--text-2)' }}><Term word="Gap" def={GLOSS.gap} /></span><b className="num" style={{ fontSize: 15 }}>{best.gap_pips.toFixed(2)} <Term word="pips" def={GLOSS.pip} /></b>
        <span className="small muted">{best.lasted_ms == null ? '' : best.lasted_ms < 500 ? 'seen on one price update' : `lasted ${(best.lasted_ms / 1000).toFixed(1)} s`}</span></div>
      {best.full_diff_pips != null && best.usual_gap_pips != null && <div className="small muted" style={{ marginBottom: 12 }}>
        {best.usual_gap_pips >= 0
          ? `The sell price is ${best.full_diff_pips.toFixed(1)} pips above the buy price; it is usually ${best.usual_gap_pips.toFixed(1)} pips above, so ${best.gap_pips.toFixed(2)} pips is the unusual part Arbex counts as the gap.`
          : `The sell price is ${best.full_diff_pips >= 0 ? `${best.full_diff_pips.toFixed(1)} pips above` : `${Math.abs(best.full_diff_pips).toFixed(1)} pips below`} the buy price; it is usually ${Math.abs(best.usual_gap_pips).toFixed(1)} pips below, so it is ${best.gap_pips.toFixed(2)} pips higher than usual: that is the gap.`}</div>}
      <GapValue buy={best.buy_price} sell={best.sell_price} pair={best.pair} buyVenue={best.buy_venue} sellVenue={best.sell_venue} gapPips={best.gap_pips} lag={best.lag} />
      <div className="row"><b style={{ fontWeight: 500 }}><Term word="Confidence" def={GLOSS.confidence} /></b><span className="grow" /><b className="num" style={{ fontSize: 15 }}>{Math.round(best.confidence * 100)}%</b></div>
      <div className="bar" style={{ height: 8, margin: '6px 0 10px' }}><i style={{ width: `${Math.round(best.confidence * 100)}%` }} /></div>
      {pen > 0 && <div className="row small" style={{ color: 'var(--text-2)', marginBottom: 6 }}><Chip tone="busy">News risk</Chip>−{Math.round(pen * 100)} pts · {best.risk_reason}</div>}
      {stale > 0 && <div className="row small" style={{ color: 'var(--text-2)', marginBottom: 6 }}><Chip>Old quote</Chip>−{Math.round(stale * 100)} pts · one price was {((best.older_leg_age_ms || 0) / 1000).toFixed(1)} s old</div>}
      {pen === 0 && stale === 0 && (best.news_state === 'unavailable'
        ? <div className="row small" style={{ color: 'var(--text-2)' }}><Chip tone="busy">News unavailable</Chip>the news service was not answering, so news could not be checked</div>
        : best.news_state === 'learning'
          ? <div className="row small" style={{ color: 'var(--text-2)' }}><Chip>No deductions</Chip>both prices fresh; Arbex is still learning normal news for this pair</div>
          : <div className="row small" style={{ color: 'var(--text-2)' }}><Chip tone="calm">No deductions</Chip>news calm and both prices fresh</div>)}
      <p className="small muted" style={{ margin: '14px 0' }}>Information only: Arbex shows opportunities, it never places trades. Money values are hypothetical.</p>
      <Link className="btn full" href="/opportunities">See all opportunities →</Link>
    </div>
  );
}

/** Feed mode and real price health: "Live prices" only while live venue quotes are arriving. */
export function PriceStatusChip() {
  const snap = useRetail((s) => s.snapshot);
  const now = useNow(2000);
  if (!snap) return <Chip>Connecting…</Chip>;
  const stale = now > 0 && now - snap.as_of > 10_000;
  const healthy = snap.prices?.healthy ?? 0, total = snap.prices?.total ?? 0;
  if (stale) return <Chip tone="down">Arbex not responding</Chip>;
  if (snap.feed.mode === 'replay') return <Chip tone="release">Replay of a recorded day</Chip>;
  if (snap.feed.mode !== 'live') return <Chip tone="release">{snap.feed.mode || 'Unknown source'}</Chip>;
  if (!total || healthy === 0) return <Chip tone="down">No live prices</Chip>;
  if (healthy < total) return <Chip tone="busy">{`Live prices · ${healthy} of ${total} feeds`}</Chip>;
  return <Chip tone="up">Live prices</Chip>;
}

export function MarketScreen() {
  const snap = useRetail((s) => s.snapshot);
  const news = useRetail((s) => s.news);
  const now = useNow(1000);
  // FX headlines published in the last day, newest by publication time (feeds re-send old stories)
  const top = useMemo<NewsItem[]>(() => (news?.items || [])
    .filter((i) => i.level !== 'not_fx' && (!now || now - (i.published_ms ?? i.received_ms ?? 0) < 86_400_000))
    .sort((a, b) => (b.published_ms ?? b.received_ms ?? 0) - (a.published_ms ?? a.received_ms ?? 0)).slice(0, 5), [news, now]);
  const date = new Date(now);
  return (
    <main className="main">
      <div className="header">
        <div className="title"><h1>Market today</h1>
          <p className="sub">{now ? `${date.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'short' })} · ${hhmm(now)} local · ${date.toISOString().slice(11, 16)} UTC` : ' '}</p></div>
        <PriceStatusChip />
        <Chip>{snap ? `Updated ${ago(snap.as_of, now)}` : 'Waiting for data'}</Chip>
      </div>
      <ReleaseBanner />
      <div className="grid g4">
        {(snap?.pairs || []).filter((p) => p.symbol !== 'USDINR').map((p) => <PairCard key={p.symbol} p={p} />)}
        {!snap && [0, 1, 2, 3].map((i) => <div key={i} className="card pair skeleton" style={{ height: 290 }} />)}
      </div>
      <div className="grid split">
        <div className="stack">
          <NewsMovementCard />
          <div className="card"><h3>How Arbex uses the news</h3>
            <div className="steps">
              <div className="step"><div className="n" style={{ background: 'var(--accent)' }}>1</div><b>News arrives</b><p>Every headline about the euro, dollar, pound, yen or franc is read and scored within seconds.</p></div>
              <div className="step"><div className="n" style={{ background: 'var(--busy)' }}>2</div><b>Arbex compares it with <Term word="normal" def={GLOSS.normal} /></b><p>News that points to bigger moves than usual, or a big scheduled release, means prices are likely to jump.</p></div>
              <div className="step"><div className="n" style={{ background: 'var(--release)' }}>3</div><b><Term word="Confidence" def={GLOSS.confidence} /> is adjusted</b><p>Price gaps on jumpy pairs are trusted a little less, because they tend to vanish before you can act.</p></div>
            </div>
            <div className="note">News never tells Arbex which way a price will go. Our research found direction from news is a coin flip, but the amount of news does predict how much prices move.</div>
          </div>
        </div>
        <div className="stack">
          <BestOpportunity />
          <PnlCard />
          <div className="card"><div className="row" style={{ marginBottom: 12 }}><Icon name="info" /><h3>Words to know</h3></div>
            {([['Pip', GLOSS.pip], ['Arbitrage gap', GLOSS.gap], ['Release', GLOSS.release], ['Confidence', GLOSS.confidence]] as const).map(([t, d]) => (
              <div key={t} style={{ marginBottom: 10 }}><b style={{ fontSize: 13 }}>{t}</b><div className="small" style={{ color: 'var(--text-2)' }}>{d}</div></div>))}
          </div>
        </div>
      </div>
      <div className="card list">
        <div className="list-head"><h3>Headlines that matter right now</h3><Link href="/news" style={{ fontWeight: 600, fontSize: 13 }}>Open News →</Link></div>
        {top.length ? top.map((a) => <ArticleRowWide key={a.id} a={a} />) : <div className="empty">{news ? 'No FX headlines in the recent feed.' : 'Loading headlines…'}</div>}
      </div>
    </main>
  );
}

