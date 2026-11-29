// Measured price reaction after a headline or release, from the one-minute bars Arbex records
// (/ui/bars: [minute start, open, high, low, close, ticks], one venue). A fact about what the price did,
// never a prediction. "Normal" is the median absolute move over the same number of minutes across all
// the bars loaded for that pair, so a reaction can be read as "N times a normal move".

export type Bar = [number, number, number, number, number, number];
export const HORIZONS = [1, 5, 15, 30] as const;
const MIN = 60_000;

export interface ReactionRow {
  minutes: number;
  moveBps: number | null;      // signed: close at the end of the window vs close just before the anchor
  normalBps: number | null;    // median |move| over the same span, all loaded bars
  ratio: number | null;        // |move| / normal
  pending: boolean;            // the window has not finished yet
}

function closes(bars: Bar[]): Map<number, number> {
  const m = new Map<number, number>();
  for (const b of bars) m.set(b[0], b[4]);
  return m;
}

/** Median absolute move (bps) over `minutes` between minute closes, across all loaded bars. */
export function normalMove(bars: Bar[], minutes: number): number | null {
  const c = closes(bars);
  const moves: number[] = [];
  for (const [t, v] of c) {
    const w = c.get(t + minutes * MIN);
    if (w != null && v) moves.push(Math.abs((w - v) / v) * 1e4);
  }
  if (moves.length < 10) return null;
  moves.sort((a, b) => a - b);
  return moves[Math.floor(moves.length / 2)];
}

/**
 * Move from just before `anchorMs` (close of the previous minute) to the end of each window
 * (close of the window's last minute). Null where Arbex has no prices for that time.
 */
export function reaction(bars: Bar[], anchorMs: number, now: number): ReactionRow[] {
  const c = closes(bars);
  const a = Math.floor(anchorMs / MIN) * MIN;
  const before = c.get(a - MIN) ?? bars.find((b) => b[0] === a)?.[1] ?? null;
  return HORIZONS.map((h) => {
    const endMinute = a + (h - 1) * MIN;
    const pending = endMinute + MIN > now;
    const after = c.get(endMinute) ?? null;
    const move = before != null && after != null && !pending ? (after - before) / before * 1e4 : null;
    const normal = normalMove(bars, h);
    return { minutes: h, moveBps: move, normalBps: normal, ratio: move != null && normal ? Math.abs(move) / normal : null, pending };
  });
}

/** The pair Arbex charts for a currency's release (USD releases on EUR/USD). */
export const pairForCurrency = (ccy: string): string | null =>
  ({ USD: 'EUR/USD', EUR: 'EUR/USD', GBP: 'GBP/USD', JPY: 'USD/JPY', CHF: 'USD/CHF' } as Record<string, string>)[ccy] || null;
