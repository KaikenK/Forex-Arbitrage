'use client';

import { useMemo } from 'react';
import { useRetail } from '@/lib/retail/store';
import { symOf, type NewsItem } from '@/lib/retail/api';
import { MomentChart, PulseBars } from '../charts';
import { ArticleRowCompact } from './shared';
import { ReactionTable } from './Reaction';
import { pairForCurrency } from '@/lib/retail/reaction';
import { SYMBOLS, pairOf } from '@/lib/retail/api';

const TRACKED: string[] = SYMBOLS.map((s) => pairOf(s));
import { CCY_NAME, Chip, GLOSS, Icon, Term, ago, fmtFigure, hhmm, levelName, levelTone, minutesText } from '../ui';
import { useNow } from './Market';

const FILTERS = ['All', 'EUR', 'USD', 'GBP', 'JPY', 'CHF'];

function plainEnglish(a: NewsItem): string {
  const names = a.currencies.map((c) => CCY_NAME[c] || c);
  if (a.release) {
    const r = a.release;
    return `This reports a scheduled number (${r.release_event || 'economic release'}). ${r.actual != null && r.forecast != null ? `It came in at ${fmtFigure(r.actual)} against ${fmtFigure(r.forecast)} expected. ` : ''}Prices react to numbers like this within about a minute, usually before articles are written.`;
  }
  if (!names.length) return 'This headline is not about a currency Arbex follows. Arbex reads it, but it does not change anything for your pairs.';
  const rel = a.relevant_pairs.filter((p) => a.pairs[p]?.ratio_to_normal != null);
  const top = rel.sort((x, y) => (a.pairs[y].ratio_to_normal || 0) - (a.pairs[x].ratio_to_normal || 0))[0];
  const size = top ? a.pairs[top].ratio_to_normal! : null;
  return `A headline about the ${names.join(' and ')}. ${size != null ? (size >= 1.5 ? `Arbex’s model expects price moves about ${size.toFixed(1)} times bigger than normal for ${top} after news like this, so it is more careful with ${top} price gaps for the next hour.` : `Arbex’s model expects about normal-sized moves for ${top} after news like this.`) : ''} It says nothing reliable about which way the price will go.`;
}

function Panel({ a }: { a: NewsItem | undefined }) {
  const open = useRetail((s) => s.panelOpen);
  const set = useRetail((s) => s.set);
  const opps = useRetail((s) => s.opps);
  // a pair Arbex records prices for (USD/INR has no live feed in this setup), else the release's pair
  const firstPair = a?.relevant_pairs.find((p) => TRACKED.includes(p))
    || (a?.release?.release_currency ? pairForCurrency(a.release.release_currency) || undefined : undefined)
    || a?.relevant_pairs[0];
  const bars = useRetail((s) => (firstPair ? s.bars[symOf(firstPair)] : undefined));
  const cal = useRetail((s) => s.calendar);
  const now = useNow(5000);
  const effect = useMemo(() => {
    if (!a?.received_ms) return null;
    const after = opps.filter((r) => a.relevant_pairs.includes(r.pair) && r.ts_ms >= a.received_ms! && r.ts_ms <= a.received_ms! + 3_600_000);
    const pen = after.filter((r) => r.risk_penalty > 0 || (!r.applied && r.shadow_penalty > 0));
    const avg = pen.length ? pen.reduce((s, r) => s + (r.applied ? r.risk_penalty : r.shadow_penalty), 0) / pen.length : 0;
    return { n: after.length, pen: pen.length, avg };
  }, [a, opps]);
  if (!a) return <aside className={`panel ${open ? '' : 'closed'}`}><div className="empty">Pick a headline to see what it means.</div></aside>;
  const mood = a.sentiment ?? 0, main = a.currencies[0], ccy = main ? CCY_NAME[main] : 'currency';
  // the number, its label and its bps all describe the same pair: the one with the largest ratio
  const topPair = a.relevant_pairs.filter((p) => a.pairs[p]?.ratio_to_normal != null)
    .sort((x, y) => (a.pairs[y].ratio_to_normal || 0) - (a.pairs[x].ratio_to_normal || 0))[0];
  const ratio = topPair ? a.pairs[topPair].ratio_to_normal : null;
  const rel = a.release;
  const relMs = rel?.release_utc ? Date.parse(rel.release_utc) : null;
  // written like the calendar writes it ("92K", "0.3%"), using the calendar row's forecast as the pattern
  const like = rel ? cal?.releases.find((x) => x.event === rel.release_event && relMs != null && Math.abs(Date.parse(x.utc) - relMs) < 60_000)?.forecast ?? null : null;
  return (
    <aside className={`panel ${open ? '' : 'closed'}`} id="panel">
      <div className="row"><Chip>{a.source}</Chip><span className="small muted">{hhmm(a.received_ms)} · {ago(a.received_ms, now)}</span><span className="grow" />
        <button onClick={() => set({ panelOpen: false })} style={{ border: 0, background: 'none', color: 'var(--text-3)' }} aria-label="Close"><Icon name="close" size={18} /></button></div>
      <div><h2>{a.headline}</h2>
        {a.url && <a href={a.url} target="_blank" rel="noopener noreferrer" className="row small" style={{ marginTop: 10, fontWeight: 600, fontSize: 13 }}><Icon name="link" size={16} />Read the original article</a>}
        {a.delay_ms != null && a.delay_ms > 60_000 && <div className="small muted" style={{ marginTop: 6 }}>Published {a.delay_ms > 86_400_000 ? `${Math.round(a.delay_ms / 86_400_000)} days` : minutesText(a.delay_ms / 60000)} before Arbex received it{a.delay_ms > 3_600_000 ? ' (an older story re-sent by the feed)' : ''}.</div>}</div>
      <div className="sec"><p className="label-up">In plain English</p><p>{plainEnglish(a)}</p></div>
      {rel && <div className="sec"><p className="label-up">The release</p>
        <div className="row" style={{ marginBottom: 10 }}><Chip tone="release">{rel.release_event || 'Release'}</Chip>{relMs && <span className="small muted">published {hhmm(relMs)}</span>}</div>
        <div className="vs"><div><div className="k">Expected</div><div className="v num">{like || fmtFigure(rel.forecast)}</div></div><div><div className="k">Actual</div><div className="v num">{fmtFigure(rel.actual, like)}</div></div><div><div className="k"><Term word="Surprise" def={GLOSS.surprise} /></div><div className="v num">{rel.standardized_surprise != null ? `${rel.standardized_surprise > 0 ? '+' : ''}${rel.standardized_surprise.toFixed(1)}σ` : '—'}</div></div></div>
        {rel.minutes_since_release != null && (rel.minutes_since_release >= 1
          ? <div className="effect" style={{ background: 'var(--release-soft)', marginTop: 10 }}><div className="big num" style={{ color: 'var(--release)', fontSize: 18 }}>{Math.round(rel.minutes_since_release)} min</div><div className="small" style={{ color: 'var(--text-2)' }}><b style={{ color: 'var(--text)', fontSize: 13 }}>Already priced in</b><br />This article arrived {Math.round(rel.minutes_since_release)} minutes after the number. Markets react within about one minute.</div></div>
          : <div className="effect" style={{ background: 'var(--release-soft)', marginTop: 10 }}><div className="big num" style={{ color: 'var(--release)', fontSize: 18 }}>&lt;1 min</div><div className="small" style={{ color: 'var(--text-2)' }}><b style={{ color: 'var(--text)', fontSize: 13 }}>Arrived within the first minute</b><br />The price may still be reacting: most of the move happens in the first minute after the number.</div></div>)}
      </div>}
      <div className="sec"><p className="label-up">What it touches</p>
        <div className="row" style={{ flexWrap: 'wrap' }}>{a.currencies.length ? a.currencies.map((c, i) => <Chip key={c} tone={i === 0 ? 'accent' : ''}>{`${c}${i === 0 ? ' · main currency' : ''}`}</Chip>) : <span className="small muted">No currency Arbex follows</span>}
          {a.relevant_pairs.map((p) => <Chip key={p}>{p}</Chip>)}</div></div>
      <div className="sec"><p className="label-up">Tone of the article</p>
        <div className="scale"><div className="mk" style={{ left: `${(Math.max(-1, Math.min(1, mood)) + 1) / 2 * 100}%`, background: `var(--${mood < -0.2 ? 'down' : mood > 0.2 ? 'up' : 'text-3'})` }} /></div>
        <div className="row small muted"><span>Negative</span><span className="grow" style={{ textAlign: 'center' }}>Neutral</span><span>Positive</span></div>
        <p className="small" style={{ marginTop: 8 }}>Read as {mood < -0.2 ? 'negative' : mood > 0.2 ? 'positive' : mood < -0.05 ? 'slightly negative' : mood > 0.05 ? 'slightly positive' : 'neutral'} (FinBERT tone {mood >= 0 ? '+' : '−'}{Math.abs(mood).toFixed(2)} on a −1 to +1 scale). Shown for context only: our research found that the tone of an article does not predict which way the {ccy} goes next.</p></div>
      {a.relevant_pairs.length > 0 && ratio != null && <div className="sec"><p className="label-up">How big a move could follow</p>
        <div className="row" style={{ gap: 12 }}><span className="num" style={{ fontSize: 30, fontWeight: 700, color: `var(--${levelTone(a.level) || 'text'})` }}>{ratio.toFixed(1)}×</span>
          <div><b style={{ fontSize: 13 }}>{ratio >= 1.5 ? 'bigger than' : 'about'} <Term word="normal" def={GLOSS.normal} /> for {topPair}</b>
            <div className="small" style={{ color: 'var(--text-2)' }}>Expected move after news like this ≈ {topPair ? a.pairs[topPair]?.expected_move_bps?.toFixed(0) ?? '—' : '—'} <Term word="bps" def={GLOSS.bps} />. This is a model estimate of size, not direction.</div></div></div>
        <div className="gauge"><div className="seg" style={{ left: 0, width: '24%', background: 'var(--calm)' }} /><div className="seg" style={{ left: '25%', width: '49%', background: 'var(--busy)' }} /><div className="seg" style={{ left: '75%', width: '25%', background: 'var(--vbusy)' }} /><div className="needle" style={{ left: `${Math.min(100, ratio / 4 * 100)}%` }} />
          <span className="lab" style={{ left: 0 }}>Normal</span><span className="lab num" style={{ left: '47%' }}>2×</span><span className="lab num" style={{ left: '72%' }}>3×</span><span className="lab num" style={{ right: 0 }}>4×</span></div></div>}
      {firstPair && a.received_ms && <div className="sec"><p className="label-up">What {firstPair} did</p>
        <MomentChart bars={bars?.bars || []} markMs={a.received_ms} markLabel={`${hhmm(a.received_ms)} Arbex received it`} firstMs={relMs ?? a.published_ms} firstLabel={relMs ? `${hhmm(relMs)} release` : a.published_ms ? `${hhmm(a.published_ms)} published` : undefined} firstTone={relMs ? 'release' : 'busy'} />
        <p className="small" style={{ marginTop: 8 }}>The shaded stretch is the time between {relMs ? 'the release' : 'publication'} and Arbex receiving the article. Moves usually happen early in that stretch; news explains moves, it rarely gets there first.</p></div>}
      {firstPair && (relMs ?? a.published_ms ?? a.received_ms) && <div className="sec"><p className="label-up">What {firstPair} actually did</p>
        <ReactionTable pair={firstPair} anchorMs={(relMs ?? a.published_ms ?? a.received_ms)!} what={relMs ? 'the release' : a.published_ms ? 'publication' : 'arrival'} />
        <p className="small muted" style={{ marginTop: 8 }}>Measured from the prices Arbex recorded, not predicted. “Normal” is the typical move over the same number of minutes today.</p></div>}
      <div className="sec"><p className="label-up">Effect on opportunities</p>
        {effect && effect.pen > 0 ? <div className="effect"><div className="big num">−{Math.round(effect.avg * 100)}</div><div><b style={{ fontSize: 13 }}>Average confidence points taken off</b><div className="small" style={{ color: 'var(--text-2)' }}>{effect.pen} of {effect.n} gaps on {a.relevant_pairs.join(', ')} in the hour after this headline were trusted less because news was busy.</div></div></div>
          : <div className="effect" style={{ background: 'var(--calm-soft)' }}><div className="big num" style={{ color: 'var(--calm)' }}>0</div><div className="small" style={{ color: 'var(--text-2)' }}><b style={{ color: 'var(--text)', fontSize: 13 }}>No change so far</b><br />{effect && effect.n ? `${effect.n} gaps since, none lowered for news.` : 'No price gaps on these pairs since this headline.'}</div></div>}
      </div>
    </aside>
  );
}

/** The news service's real state (from the backend's last currency-index fetch), never a fixed "Live". */
export function NewsStatusChip() {
  const ns = useRetail((s) => s.snapshot?.news_service);
  if (!ns || !ns.status) return <Chip>Checking news service…</Chip>;
  if (ns.status === 'live' && (ns.age_s ?? 0) < 120) return <Chip tone="up">News service live</Chip>;
  if (ns.status === 'live') return <Chip tone="busy">{`News delayed · ${Math.round((ns.age_s ?? 0) / 60)} min`}</Chip>;
  return <Chip tone="down">News service unavailable</Chip>;
}

export function NewsScreen() {
  const news = useRetail((s) => s.news);
  const filter = useRetail((s) => s.newsFilter);
  const articleId = useRetail((s) => s.articleId);
  const set = useRetail((s) => s.set);
  const now = useNow(10_000);
  // FX headlines by default; headlines about nothing Arbex follows sit behind "Other news"
  const items = useMemo(() => (news?.items || []).filter((a) =>
    filter === 'Other news' ? a.level === 'not_fx'
      : a.level === 'not_fx' ? false
      : filter === 'All' ? true : filter === 'Big move likely' ? a.level === 'busy' || a.level === 'very_busy' : filter === 'Releases' ? !!a.release : a.currencies.includes(filter))
    // by publication time: a feed re-sending a days-old story must not put it at the top
    .sort((x, y) => (y.published_ms ?? y.received_ms ?? 0) - (x.published_ms ?? x.received_ms ?? 0)), [news, filter]);
  const selected = (news?.items || []).find((a) => a.id === articleId) || items[0];
  // (the list is newest first by publication time; the panel opens on the newest)
  // rows show only a time, so headlines from earlier days sit under a day heading (the list keeps
  // headlines from several days, and "14:30" under "Earlier" read as out of order)
  const groups = useMemo(() => {
    const g = new Map<string, NewsItem[]>();
    const day = (ms: number) => new Date(ms).toDateString();
    const today = day(now), yesterday = day(now - 86_400_000);
    for (const a of items) {
      const t = a.published_ms ?? a.received_ms ?? 0, age = now - t;
      const label = age < 900_000 ? 'LAST 15 MINUTES' : age < 3_600_000 ? 'LAST HOUR' : day(t) === today ? 'EARLIER TODAY'
        : day(t) === yesterday ? 'YESTERDAY' : new Date(t).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' }).toUpperCase();
      const xs = g.get(label); if (xs) xs.push(a); else g.set(label, [a]);
    }
    return [...g.entries()];
  }, [items, now]);
  const eur = news?.pairs['EUR/USD'];
  return (
    <div className="with-panel">
      <main className="main">
        <div className="header"><div className="title"><h1>News</h1><p className="sub">Every headline that can move the euro, dollar, pound, yen or franc, as it arrives. Click one to see what it means.</p></div><NewsStatusChip /></div>
        <div className="card pulse"><div><b style={{ fontSize: 13 }}>News pulse · last 2 hours</b><div className="small muted">Headlines every 5 minutes · {news ? `${news.counts.last_5_min} in the last 5 min` : 'loading'}</div></div>
          <div className="pulse-bars"><PulseBars counts={news?.counts.pulse_5min_2h || new Array(24).fill(0)} /></div>
          <div style={{ textAlign: 'right' }}><div className="small muted">EUR/USD right now</div><Chip tone={levelTone(eur?.level)}>{eur?.ratio != null ? `${levelName(eur.level)} · ${eur.ratio.toFixed(1)}×` : 'Learning'}</Chip></div></div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <div className="tabs">{FILTERS.map((t) => <button key={t} className={`tab ${filter === t ? 'on' : ''}`} onClick={() => set({ newsFilter: t })}>{t}</button>)}</div><span className="grow" />
          <div className="tabs">{['Big move likely', 'Releases', 'Other news'].map((t) => <button key={t} className={`tab ${filter === t ? 'on' : ''}`} onClick={() => set({ newsFilter: filter === t ? 'All' : t })}>{t === 'Other news' && news ? `Other news (${news.items.filter((a) => a.level === 'not_fx').length})` : t}</button>)}</div>
        </div>
        <div className="card list">
          {!news && <div className="empty">Loading headlines…</div>}
          {news && !items.length && <div className="empty">No headlines match this filter.</div>}
          {groups.map(([label, xs]) => <div key={label}><div className="group">{label}</div>{xs.map((a) => <ArticleRowCompact key={a.id} a={a} selected={selected?.id === a.id} onSelect={(id) => set({ articleId: id, panelOpen: true })} />)}</div>)}
        </div>
        <p className="small muted">{news ? `${news.items.length} recent headlines, ${news.items.filter((a) => a.level === 'not_fx').length} of them not about a currency Arbex follows. “Big move likely” shows headlines after which Arbex’s model expects moves at least 1.5× normal (busy) or 3× (very busy). The pulse counts FX headlines only.` : ''}</p>
      </main>
      <Panel a={selected} />
    </div>
  );
}
