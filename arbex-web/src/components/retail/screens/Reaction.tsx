'use client';

// "What the price actually did": measured moves after a headline or release (lib/retail/reaction.ts).
import { useMemo } from 'react';
import { useRetail } from '@/lib/retail/store';
import { symOf } from '@/lib/retail/api';
import { reaction, type Bar, type ReactionRow } from '@/lib/retail/reaction';
import { useNow } from './Market';

export const bpsText = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(1)} bps`;

export function useReaction(pair: string | undefined, anchorMs: number | null | undefined): ReactionRow[] | null {
  const bars = useRetail((s) => (pair ? s.bars[symOf(pair)] : undefined));
  const now = useNow(15_000);
  return useMemo(() => (pair && anchorMs && now && bars?.bars?.length ? reaction(bars.bars as Bar[], anchorMs, now) : null), [pair, anchorMs, now, bars]);
}

export function ReactionTable({ pair, anchorMs, what }: { pair: string; anchorMs: number; what: string }) {
  const rows = useReaction(pair, anchorMs);
  if (!rows || rows.every((r) => r.moveBps == null && !r.pending)) {
    return <p className="small muted" style={{ margin: 0 }}>Arbex has no recorded {pair} prices around this time (it keeps one day of one-minute prices from when it started).</p>;
  }
  return (
    <table style={{ fontSize: 13 }}><thead><tr><th>{`After ${what}`}</th><th style={{ textAlign: 'right' }}>{pair} moved</th><th style={{ textAlign: 'right' }}>Normal</th><th style={{ textAlign: 'right' }}>vs normal</th></tr></thead><tbody>
      {rows.map((r) => (
        <tr key={r.minutes}><td>{r.minutes} min</td>
          <td className="num" style={{ textAlign: 'right', fontWeight: 600 }}>{r.pending ? 'still running' : r.moveBps != null ? bpsText(r.moveBps) : '—'}</td>
          <td className="num muted" style={{ textAlign: 'right' }}>{r.normalBps != null ? `${r.normalBps.toFixed(1)} bps` : '—'}</td>
          <td className="num" style={{ textAlign: 'right', color: r.ratio != null && r.ratio >= 2 ? 'var(--vbusy)' : r.ratio != null && r.ratio >= 1.3 ? 'var(--busy)' : 'var(--text-2)' }}>{r.ratio != null ? `${r.ratio.toFixed(1)}×` : '—'}</td></tr>
      ))}
    </tbody></table>
  );
}
