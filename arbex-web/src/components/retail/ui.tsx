// Small shared pieces for the retail screens: icons, chips, glossary terms, formatting.
import type { ReactNode } from 'react';
import type { NewsLevel } from '@/lib/retail/api';

const ICONS: Record<string, ReactNode> = {
  home: <path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" />,
  opportunities: <><path d="M3 3v18h18" /><circle cx="8" cy="15" r="1.6" /><circle cx="12.5" cy="9" r="1.6" /><circle cx="17" cy="13" r="1.6" /></>,
  news: <><path d="M4 4h12v16H6a2 2 0 0 1-2-2z" /><path d="M16 8h4v10a2 2 0 0 1-2 2h-2" /><path d="M7.5 8h5M7.5 12h5M7.5 16h3" /></>,
  pairs: <path d="M4 8h15l-3.5-3.5M20 16H5l3.5 3.5" />,
  releases: <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 3v4M16 3v4" /></>,
  connect: <><path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1" /><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" /></>,
  status: <path d="M3 12h4l3-8 4 16 3-8h4" />,
  replay: <><circle cx="12" cy="12" r="9" /><path d="m10 8.5 5 3.5-5 3.5z" /></>,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 7.6v.4" /></>,
  bolt: <path d="M13 2 4 14h7l-1 8 9-12h-7z" />,
  link: <path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />,
  search: <><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></>,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></>,
  moon: <path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z" />,
  close: <path d="M6 6l12 12M18 6 6 18" />,
  shield: <><path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z" /><path d="m9 12 2 2 4-4" /></>,
};

export function Icon({ name, size = 20 }: { name: keyof typeof ICONS | string; size?: number }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      {ICONS[name]}
    </svg>
  );
}

export type Tone = 'calm' | 'busy' | 'vbusy' | 'release' | 'up' | 'down' | 'accent' | '';
export function Chip({ tone = '', children, plain }: { tone?: Tone; children: ReactNode; plain?: boolean }) {
  return <span className={`chip ${tone}${plain ? ' plain' : ''}`}>{children}</span>;
}

export const GLOSS = {
  pip: 'The smallest usual price step. For EUR/USD that is 0.0001; for USD/JPY it is 0.01.',
  bps: 'Basis point: one hundredth of one percent (0.01%). 10 bps on EUR/USD is about 11 pips.',
  gap: 'How far one venue’s sell price is above another’s buy price, beyond the usual offset between those two venues. Gaps usually last a second or two.',
  release: 'A scheduled economic number, like inflation or jobs. Prices react within about a minute.',
  confidence: 'How much Arbex trusts a price gap to still be there when you act. It goes down when news is busy or a quote is old.',
  surprise: 'How far the released number was from what forecasters expected, measured in typical misses (σ).',
  normal: 'How big a move the news usually points to for this pair, based on the last 7 days of headlines about it.',
};
export function Term({ word, def }: { word: string; def: string }) {
  return <span className="term" data-def={def}>{word}</span>;
}

/** Which of several releases at the same minute names the line: high impact first, then the headline
 *  number (a US jobs report is payrolls, hourly earnings and the unemployment rate together). */
export const releaseRank = (r: { impact?: string | null; event: string }) =>
  ((r.impact || '').toLowerCase().startsWith('high') ? 0 : 2) + (/non-farm|payroll|cpi|gdp|rate decision|interest rate/i.test(r.event) ? 0 : 1);

/** The next release after `now`: releases at the same minute are one moment, named by releaseRank;
 *  `others` is how many more come out with it. */
export function nextRelease<T extends { utc: string; impact?: string | null; event: string }>(rels: T[], now: number): { r: T; others: number } | null {
  const future = rels.filter((r) => Date.parse(r.utc) > now);
  if (!future.length) return null;
  const t = Math.min(...future.map((r) => Date.parse(r.utc)));
  const same = future.filter((r) => Date.parse(r.utc) === t).sort((a, b) => releaseRank(a) - releaseRank(b));
  return { r: same[0], others: same.length - 1 };
}
export const releaseName = (n: { r: { currency: string; event: string }; others: number }) =>
  `${n.r.currency} ${n.r.event}${n.others ? ` and ${n.others} more` : ''}`;

/** A release figure written like the calendar writes it ("92K", "0.3%"): `like` is the calendar's
 *  forecast string; without one, the size of the number decides (payrolls arrive as -6000). */
export function fmtFigure(v: unknown, like?: string | null): string {
  if (v == null || v === '') return '—';
  const n = typeof v === 'number' ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  const unit = (like || '').trim().slice(-1).toUpperCase(), a = Math.abs(n);
  const s = (x: number, d: number) => `${+x.toFixed(d)}`.replace(/^-/, '−');
  if (unit === 'K' || (!like && a >= 1e3 && a < 1e6)) return `${s(n / 1e3, 1)}K`;
  if (unit === 'M' || (!like && a >= 1e6 && a < 1e9)) return `${s(n / 1e6, 2)}M`;
  if (unit === 'B' || (!like && a >= 1e9)) return `${s(n / 1e9, 2)}B`;
  if (unit === '%') return `${s(n, 2)}%`;
  return s(n, 2);
}

type PairNews = { ratio?: number | null; recent_items?: number | null; release_window?: unknown } | null | undefined;
/** No relevant headline in the last hour: the ratio then reads 0.0, which means "no news to go on",
 *  not "calm" (on 4 Dec it read "Calm 0.0x" for the two minutes right after the US jobs report). */
export const noFreshNews = (n: PairNews) => !!n && n.recent_items === 0 && n.ratio != null;
/** The after-release caution window (a big release came out up to 10 minutes ago), or null. */
export const releaseJustOut = (n: PairNews) => {
  const w = n?.release_window as { phase?: string; minutes?: number; currency?: string } | null | undefined;
  return w && w.phase === 'post_release' ? w : null;
};

export const levelTone = (l: NewsLevel | undefined): Tone =>
  l === 'very_busy' ? 'vbusy' : l === 'busy' ? 'busy' : l === 'release' ? 'release' : l === 'calm' ? 'calm' : '';
export const levelName = (l: NewsLevel | undefined) =>
  ({ very_busy: 'Very busy', busy: 'Busy', calm: 'Calm', release: 'Release', unknown: 'Learning', not_fx: 'Not about FX' } as Record<string, string>)[l || 'unknown'];
export const levelRank = (l: NewsLevel | undefined) => (l === 'very_busy' ? 3 : l === 'busy' ? 2 : l === 'calm' ? 1 : 0);

export const CCY_NAME: Record<string, string> = { EUR: 'euro', USD: 'dollar', GBP: 'pound', JPY: 'yen', CHF: 'franc', INR: 'rupee' };

export function fmtPrice(v: number | null | undefined, pair: string) {
  if (v == null || !Number.isFinite(v)) return '—';
  return v.toFixed(pair.includes('JPY') ? 3 : 5);
}
export const pct = (v: number | null | undefined, d = 0) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`);
export const hhmm = (ms: number | null | undefined, sec = false) => {
  if (!ms) return '—';
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}${sec ? ':' + p(d.getSeconds()) : ''}`;
};
export function ago(ms: number | null | undefined, now: number) {
  if (!ms) return '—';
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min ago`;
}
export const minutesText = (m: number) => (m < 1 ? 'under a minute' : m < 60 ? `${Math.round(m)} min` : `${Math.floor(m / 60)} h ${Math.round(m % 60)} min`);

/** Spot FX trades round the clock on weekdays: from Sunday 22:00 UTC to Friday 22:00 UTC. */
export function fxClosed(now: number): { closed: boolean; reopensMs: number | null } {
  if (!now) return { closed: false, reopensMs: null };
  const d = new Date(now), day = d.getUTCDay(), h = d.getUTCHours();
  const closed = day === 6 || (day === 5 && h >= 22) || (day === 0 && h < 22);
  if (!closed) return { closed, reopensMs: null };
  return { closed, reopensMs: Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() + ((7 - day) % 7), 22) };
}
export const whenText = (ms: number) => new Date(ms).toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' });

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}
