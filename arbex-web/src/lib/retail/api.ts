// Types and fetch helper for the retail dashboard's /ui/* routes (backend/server/ui_routes.py).

export const API_BASE = process.env.NEXT_PUBLIC_ARBEX_API_BASE_URL || 'http://127.0.0.1:8000';
export const WS_BASE = process.env.NEXT_PUBLIC_ARBEX_WS_BASE_URL || 'ws://127.0.0.1:8000';

export type NewsLevel = 'calm' | 'busy' | 'very_busy' | 'unknown' | 'release' | 'not_fx';

export interface Venue { id: string; venue: string; bid: number | null; ask: number | null; age_ms: number | null; healthy: boolean; spread_pips: number | null }
export interface ReleaseRef { minutes?: number; event?: string; minutes_ago?: number; pair?: string }
export interface PairSnap {
  symbol: string; pair: string; mid: number | null; venues: Venue[];
  open: { date: string; mid: number; ts_ms: number } | null; change_pct: number | null;
  news: {
    ratio: number | null; level: NewsLevel; expected_move_bps: number | null; normal_move_bps: number | null;
    baseline_items: number | null; recent_items: number | null; release_window: unknown;
    next_release: ReleaseRef | null; last_release: ReleaseRef | null;
  };
  spark: number[];
}
export interface OppRow {
  id: string; ts_ms: number; pair: string; buy_venue: string; sell_venue: string;
  buy_price: number | null; sell_price: number | null; gap_pips: number; confidence: number; raw_confidence: number;
  risk_penalty: number; stale_caution: number; older_leg_age_ms: number | null; applied: boolean;
  risk_ratio: number | null; expected_move_bps: number | null; release_proximity: unknown; risk_reason: string | null;
  shadow_penalty: number; lasted_ms?: number | null;
  /** on the snapshot's best opportunity: why it looks like a lagging venue, or null */
  lag?: string | null;
  // the shown prices differ by the full difference = the venues' usual offset + the detected (unusual) gap
  full_diff_pips?: number | null; usual_gap_pips?: number | null;
  news_state?: 'ok' | 'learning' | 'unavailable';
}
export interface Snapshot {
  as_of: number; feed: { mode: string | null; replay_session: string | null }; pairs: PairSnap[];
  best_opportunity: OppRow | null; next_release: (ReleaseRef & { pair: string }) | null; news_status: string | null;
  opportunities_today: number;
  prices?: { healthy: number; total: number };
  news_service?: { status: string | null; age_s: number | null };
}
/** One hypothetical trade per gap episode (backend/server/paper_ledger.py); values per unit of base currency. */
export interface LedgerEpisode {
  id: string; pair: string; start_ms: number; end_ms: number; detections: number;
  buy_venue: string; sell_venue: string; buy_price: number; sell_price: number;
  full_diff_pips: number; usual_gap_pips: number; gap_pips: number; max_gap_pips: number;
  gross_usd_per_unit: number; unusual_usd_per_unit: number; notional_usd_per_unit: number;
  confidence: number | null; risk_penalty: number; risk_ratio: number | null; release: boolean;
  /** why the gap looks like one venue lagging the other (paper_ledger.flag_lags), or null */
  lag?: string | null;
}
export interface LedgerResp { as_of: number; episodes: LedgerEpisode[]; tolerance_ms: number; detections: number;
  defaults: { notional: number; kraken_fee: number; other_fee: number } }
export interface Hourly { hour: string; count: number; penalised: number; median_gap_pips: number | null }
export interface OppsResp { pair: string; rows: OppRow[]; hourly: Hourly[]; summary: Record<string, number | null> }
export interface NewsPairScore { expected_move_bps: number | null; ratio_to_normal: number | null; basis: string | null; priced_in: boolean | null; post_arrival_move_bps: number | null }
export interface NewsRelease { release_event?: string; release_currency?: string; release_utc?: string; actual?: unknown; forecast?: unknown; standardized_surprise?: number | null; minutes_since_release?: number | null; priced_in?: boolean | null }
export interface NewsItem {
  id: string; headline: string; source: string; url: string | null; received_at: string | null; received_ms: number | null;
  published_at: string | null; published_ms: number | null; sentiment: number | null; confidence: number | null; drivers: string[];
  pairs: Record<string, NewsPairScore>; relevant_pairs: string[]; currencies: string[]; release: NewsRelease | null;
  level: NewsLevel; top_ratio: number | null; delay_ms: number | null;
}
export interface NewsResp { items: NewsItem[]; counts: { last_5_min: number; last_30_min: number; pulse_5min_2h: number[] }; pairs: Record<string, { ratio: number | null; level: NewsLevel }> }
export interface CalRelease { utc: string; currency: string; event: string; impact: string; forecast: string | null; previous: string | null; minutes_from_now: number | null }
export interface CalendarResp { available: boolean; releases: CalRelease[]; stale?: boolean; detail?: string }
export type BarRow = [number, number, number, number, number, number];
export interface BarsResp { symbol: string; pair: string; venue: string | null; bars: BarRow[]; by_venue?: Record<string, BarRow[]> }

export interface FetchResult<T> { data: T; ms: number; serverMs: number | null }

/** GET JSON, timing the round trip and reading the backend's Server-Timing header. */
export async function getJson<T>(path: string, signal?: AbortSignal): Promise<FetchResult<T>> {
  const t0 = performance.now();
  const res = await fetch(`${API_BASE}${path}`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  const data = (await res.json()) as T;
  const st = res.headers.get('server-timing');
  const m = st ? /dur=([\d.]+)/.exec(st) : null;
  return { data, ms: performance.now() - t0, serverMs: m ? Number(m[1]) : null };
}

export const SYMBOLS = ['EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF'] as const;
export const pairOf = (sym: string) => (sym.length === 6 ? `${sym.slice(0, 3)}/${sym.slice(3)}` : sym);
export const symOf = (pair: string) => pair.replace('/', '').toUpperCase();
export const pipSize = (pair: string) => (pair.includes('JPY') ? 0.01 : 0.0001);
export const decimals = (pair: string) => (pair.includes('JPY') ? 3 : 5);
