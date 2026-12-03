// The retail dashboard's single live engine: one WebSocket for venue ticks and one scheduler
// that fetches each /ui resource once for every screen. Started once by the app shell and kept
// for the life of the tab, so navigating between screens never reconnects or refetches.
import { useEffect } from 'react';
import { getJson, SYMBOLS, WS_BASE, type BarsResp, type CalendarResp, type Hourly, type LedgerEpisode, type LedgerResp, type NewsResp, type OppRow, type OppsResp, type Snapshot } from './api';
import { DEFAULT_SETTINGS, SETTINGS_KEY, type LedgerSettings } from './ledger';
import { useRetail, type Quote } from './store';

interface Job {
  name: string;
  every: number;                // ms between the end of one fetch and the start of the next
  path: () => string | null;    // null = skip this round
  apply: (data: unknown) => void;
  when?: () => boolean;         // only while a screen has registered interest
}

const interest = new Map<string, number>();
const kicks = new Set<() => void>();
let started = false;
let lastOppTs = 0;
let lastLedgerAt = 0;
let lastFeed = '';

declare global {
  interface Window { __arbexPerf?: { wsOpens: number; ticks: number; msgs: number; startedAt: number; tickAgeMs: number[] } }
}

const venueOf = (id: string) => (id.split('_').filter((p) => p !== 'replay' && p !== 'spot')[0] || id);

function jobs(): Job[] {
  const st = useRetail.getState;
  return [
    {
      name: 'snapshot', every: 2000, path: () => '/ui/snapshot',
      apply: (d) => {
        const snap = d as Snapshot;
        // a feed switch (live <-> replay): forget the old feed's prices, gaps and money in this tab too,
        // or a replay's prices show up as spikes in the live charts (the backend resets its own state)
        const feed = `${snap.feed?.mode}|${snap.feed?.replay_session ?? ''}`;
        if (lastFeed && feed !== lastFeed) {
          lastOppTs = 0; lastLedgerAt = 0;
          st().set({ quotes: {}, opps: [], hourly: [], ledger: [], ledgerDetections: 0, bars: {}, selectedOppId: null });
          kicks.forEach((k) => k());
        }
        lastFeed = feed;
        st().set({ snapshot: snap });
      },
    },
    {
      name: 'opportunities', every: 1000,
      path: () => `/ui/opportunities?minutes=480&limit=5000${lastOppTs ? `&since_ms=${lastOppTs}` : ''}`,
      apply: (d) => {
        const r = d as OppsResp;
        for (const row of r.rows) if (row.ts_ms > lastOppTs) lastOppTs = row.ts_ms;
        st().addOpps(r.rows, r.hourly);
      },
    },
    {
      // hypothetical P&L: the whole day once, then only episodes still open or new (re-sent episodes replace by id)
      name: 'ledger', every: 5000,
      path: () => `/ui/ledger?minutes=1440${lastLedgerAt ? `&since_ms=${lastLedgerAt - 15_000}` : ''}`,
      apply: (d) => { const r = d as LedgerResp; lastLedgerAt = r.as_of; st().addLedger(r.episodes, r.detections); },
    },
    {
      // the most recent recorded day before today, shown when today has no gaps yet (weekends, early mornings)
      name: 'last_session', every: 600_000, path: () => '/ui/ledger/days',
      apply: (d) => {
        const today = new Date().toISOString().slice(0, 10);
        const day = ((d as { days: { day: string; bytes: number }[] }).days || []).find((x) => x.day < today && x.bytes > 0);
        if (!day || (st().lastSession?.day === day.day && st().lastSessionOpps?.day === day.day)) return;
        getJson<{ day: string; episodes: LedgerEpisode[]; detections: number }>(`/ui/ledger/day/${day.day}`)
          .then((r) => st().set({ lastSession: { day: r.data.day, episodes: r.data.episodes, detections: r.data.detections } }))
          .catch(() => { /* display only */ });
        getJson<{ day: string; rows: OppRow[]; hourly: Hourly[]; count: number }>(`/ui/opportunities/day/${day.day}`)
          .then((r) => st().set({ lastSessionOpps: { day: r.data.day, rows: r.data.rows, hourly: r.data.hourly, count: r.data.count } }))
          .catch(() => { /* display only */ });
      },
    },
    { name: 'news', every: 5000, path: () => '/ui/news?limit=120', apply: (d) => st().set({ news: d as NewsResp }) },
    { name: 'calendar', every: 300_000, path: () => '/ui/calendar?hours=168&past_hours=72', apply: (d) => st().set({ calendar: d as CalendarResp }) },
    ...SYMBOLS.map((sym): Job => ({
      name: `bars:${sym}`, every: 60_000, path: () => `/ui/bars/${sym}?minutes=1440`,
      apply: (d) => st().set({ bars: { ...st().bars, [sym]: d as BarsResp } }),
    })),
    { name: 'live_status', every: 3000, when: () => (interest.get('status') || 0) > 0, path: () => '/live/status', apply: (d) => st().set({ liveStatus: d as Record<string, unknown> }) },
    { name: 'sem_metrics', every: 5000, when: () => (interest.get('status') || 0) > 0, path: () => '/sentiment/metrics', apply: (d) => st().set({ semMetrics: d as Record<string, unknown> }) },
    { name: 'sem_status', every: 10_000, when: () => (interest.get('status') || 0) > 0, path: () => '/sentiment/status?pair=EUR/USD', apply: (d) => st().set({ semStatus: d as Record<string, unknown> }) },
  ];
}

function runJob(job: Job) {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let running = false;
  const tick = async () => {
    timer = null;
    if (running) return;
    const active = !job.when || job.when();
    const path = active ? job.path() : null;
    if (path) {
      running = true;
      try {
        const r = await getJson<unknown>(path);
        job.apply(r.data);
        useRetail.getState().notePerf(job.name, r.ms, r.serverMs, true);
      } catch {
        useRetail.getState().notePerf(job.name, 0, null, false);
      } finally {
        running = false;
      }
    }
    // background tabs poll five times less often; interest-gated jobs re-check every second
    const wait = !active ? 1000 : document.hidden ? job.every * 5 : job.every;
    timer = setTimeout(tick, wait);
  };
  kicks.add(() => { if (timer) { clearTimeout(timer); timer = null; void tick(); } });
  void tick();
}

function seedPrices() {
  for (const sym of SYMBOLS) {
    getJson<{ series: { venue: string; points: [number, number, number][] }[] }>(`/ui/prices/${sym}?seconds=600`)
      .then((r) => {
        const batch = r.data.series.flatMap((s) => s.points.map((p) => ({ symbol: sym, venue: s.venue, q: p as Quote })));
        batch.sort((a, b) => a.q[0] - b.q[0]);
        useRetail.getState().addQuotes(batch);
        useRetail.getState().notePerf('prices_seed', r.ms, r.serverMs, true);
      })
      .catch(() => useRetail.getState().notePerf('prices_seed', 0, null, false));
  }
}

function openSocket() {
  const perf = window.__arbexPerf!;
  let pending: { symbol: string; venue: string; q: Quote }[] = [];
  let flushTimer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => { flushTimer = null; const b = pending; pending = []; useRetail.getState().addQuotes(b); };

  const connect = () => {
    // /ws/ui carries only venue ticks as {s, v, b, a, t}: no order books, stats or state updates
    const ws = new WebSocket(`${WS_BASE}/ws/ui`);
    perf.wsOpens += 1;
    ws.onopen = () => useRetail.getState().set({ wsConnected: true });
    ws.onclose = () => { useRetail.getState().set({ wsConnected: false }); setTimeout(connect, 2000); };
    ws.onerror = () => ws.close();
    ws.onmessage = (ev) => {
      perf.msgs += 1;
      if (typeof ev.data !== 'string' || ev.data.charCodeAt(2) !== 115) return; // '{"s"...': ticks only
      let m: { s?: string; v?: string; b?: number; a?: number; t?: number };
      try { m = JSON.parse(ev.data); } catch { return; }
      if (!m.s || !m.v || !m.b || !m.a) return;
      const t = m.t || Date.now();
      perf.ticks += 1;
      const age = Date.now() - t;
      perf.tickAgeMs.push(age);
      if (perf.tickAgeMs.length > 500) perf.tickAgeMs.shift();
      pending.push({ symbol: m.s, venue: venueOf(m.v), q: [t, m.b, m.a] });
      if (!flushTimer) flushTimer = setTimeout(flush, 100); // at most ten store updates a second
    };
  };
  connect();
}

/** Start the engine once per tab. */
export function startLive() {
  if (started || typeof window === 'undefined') return;
  started = true;
  window.__arbexPerf = { wsOpens: 0, ticks: 0, msgs: 0, startedAt: Date.now(), tickAgeMs: [] };
  try {
    const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || 'null') as Partial<LedgerSettings> | null;
    if (saved && typeof saved === 'object') useRetail.getState().set({ ledgerSettings: { ...DEFAULT_SETTINGS, ...saved } });
  } catch { /* storage unavailable or bad JSON: defaults */ }
  for (const job of jobs()) runJob(job);
  seedPrices();
  openSocket();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) kicks.forEach((k) => k()); });
}

/** A screen that needs an interest-gated resource (e.g. 'status') registers while mounted. */
export function useInterest(name: string) {
  useEffect(() => {
    interest.set(name, (interest.get(name) || 0) + 1);
    kicks.forEach((k) => k());
    return () => { interest.set(name, Math.max(0, (interest.get(name) || 1) - 1)); };
  }, [name]);
}
