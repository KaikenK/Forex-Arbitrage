// One store for the retail dashboard. Filled from app start by lib/retail/live.ts, so every
// screen paints from memory on navigation instead of waiting for a request.
import { create } from 'zustand';
import type { BarsResp, CalendarResp, LedgerEpisode, NewsResp, OppRow, Hourly, Snapshot } from './api';
import { DEFAULT_SETTINGS, SETTINGS_KEY, type LedgerSettings } from './ledger';

export type Quote = [number, number, number]; // [time_ms, bid, ask]
export type Theme = 'light' | 'dark' | null;

export interface PerfSample { ms: number; serverMs: number | null; at: number; n: number; errors: number; p95?: number }

interface RetailState {
  // data
  snapshot: Snapshot | null;
  opps: OppRow[];
  hourly: Hourly[];
  news: NewsResp | null;
  calendar: CalendarResp | null;
  ledger: LedgerEpisode[];            // hypothetical trades, one per gap episode, oldest first
  ledgerDetections: number;
  ledgerSettings: LedgerSettings;
  lastSession: { day: string; episodes: LedgerEpisode[]; detections: number } | null;   // last recorded trading day
  lastSessionOpps: { day: string; rows: OppRow[]; hourly: Hourly[]; count: number } | null;
  bars: Record<string, BarsResp>;
  quotes: Record<string, Record<string, Quote[]>>; // symbol -> venue -> recent quotes (10 min)
  liveStatus: Record<string, unknown> | null;
  semMetrics: Record<string, unknown> | null;
  semStatus: Record<string, unknown> | null;
  wsConnected: boolean;
  lastTickAt: number | null;
  perf: Record<string, PerfSample>;
  // ui
  theme: Theme;
  oppPair: string;
  selectedOppId: string | null;
  articleId: string | null;
  newsFilter: string;
  panelOpen: boolean;
  pair: string;
  // actions
  set: (patch: Partial<RetailState>) => void;
  addOpps: (rows: OppRow[], hourly: Hourly[]) => void;
  addLedger: (episodes: LedgerEpisode[], detections: number) => void;
  setLedgerSettings: (patch: Partial<LedgerSettings>) => void;
  addQuotes: (batch: { symbol: string; venue: string; q: Quote }[]) => void;
  notePerf: (name: string, ms: number, serverMs: number | null, ok: boolean) => void;
}

const QUOTE_WINDOW_MS = 10 * 60 * 1000;
const MAX_OPPS = 5000;
const MAX_LEDGER = 20000;
const samples: Record<string, number[]> = {};

export const useRetail = create<RetailState>((set, get) => ({
  snapshot: null, opps: [], hourly: [], news: null, calendar: null, bars: {}, quotes: {},
  ledger: [], ledgerDetections: 0, ledgerSettings: DEFAULT_SETTINGS, lastSession: null, lastSessionOpps: null,
  liveStatus: null, semMetrics: null, semStatus: null, wsConnected: false, lastTickAt: null, perf: {},
  theme: null, oppPair: 'All pairs', selectedOppId: null, articleId: null, newsFilter: 'All', panelOpen: true, pair: 'EUR/USD',

  set: (patch) => set(patch),

  addOpps: (rows, hourly) => {
    if (!rows.length) { set({ hourly }); return; }
    const seen = new Set(get().opps.map((r) => r.id));
    const fresh = rows.filter((r) => !seen.has(r.id));
    const merged = fresh.length ? [...get().opps, ...fresh].slice(-MAX_OPPS) : get().opps;
    set({ opps: merged, hourly });
  },

  addLedger: (episodes, detections) => {
    if (!episodes.length) { set({ ledgerDetections: detections }); return; }
    // an open episode is re-sent with more detections: replace it by id
    const byId = new Map(get().ledger.map((e) => [e.id, e] as const));
    for (const e of episodes) byId.set(e.id, e);
    const merged = [...byId.values()].sort((a, b) => a.start_ms - b.start_ms).slice(-MAX_LEDGER);
    set({ ledger: merged, ledgerDetections: detections });
  },

  setLedgerSettings: (patch) => {
    const next = { ...get().ledgerSettings, ...patch };
    set({ ledgerSettings: next });
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(next)); } catch { /* storage unavailable */ }
  },

  addQuotes: (batch) => {
    if (!batch.length) return;
    const quotes = { ...get().quotes };
    const now = Date.now();
    const touched = new Set<string>();
    for (const { symbol, venue, q } of batch) {
      const bySym = (quotes[symbol] = touched.has(symbol) ? quotes[symbol] : { ...(quotes[symbol] || {}) });
      touched.add(symbol);
      const arr = bySym[venue] ? bySym[venue].slice() : [];
      if (!arr.length || q[0] > arr[arr.length - 1][0]) arr.push(q);
      while (arr.length && now - arr[0][0] > QUOTE_WINDOW_MS) arr.shift();
      bySym[venue] = arr;
    }
    set({ quotes, lastTickAt: now });
  },

  notePerf: (name, ms, serverMs, ok) => {
    const s = (samples[name] = samples[name] || []);
    if (ok) { s.push(ms); if (s.length > 200) s.shift(); }
    const prev = get().perf[name];
    const sorted = s.slice().sort((a, b) => a - b);
    const p95 = sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] : undefined;
    set({ perf: { ...get().perf, [name]: { ms: ok ? ms : prev?.ms ?? 0, serverMs, at: Date.now(), n: (prev?.n || 0) + 1, errors: (prev?.errors || 0) + (ok ? 0 : 1), p95 } } });
  },
}));

/**
 * The pair's headline price from the live quote stream: TrueFX (the interbank market) when its latest quote
 * is fresh and usable, else another venue with a usable spread. Averaging venues gave a price neither quotes
 * (they sit 2-8 pips apart, and Kraken's USD/JPY bid and ask are hundreds of pips apart).
 */
export function refMid(quotes: Record<string, Quote[]> | undefined, pair: string, maxAgeMs = 15_000): number | null {
  if (!quotes) return null;
  const pip = pair.includes('JPY') ? 0.01 : 0.0001, now = Date.now();
  const venues = Object.keys(quotes).sort((a, b) => (a === 'truefx' ? -1 : b === 'truefx' ? 1 : 0));
  for (const v of venues) {
    const q = quotes[v][quotes[v].length - 1];
    if (q && q[1] && q[2] && now - q[0] <= maxAgeMs && (q[2] - q[1]) / pip <= 20) return (q[1] + q[2]) / 2;
  }
  return null;
}

/** Latest mid across venues for a symbol, from the live quote stream. */
export function liveMid(quotes: Record<string, Quote[]> | undefined): number | null {
  if (!quotes) return null;
  const mids: number[] = [];
  for (const arr of Object.values(quotes)) {
    const q = arr[arr.length - 1];
    if (q && q[1] && q[2]) mids.push((q[1] + q[2]) / 2);
  }
  return mids.length ? mids.reduce((a, b) => a + b, 0) / mids.length : null;
}
