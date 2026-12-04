// Plain-SVG charts for the retail screens (no chart library: nothing extra to download, instant paint).
// All colours are CSS variables, so light and dark themes switch without re-rendering.
import { memo, useState, type PointerEvent, type ReactNode } from 'react';
import type { OppRow, Hourly } from '@/lib/retail/api';
import type { Quote } from '@/lib/retail/store';
import { hhmm } from './ui';

const svgProps = (w: number, h: number) => ({ viewBox: `0 0 ${w} ${h}`, width: '100%', style: { display: 'block', overflow: 'visible' as const }, role: 'img' });
const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v));
const toneVar = (t: string) => `var(--${t})`;

// ------------------------------------------------------------------------------------------------
// Crosshair: plus cursor, snaps to the nearest data point, shows its time and values. Works on touch
// (a tap moves it). Charts pass their own pixel positions; the hook only tracks the pointer.

/** Pointer x in the chart's viewBox units, or null when the pointer is outside. */
export function useHoverX(viewW: number) {
  const [hx, setHx] = useState<number | null>(null);
  const move = (e: PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    if (r.width > 0) setHx(((e.clientX - r.left) / r.width) * viewW);
  };
  return [hx, { onPointerMove: move, onPointerDown: move, onPointerLeave: () => setHx(null), style: { cursor: 'crosshair', touchAction: 'pan-y' as const } }] as const;
}

/** Splits a time-ordered series wherever two neighbours are more than `gapMs` apart, so a line is never
 *  drawn straight across a stretch with no prices (Arbex not running, a feed down). */
export function runs<T>(items: T[], timeOf: (item: T) => number, gapMs: number): T[][] {
  const out: T[][] = [];
  for (const it of items) {
    const cur = out[out.length - 1];
    if (cur && timeOf(it) - timeOf(cur[cur.length - 1]) <= gapMs) cur.push(it); else out.push([it]);
  }
  return out;
}
/** In one-minute bars, a hole longer than this breaks the line. */
export const PRICE_GAP_MS = 5 * 60_000;

/** Index of the value in a sorted array closest to x. */
export function nearestIndex(xs: number[], x: number): number {
  let lo = 0, hi = xs.length - 1;
  if (hi < 0) return -1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (xs[mid] < x) lo = mid; else hi = mid; }
  return Math.abs(xs[lo] - x) <= Math.abs(xs[hi] - x) ? lo : hi;
}

/** Round axis ticks covering [lo, hi]. */
export function niceTicks(lo: number, hi: number, n = 5): number[] {
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return [];
  if (hi === lo) { hi = lo + 1; }
  const raw = (hi - lo) / Math.max(1, n - 1), mag = 10 ** Math.floor(Math.log10(raw)), f = raw / mag;
  const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * mag;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}

export function timeTicks(s0: number, s1: number): number[] {
  const span = s1 - s0;
  const step = span > 8 * 3_600_000 ? 7_200_000 : span > 4 * 3_600_000 ? 3_600_000 : span > 3_600_000 ? 1_800_000 : span > 1_200_000 ? 600_000 : span > 300_000 ? 120_000 : 30_000;
  const out: number[] = [];
  for (let t = Math.ceil(s0 / step) * step; t <= s1; t += step) out.push(t);
  return out;
}

/** The read-out box: a vertical and horizontal line through the point and a label beside it. */
export function CrossReadout({ x, y, top, bot, left, right, lines, W }: {
  x: number; y: number | null; top: number; bot: number; left: number; right: number; lines: [string, string, string?][]; W: number;
}) {
  const boxW = Math.max(120, ...lines.map(([k, v]) => (k.length + v.length) * 6.6 + 24)), boxH = 10 + lines.length * 17;
  const bx = x + 12 + boxW > W ? x - 12 - boxW : x + 12, by = clamp((y ?? top) - boxH / 2, top, bot - boxH);
  return (
    <g pointerEvents="none">
      <line x1={x} x2={x} y1={top} y2={bot} stroke="var(--text-2)" strokeWidth={1} strokeDasharray="3 3" />
      {y != null && <line x1={left} x2={right} y1={y} y2={y} stroke="var(--text-2)" strokeWidth={1} strokeDasharray="3 3" />}
      {y != null && <circle cx={x} cy={y} r={4} fill="var(--bg-surface)" stroke="var(--text)" strokeWidth={2} />}
      <rect x={bx} y={by} width={boxW} height={boxH} rx={6} fill="var(--bg-surface)" stroke="var(--border)" />
      {lines.map(([k, v, tone], i) => (
        <text key={i} x={bx + 10} y={by + 17 + i * 17} fontSize={11.5} fontFamily="Inter" fill="var(--text-2)">
          {k}{k ? ' ' : ''}<tspan fontWeight={700} fill={tone ? toneVar(tone) : 'var(--text)'}>{v}</tspan></text>
      ))}
    </g>
  );
}

const money = (v: number) => `${v < 0 ? '−' : ''}$${Math.abs(v) >= 10_000 ? `${(Math.abs(v) / 1000).toFixed(1)}k` : Math.abs(v).toFixed(0)}`;

/** Cumulative hypothetical P&L over the day: gross, costs and net, with a crosshair read-out. */
export const CumulativePnl = memo(function CumulativePnl({ series, startMs, endMs }: {
  series: { t: number; gross: number; costs: number; net: number }[]; startMs: number; endMs: number;
}) {
  const W = 1060, H = 280, top = 14, bot = 246, L = 64, R = W - 8;
  const [hx, hover] = useHoverX(W);
  if (series.length < 2) return <div className="spark-empty" style={{ height: H }}>Not enough gaps yet today to draw the running total.</div>;
  const s0 = Math.min(startMs, series[0].t), s1 = Math.max(endMs, series[series.length - 1].t), span = Math.max(60_000, s1 - s0);
  const vals = series.flatMap((p) => [p.gross, -p.costs, p.net]);
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), pad = (hi - lo || 1) * 0.06;
  const yTicks = niceTicks(lo - pad, hi + pad, 6), y0 = Math.min(...yTicks, lo - pad), y1 = Math.max(...yTicks, hi + pad);
  const xT = (t: number) => L + (t - s0) / span * (R - L), yV = (v: number) => bot - (v - y0) / (y1 - y0) * (bot - top);
  const step = Math.max(1, Math.floor(series.length / 1200));       // draw at most ~1,200 points per line
  const drawn = series.filter((_, i) => i % step === 0 || i === series.length - 1);
  const line = (f: (p: typeof series[number]) => number) => drawn.map((p) => `${xT(p.t).toFixed(1)},${yV(f(p)).toFixed(1)}`).join(' ');
  const xs = series.map((p) => xT(p.t));
  const i = hx != null && hx >= L && hx <= R ? nearestIndex(xs, hx) : -1;
  const pt = i >= 0 ? series[i] : null;
  return (
    <svg {...svgProps(W, H)} {...hover}>
      {yTicks.map((v) => <g key={v}><line x1={L} x2={R} y1={yV(v)} y2={yV(v)} stroke={v === 0 ? 'var(--text-3)' : 'var(--grid)'} strokeWidth={v === 0 ? 1.4 : 1} />
        <text x={L - 8} y={yV(v) + 4} fontSize={11} fill="var(--text-3)" textAnchor="end">{money(v)}</text></g>)}
      {timeTicks(s0, s1).map((t) => <text key={t} x={xT(t)} y={bot + 18} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(t)}</text>)}
      <polyline points={line((p) => p.gross)} fill="none" stroke="var(--up)" strokeWidth={2.2} strokeLinejoin="round" />
      <polyline points={line((p) => -p.costs)} fill="none" stroke="var(--down)" strokeWidth={2} strokeDasharray="6 4" strokeLinejoin="round" />
      <polyline points={line((p) => p.net)} fill="none" stroke="var(--accent)" strokeWidth={2.8} strokeLinejoin="round" />
      <text transform={`translate(12 ${(top + bot) / 2}) rotate(-90)`} fontSize={11} fill="var(--text-3)" textAnchor="middle" fontFamily="Inter">Hypothetical USD, running total</text>
      {pt && <CrossReadout x={xs[i]} y={yV(pt.net)} top={top} bot={bot} left={L} right={R} W={W} lines={[
        ['', `${hhmm(pt.t, true)} · after ${i + 1} trade${i ? 's' : ''}`],
        ['Value', money(pt.gross), 'up'], ['Fees', money(-pt.costs), 'down'], ['Net', money(pt.net), pt.net >= 0 ? 'up' : 'down']]} />}
      <rect x={L} y={top} width={R - L} height={bot - top} fill="transparent" />
    </svg>
  );
});

export const Sparkline = memo(function Sparkline({ values, w = 264, h = 56 }: { values: number[]; w?: number; h?: number }) {
  if (values.length < 2) return <div className="spark-empty" style={{ height: h }}>Collecting prices…</div>;
  const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1) * w).toFixed(1)},${(h - 5 - (v - lo) / span * (h - 10)).toFixed(1)}`).join(' ');
  return <svg {...svgProps(w, h)}><polyline points={pts} fill="none" stroke="var(--accent)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" /></svg>;
});

/** Headlines per 5 minutes (bars) against the size of the price move in each 5 minutes (line). */
export const NewsVsMovement = memo(function NewsVsMovement({ counts, moves, endMs, annotations = [] }: {
  counts: number[]; moves: (number | null)[]; endMs: number; annotations?: { atMs: number; label: string; tone: string }[];
}) {
  const W = 700, H = 230, top = 40, n = counts.length, step = W / n, bw = Math.max(6, step * 0.62);
  const maxC = Math.max(4, ...counts) * 1.15, mv = moves.filter((m): m is number => m != null), maxM = Math.max(2, ...mv) * 1.15;
  const yC = (c: number) => H - 10 - (H - 10 - top) * c / maxC, yM = (m: number) => H - 10 - (H - 10 - top) * m / maxM;
  const startMs = endMs - n * 300_000;
  const xAt = (ms: number) => (ms - startMs) / (n * 300_000) * W;
  const avg = counts.reduce((a, b) => a + b, 0) / Math.max(1, counts.length);
  // one line per run of 5-minute slices that have a move: a slice with no prices breaks the line
  const lineRuns = runs(moves.map((m, i) => [i, m] as const).filter((p): p is readonly [number, number] => p[1] != null), (p) => p[0], 1)
    .map((seg) => seg.map(([i, m]) => `${i * step + step / 2},${yM(m)}`).join(' '));
  return (
    <div style={{ position: 'relative' }}>
      <svg {...svgProps(W, H + 20)}>
        {[0, 1, 2, 3, 4].map((g) => { const y = top + (H - 10 - top) * g / 4; return <line key={g} x1={0} x2={W} y1={y} y2={y} stroke="var(--grid)" />; })}
        {counts.map((c, i) => {
          const tone = c >= avg * 2.2 && c >= 3 ? 'vbusy' : c >= avg * 1.4 && c >= 2 ? 'busy' : 'calm';
          return <rect key={i} x={i * step + (step - bw) / 2} y={yC(c)} width={bw} height={H - 10 - yC(c)} rx={3} fill={toneVar(tone)} fillOpacity={tone === 'calm' ? 0.45 : 0.82}><title>{`${hhmm(startMs + i * 300_000)} · ${c} headlines`}</title></rect>;
        })}
        {annotations.map((a, i) => { const x = xAt(a.atMs); return x >= 0 && x <= W ? <line key={i} x1={x} x2={x} y1={top - 8} y2={H - 10} stroke={toneVar(a.tone)} strokeWidth={2} strokeDasharray="5 4" /> : null; })}
        {lineRuns.map((pts, k) => <polyline key={`m${k}`} points={pts} fill="none" stroke="var(--accent)" strokeWidth={2.5} strokeLinejoin="round" />)}
        {moves.map((m, i) => m == null ? null : <circle key={i} cx={i * step + step / 2} cy={yM(m)} r={3.2} fill="var(--accent)"><title>{`Price moved ${m.toFixed(1)} bps`}</title></circle>)}
        {counts.map((_, i) => (i % 6 === 0 ? <text key={i} x={i * step + step / 2} y={H + 14} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(startMs + i * 300_000)}</text> : null))}
      </svg>
      {annotations.map((a, i) => { const x = xAt(a.atMs); return x >= 0 && x <= W ? (
        <div key={i} className={`chip ${a.tone} plain annot`} style={{ position: 'absolute', left: `${clamp(x / W * 100 - 30, 0, 62)}%`, top: '1%', borderRadius: 8, padding: '5px 9px' }}><b>{a.label}</b></div>
      ) : null; })}
    </div>
  );
});

/** Every opportunity in the window: x = time, y = gap, size = confidence, orange = trusted less. */
export const OppTimeline = memo(function OppTimeline({ rows, startMs, endMs, selectedId, releases, onSelect }: {
  rows: OppRow[]; startMs: number; endMs: number; selectedId: string | null;
  releases: { atMs: number; label: string }[]; onSelect: (id: string) => void;
}) {
  const W = 1060, H = 300, top = 26, bot = 270, L = 44;   // room above the plot for the "gaps above" note
  // the scale fits the usual gaps: a release's few 20-pip gaps used to flatten every 0.2-pip gap onto the
  // floor. Gaps above the cap are drawn on the top edge and counted in a note.
  const gs = rows.map((r) => r.gap_pips).sort((a, b) => a - b);
  const largest = gs.length ? gs[gs.length - 1] : 1;
  const cap = Math.max(1, (gs.length ? gs[Math.min(gs.length - 1, Math.floor(gs.length * 0.98))] : 1) * 1.4);
  const maxG = largest <= cap * 1.15 ? Math.max(1, largest) * 1.1 : cap;
  const above = rows.filter((r) => r.gap_pips > maxG);
  // hundreds of dots merged into one band: smaller and lighter when there are many
  const dotK = rows.length > 1200 ? 0.5 : rows.length > 500 ? 0.65 : rows.length > 200 ? 0.8 : 1;
  const dotR = (r: OppRow) => (2.2 + clamp(r.confidence, 0, 1) * 5) * dotK;
  const span = Math.max(60_000, endMs - startMs);
  const xT = (ms: number) => L + (ms - startMs) / span * (W - L - 6), yG = (g: number) => bot - (bot - top) * g / maxG;
  // busy-news periods: 5-minute buckets where the risk channel saw 1.5x normal or more
  const bucket = 300_000, busy = new Map<number, number>();
  for (const r of rows) if ((r.risk_ratio ?? 0) >= 1.5) { const b = Math.floor(r.ts_ms / bucket) * bucket; busy.set(b, Math.max(busy.get(b) || 0, r.risk_ratio!)); }
  const ticks: number[] = [];
  const stepT = span > 4 * 3_600_000 ? 3_600_000 : span > 3_600_000 ? 1_800_000 : span > 1_200_000 ? 600_000 : 120_000;
  for (let t = Math.ceil(startMs / stepT) * stepT; t <= endMs; t += stepT) ticks.push(t);
  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * maxG);
  const pen = (r: OppRow) => r.risk_penalty > 0 || (!r.applied && r.shadow_penalty > 0);
  return (
    <svg {...svgProps(W, H)} onClick={(e) => { const id = (e.target as SVGElement).getAttribute?.('data-id'); if (id) onSelect(id); }}>
      {[...busy.keys()].map((b) => <rect key={b} x={xT(b)} y={top} width={Math.max(2, xT(b + bucket) - xT(b))} height={bot - top} fill="var(--busy-soft)" opacity={0.55} />)}
      {yTicks.map((g, i) => <g key={i}><line x1={L} x2={W} y1={yG(g)} y2={yG(g)} stroke="var(--grid)" /><text x={L - 8} y={yG(g) + 4} fontSize={11} fill="var(--text-3)" textAnchor="end">{g.toFixed(g < 2 ? 1 : 0)}</text></g>)}
      {releases.filter((r) => r.atMs >= startMs && r.atMs <= endMs).map((r, i) => (
        <g key={i}><line x1={xT(r.atMs)} x2={xT(r.atMs)} y1={top} y2={bot} stroke="var(--release)" strokeWidth={2} strokeDasharray="5 4" />
          <text x={xT(r.atMs) + 6} y={top + 24} fontSize={11} fontFamily="Inter" fontWeight={600} fill="var(--release)">{r.label}</text></g>
      ))}
      {rows.map((r) => {
        const lag = r.lag;               // looks like one venue lagging the other: drawn hollow (not counted in the money)
        const tip = `${hhmm(r.ts_ms, true)} · ${r.pair} · gap ${r.gap_pips.toFixed(1)} pips · confidence ${Math.round(r.confidence * 100)}%${pen(r) ? ' · trusted less: news busy or a release close' : ''}${lag ? ` · likely a lagging venue: ${lag}` : ''}`;
        const fill = pen(r) ? 'var(--busy)' : 'var(--accent)';
        if (r.gap_pips > maxG) {          // above the scale: a marker on the top edge
          const x = xT(r.ts_ms);
          return <path key={r.id} data-id={r.id} d={`M${x - 5},${top + 9} L${x + 5},${top + 9} L${x},${top} Z`} fill={lag ? 'var(--bg-surface)' : fill} stroke={fill} strokeWidth={lag ? 1.5 : 0} style={{ cursor: 'pointer' }}><title>{tip}</title></path>;
        }
        return lag
          ? <circle key={r.id} data-id={r.id} cx={xT(r.ts_ms)} cy={yG(r.gap_pips)} r={dotR(r)} fill="transparent" stroke={fill} strokeWidth={2} style={{ cursor: 'pointer' }}><title>{tip}</title></circle>
          : <circle key={r.id} data-id={r.id} cx={xT(r.ts_ms)} cy={yG(r.gap_pips)} r={dotR(r)} fill={fill} fillOpacity={dotK < 1 ? 0.6 : 0.72} style={{ cursor: 'pointer' }}><title>{tip}</title></circle>;
      })}
      {rows.filter((r) => r.id === selectedId).map((r) => <circle key="sel" cx={xT(r.ts_ms)} cy={r.gap_pips > maxG ? top + 5 : yG(r.gap_pips)} r={dotR(r) + 4} fill="none" stroke="var(--text)" strokeWidth={2} pointerEvents="none" />)}
      {above.length > 0 && <text x={W - 6} y={12} fontSize={11} fontFamily="Inter" fill="var(--text-2)" textAnchor="end">{`▲ ${above.length} gap${above.length === 1 ? '' : 's'} above ${maxG.toFixed(1)} pips (largest ${largest.toFixed(1)})`}</text>}
      {ticks.map((t, i) => <text key={i} x={xT(t)} y={bot + 18} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(t)}</text>)}
      <text transform={`translate(10 ${(top + bot) / 2}) rotate(-90)`} fontSize={11} fill="var(--text-3)" textAnchor="middle" fontFamily="Inter">Gap (pips)</text>
    </svg>
  );
});

/** Sell venue's bid against buy venue's ask; shaded where the first is above the second (a gap). */
export const VenueGap = memo(function VenueGap({ sell, buy, sellName, buyName, sellVenue = 'kraken', buyVenue = 'truefx', centerMs, spanMs = 20_000, pair, usualPips = 0 }: {
  sell: Quote[]; buy: Quote[]; sellName: string; buyName: string; sellVenue?: string; buyVenue?: string; centerMs: number; spanMs?: number; pair: string;
  /** the venues' usual offset at the time (sell bid minus buy ask, in pips): only the part above it is a gap */
  usualPips?: number;
}) {
  const colourOf = (v: string) => `var(--${v === 'kraken' ? 'kraken' : 'truefx'})`;   // by venue, never by role
  const VW = 600, VH = 200, L = 62, s0 = centerMs - spanMs / 2, s1 = centerMs + spanMs / 2;
  const [hx, hover] = useHoverX(VW);
  // the points inside the window plus the price in force at its start (a venue can be slow to update)
  const inForce = (qs: Quote[]) => { const before = qs.filter((q) => q[0] < s0); const inside = qs.filter((q) => q[0] >= s0 && q[0] <= s1);
    return before.length ? [before[before.length - 1], ...inside] : inside; };
  const S = inForce(sell), B = inForce(buy);
  if (!S.length || !B.length || S.length + B.length < 3) return <div className="spark-empty" style={{ height: VH }}>Not enough prices from both venues around this moment.</div>;
  const pipSz = pair.includes('JPY') ? 0.01 : 0.0001, usual = usualPips * pipSz;
  const vals = [...S.map((q) => q[1]), ...B.map((q) => q[2]), ...B.map((q) => q[2] + usual)];
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = (hi - lo || 1e-5) * 0.25;
  const x = (t: number) => L + clamp((t - s0) / (s1 - s0), 0, 1) * (VW - L), y = (v: number) => VH - 10 - (v - lo + pad) / (hi - lo + 2 * pad) * (VH - 20);
  const stepPath = (pts: [number, number][]) => pts.map(([t, v], i) => (i === 0 ? `M${x(t).toFixed(1)},${y(v).toFixed(1)}` : `H${x(t).toFixed(1)}V${y(v).toFixed(1)}`)).join('') + `H${VW}`;
  // crossed intervals: walk both step series together
  const events = [...S.map((q) => q[0]), ...B.map((q) => q[0])].sort((a, b) => a - b);
  const at = (arr: Quote[], t: number, idx: 1 | 2) => { let v: number | null = null; for (const q of arr) { if (q[0] <= t) v = q[idx]; else break; } return v; };
  const crossed: [number, number][] = [];
  let start: number | null = null;
  for (const t of events) {
    // a gap only while the sell price is above the buy price PLUS the usual offset between the venues
    const bid = at(S, t, 1), ask = at(B, t, 2), c = bid != null && ask != null && bid > ask + usual + 1e-12;
    if (c && start == null) start = t;
    if (!c && start != null) { crossed.push([start, t]); start = null; }
  }
  if (start != null) crossed.push([start, s1]);
  const pip = pair.includes('JPY') ? 0.01 : 0.0001, dp = pair.includes('JPY') ? 3 : 5;
  const ticks = niceTicks(lo - pad, hi + pad, 5).filter((v) => v >= lo - pad && v <= hi + pad);
  const ht = hx != null && hx >= L ? s0 + (hx - L) / (VW - L) * (s1 - s0) : null;
  const hb = ht != null ? at(S, ht, 1) : null, ha = ht != null ? at(B, ht, 2) : null;
  return (
    <svg {...svgProps(VW, VH + 22)} {...hover}>
      {crossed.map(([a, b], i) => <rect key={i} x={x(a)} y={10} width={Math.max(3, x(b) - x(a))} height={VH - 20} fill="var(--accent-soft)" />)}
      {ticks.map((v) => <g key={v}><line x1={L} x2={VW} y1={y(v)} y2={y(v)} stroke="var(--grid)" /><text x={L - 6} y={y(v) + 4} fontSize={10.5} fill="var(--text-3)" textAnchor="end">{v.toFixed(dp)}</text></g>)}
      <path d={stepPath(B.map((q) => [q[0], q[2]]))} stroke={colourOf(buyVenue)} strokeWidth={2.5} fill="none" />
      <path d={stepPath(S.map((q) => [q[0], q[1]]))} stroke={colourOf(sellVenue)} strokeWidth={2.5} fill="none" />
      {usual > 0 && <path d={stepPath(B.map((q) => [q[0], q[2] + usual]))} stroke={colourOf(buyVenue)} strokeWidth={1.6} strokeDasharray="6 4" fill="none" />}
      <line x1={x(centerMs)} x2={x(centerMs)} y1={6} y2={VH - 6} stroke="var(--text-3)" strokeDasharray="3 4" />
      {[s0, centerMs, s1].map((t, i) => <text key={i} x={x(t)} y={VH + 16} fontSize={11} fill="var(--text-3)" textAnchor={i === 0 ? 'start' : i === 2 ? 'end' : 'middle'}>{hhmm(t, true)}</text>)}
      <text x={L + 6} y={22} fontSize={11} fontFamily="Inter" fill="var(--text-2)">{`${sellName} sell price vs ${buyName} buy price${usual > 0 ? ` + usual ${usualPips.toFixed(1)} pips` : ''} · ${crossed.length ? `above it ${crossed.length}×` : 'never above it in this window'}`}</text>
      {ht != null && hb != null && ha != null && <CrossReadout x={x(ht)} y={null} top={10} bot={VH - 10} left={L} right={VW} W={VW} lines={[
        ['', hhmm(ht, true)], [`${sellName} sell`, hb.toFixed(dp)], [`${buyName} buy`, ha.toFixed(dp)],
        ['Difference', `${hb - ha >= 0 ? '+' : '−'}${(Math.abs(hb - ha) / pip).toFixed(1)} pips`],
        ['Above usual', `${hb - ha - usual >= 0 ? '+' : '−'}${(Math.abs(hb - ha - usual) / pip).toFixed(2)} pips`, hb - ha - usual > 0 ? 'up' : undefined]]} />}
    </svg>
  );
});

export const HourlyBars = memo(function HourlyBars({ hourly }: { hourly: Hourly[] }) {
  if (!hourly.length) return <div className="spark-empty" style={{ height: 170 }}>No opportunities yet today.</div>;
  const PW = 640, PH = 170, n = Math.max(hourly.length, 6), w = PW / n, max = Math.max(...hourly.map((h) => h.count)) * 1.15;
  return (
    <svg {...svgProps(PW, PH + 22)}>
      {hourly.map((h, i) => {
        const share = h.count ? h.penalised / h.count : 0, tone = share > 0.5 ? 'vbusy' : share > 0.2 ? 'busy' : 'calm';
        const bh = (PH - 20) * h.count / max, x = i * w + w * 0.18, bw = w * 0.64;
        return <g key={h.hour}>
          <rect x={x} y={PH - bh} width={bw} height={bh} rx={5} fill={toneVar(tone)} fillOpacity={tone === 'calm' ? 0.5 : 0.82}><title>{`${h.count} gaps, ${h.penalised} trusted less because of news`}</title></rect>
          <text x={x + bw / 2} y={PH - bh - 6} fontSize={11} fill="var(--text-2)" textAnchor="middle">{h.count}</text>
          <text x={x + bw / 2} y={PH + 16} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(Date.parse(h.hour))}</text>
        </g>;
      })}
    </svg>
  );
});

export const PulseBars = memo(function PulseBars({ counts }: { counts: number[] }) {
  const max = Math.max(4, ...counts), avg = counts.reduce((a, b) => a + b, 0) / Math.max(1, counts.length);
  return (
    <svg viewBox="0 0 360 44" width="100%" height={44} preserveAspectRatio="none" style={{ display: 'block' }}>
      {counts.map((v, i) => { const h = Math.max(1, 44 * v / max), t = v >= avg * 2.2 && v >= 3 ? 'vbusy' : v >= avg * 1.4 && v >= 2 ? 'busy' : 'calm'; return <rect key={i} x={i * 15} y={44 - h} width={11} height={h} rx={2} fill={toneVar(t)} fillOpacity={t === 'calm' ? 0.5 : 0.82} />; })}
    </svg>
  );
});

/** Mid price from one-minute bars around a moment, with the moment (and an earlier one) marked. */
export const MomentChart = memo(function MomentChart({ bars, markMs, markLabel, firstMs, firstLabel, firstTone = 'busy', w = 432, h = 130, before = 30, after = 30 }: {
  bars: [number, number, number, number, number, number][]; markMs: number; markLabel: string; firstMs?: number | null; firstLabel?: string; firstTone?: string;
  w?: number; h?: number; before?: number; after?: number;
}) {
  const L = 54;
  const [hx, hover] = useHoverX(w);
  const s0 = markMs - before * 60_000, s1 = markMs + after * 60_000;
  const pts = bars.filter((b) => b[0] >= s0 && b[0] <= s1);
  if (pts.length < 3) return <div className="spark-empty" style={{ height: h }}>Arbex has no price history for this time yet; it keeps today’s prices from when it started.</div>;
  const lo = Math.min(...pts.map((b) => b[3])), hi = Math.max(...pts.map((b) => b[2])), span = hi - lo || 1e-6;
  const x = (t: number) => L + (t - s0) / (s1 - s0) * (w - L), y = (v: number) => h - 8 - (v - lo) / span * (h - 22);
  const dp = lo >= 20 ? 3 : 5;
  const ticks = niceTicks(lo, hi, 3).filter((v) => v >= lo && v <= hi);
  const xs = pts.map((b) => x(b[0] + 30_000));
  const i = hx != null && hx >= L ? nearestIndex(xs, hx) : -1;
  const ref = pts.filter((b) => b[0] <= markMs).slice(-1)[0]?.[4] ?? pts[0][4];
  return (
    <svg {...svgProps(w, h + 20)} {...hover}>
      <rect x={firstMs ? x(Math.max(s0, firstMs)) : x(markMs)} y={0} width={firstMs ? Math.max(0, x(markMs) - x(Math.max(s0, firstMs))) : 0} height={h} fill="var(--bg-subtle)" />
      {ticks.map((v) => <g key={v}><line x1={L} x2={w} y1={y(v)} y2={y(v)} stroke="var(--grid)" /><text x={L - 6} y={y(v) + 4} fontSize={10} fill="var(--text-3)" textAnchor="end">{v.toFixed(dp)}</text></g>)}
      {firstMs && firstMs >= s0 && <><line x1={x(firstMs)} x2={x(firstMs)} y1={0} y2={h} stroke={toneVar(firstTone)} strokeWidth={2} strokeDasharray="4 4" />
        <text x={x(firstMs) + 6} y={14} fontSize={11} fontFamily="Inter" fontWeight={600} fill={toneVar(firstTone)}>{firstLabel}</text></>}
      <line x1={x(markMs)} x2={x(markMs)} y1={0} y2={h} stroke="var(--accent)" strokeWidth={2} />
      <text x={x(markMs) > w - 110 ? x(markMs) - 6 : x(markMs) + 6} y={30} textAnchor={x(markMs) > w - 110 ? 'end' : 'start'} fontSize={11} fontFamily="Inter" fontWeight={600} fill="var(--accent)">{markLabel}</text>
      {runs(pts, (b) => b[0], 3 * 60_000).map((seg, k) => <polyline key={`p${k}`} points={seg.map((b) => `${x(b[0] + 30_000).toFixed(1)},${y(b[4]).toFixed(1)}`).join(' ')} fill="none" stroke="var(--text)" strokeWidth={2.2} strokeLinejoin="round" />)}
      <text x={L} y={h + 16} fontSize={11} fill="var(--text-3)">{hhmm(s0)}</text>
      <text x={w} y={h + 16} fontSize={11} fill="var(--text-3)" textAnchor="end">{hhmm(s1)}</text>
      {i >= 0 && <CrossReadout x={xs[i]} y={y(pts[i][4])} top={0} bot={h} left={L} right={w} W={w} lines={[
        ['', hhmm(pts[i][0])], ['Price', pts[i][4].toFixed(dp)],
        [pts[i][0] < markMs ? 'Before' : 'Since', `${(pts[i][4] - ref) / ref * 1e4 >= 0 ? '+' : '−'}${Math.abs((pts[i][4] - ref) / ref * 1e4).toFixed(1)} bps`]]} />}
    </svg>
  );
});

/** Pair price from one-minute bars, headline markers on the line, headline counts underneath. */
export const PairChart = memo(function PairChart({ bars, headlines, releases, byVenue, pair, unusable }: {
  bars: [number, number, number, number, number, number][]; headlines: { atMs: number; tone: string; title: string }[]; releases: { atMs: number; label: string; high?: boolean }[];
  byVenue?: Record<string, [number, number, number, number, number, number][]>; pair?: string;
  /** venues with no usable price (bid and ask hundreds of pips apart): not drawn */
  unusable?: string[];
}) {
  const W = 760, H = 220, VB = 70, L = 62;
  const [hx, hover] = useHoverX(W);
  if (bars.length < 3) return <div className="spark-empty" style={{ height: H + VB }}>Arbex is building today’s price history for this pair (one point per minute from when it started).</div>;
  // every venue's line (the arbitrage gap is the distance between them); the scale covers them all
  const venues = Object.entries(byVenue || {}).filter(([v, b]) => b.length >= 2 && !(unusable || []).includes(v));
  const lines = venues.length ? venues : [['price', bars] as [string, typeof bars]];
  const all = lines.flatMap(([, b]) => b);
  const s0 = Math.min(...lines.map(([, b]) => b[0][0])), s1 = Math.max(...lines.map(([, b]) => b[b.length - 1][0])) + 60_000;
  const lo = Math.min(...all.map((b) => b[3])), hi = Math.max(...all.map((b) => b[2])), span = hi - lo || 1e-6;
  const x = (t: number) => L + (t - s0) / (s1 - s0) * (W - L), y = (v: number) => H - 12 - (v - lo) / span * (H - 30);
  const venueColour = (v: string) => (v === 'kraken' ? 'var(--kraken)' : v === 'truefx' ? 'var(--truefx)' : 'var(--accent)');
  const pipSize = (pair || '').includes('JPY') ? 0.01 : 0.0001;
  // the price in force at t: the last close at or before t, but never one from before a hole in the prices
  const closeOf = (b: typeof bars, t: number) => {
    let c: number | null = null, at = -Infinity;
    for (const r of b) { if (r[0] <= t) { c = r[4]; at = r[0]; } else break; }
    return t - at <= PRICE_GAP_MS ? c : null;
  };
  const closeAt = (t: number) => closeOf(bars, t);
  // stretches where no drawn venue has a price (Arbex not running): shaded and labelled, never bridged
  const minutes = [...new Set(all.map((b) => b[0]))].sort((a, b) => a - b);
  const holes = minutes.slice(1).map((t, k) => [minutes[k] + 60_000, t] as const).filter(([a, b]) => b - a > 2 * PRICE_GAP_MS);
  const nb = 48, bucket = (s1 - s0) / nb, counts = new Array(nb).fill(0), bw = (W - L) / nb;
  for (const hl of headlines) { const i = Math.floor((hl.atMs - s0) / bucket); if (i >= 0 && i < nb) counts[i]++; }
  const maxC = Math.max(3, ...counts), avg = counts.reduce((a, b) => a + b, 0) / nb;
  const dp = lo >= 20 ? 3 : 5;
  const yTicks = niceTicks(lo, hi, 5).filter((v) => v >= lo && v <= hi);
  const xs = bars.map((b) => x(b[0] + 30_000));
  const i = hx != null && hx >= L ? nearestIndex(xs, hx) : -1;
  const hb = i >= 0 ? bars[i] : null;
  const near = hb ? headlines.filter((hl) => hl.atMs >= hb[0] - 60_000 && hl.atMs < hb[0] + 120_000) : [];
  const bucketMin = bucket / 60_000;
  const bucketText = bucketMin < 1.5 ? `${Math.round(bucketMin * 60)} s` : bucketMin < 90 ? `${Math.round(bucketMin)} min` : `${(bucketMin / 60).toFixed(1)} h`;
  // release labels: flipped left near the right edge, and dropped to a second row when two would overlap
  const shown = releases.filter((r) => r.atMs >= s0 && r.atMs <= s1);
  const rowEnd = [-Infinity, -Infinity];
  const labelled = shown.map((r) => {
    const rx = x(r.atMs), wpx = Math.min(220, r.label.length * 6.2), left = rx > W - wpx - 10;
    const a = left ? rx - 6 - wpx : rx + 6, row = a > rowEnd[0] ? 0 : a > rowEnd[1] ? 1 : -1;
    if (row >= 0) rowEnd[row] = a + wpx + 8;
    return { ...r, rx, left, row };
  });
  return (
    <svg {...svgProps(W, H + VB + 34)} {...hover}>
      {counts.map((c, k) => (c >= avg * 2 && c >= 2 ? <rect key={`b${k}`} x={L + k * bw} y={0} width={bw} height={H + VB + 10} fill="var(--busy-soft)" opacity={0.8} /> : null))}
      {yTicks.map((v) => <g key={v}><line x1={L} x2={W} y1={y(v)} y2={y(v)} stroke="var(--grid)" /><text x={L - 6} y={y(v) + 4} fontSize={11} fill="var(--text-3)" textAnchor="end">{v.toFixed(dp)}</text></g>)}
      {labelled.map((r, k) => <g key={`r${k}`} opacity={r.high === false ? 0.55 : 1}><line x1={r.rx} x2={r.rx} y1={0} y2={H + VB + 10} stroke="var(--release)" strokeWidth={r.high === false ? 1.5 : 2} strokeDasharray="5 4"><title>{`${hhmm(r.atMs)} ${r.label}`}</title></line>
        {r.row >= 0 && <text x={r.left ? r.rx - 6 : r.rx + 6} y={14 + r.row * 14} textAnchor={r.left ? 'end' : 'start'} fontSize={11} fontFamily="Inter" fontWeight={600} fill="var(--release)">{r.label}</text>}</g>)}
      {holes.map(([a, b], k) => <g key={`g${k}`}><rect x={x(a)} y={0} width={Math.max(0, x(b) - x(a))} height={H} fill="var(--bg-subtle)" opacity={0.7} />
        {x(b) - x(a) > 96 && <text x={(x(a) + x(b)) / 2} y={H / 2} textAnchor="middle" fontSize={11} fontFamily="Inter" fill="var(--text-3)">No prices recorded</text>}</g>)}
      {lines.flatMap(([v, b]) => runs(b, (r) => r[0], PRICE_GAP_MS).map((seg, k) => <polyline key={`${v}${k}`} points={seg.map((r) => `${x(r[0] + 30_000).toFixed(1)},${y(r[4]).toFixed(1)}`).join(' ')} fill="none" stroke={venueColour(v)} strokeWidth={2.2} strokeLinejoin="round" opacity={lines.length > 1 ? 0.9 : 1} />))}
      {headlines.filter((hl) => hl.atMs >= s0 && hl.atMs <= s1).slice(0, 60).map((hl, k) => { const c = closeAt(hl.atMs); return c == null ? null : <circle key={`h${k}`} cx={x(hl.atMs)} cy={y(c)} r={5.5} fill="var(--bg-surface)" stroke={toneVar(hl.tone)} strokeWidth={2.5}><title>{hl.title}</title></circle>; })}
      {/* headlines per slice: blue = usual, gold = above today's average (2 or more), orange = at least twice it */}
      {counts.map((c, k) => { const hh = VB * c / maxC, t = c >= avg * 2 && c >= 2 ? 'vbusy' : c > avg && c >= 2 ? 'busy' : 'calm'; return <rect key={`v${k}`} x={L + k * bw + 2} y={H + 10 + VB - hh} width={bw - 4} height={hh} rx={2} fill={toneVar(t)} fillOpacity={t === 'calm' ? 0.5 : 0.8}><title>{`${hhmm(s0 + k * bucket)}–${hhmm(s0 + (k + 1) * bucket)}: ${c} headline${c === 1 ? '' : 's'}`}</title></rect>; })}
      {timeTicks(s0, s1).map((t) => <text key={t} x={x(t)} y={H + VB + 28} fontSize={11} fill="var(--text-3)" textAnchor="middle">{hhmm(t)}</text>)}
      <text x={L} y={H + 24} fontSize={11} fontFamily="Inter" fill="var(--text-3)">{`Headlines about this pair, per ${bucketText} (by publication time)`}</text>
      {hb && <CrossReadout x={xs[i]} y={y(hb[4])} top={0} bot={H} left={L} right={W} W={W} lines={[
        ['', hhmm(hb[0])],
        ...(lines.length > 1
          ? (() => {
            const vals = lines.map(([v, b]) => [v, closeOf(b, hb[0])] as [string, number | null]);
            const rowsOut: [string, string, string?][] = vals.map(([v, c]) => [v === 'truefx' ? 'TrueFX' : v.charAt(0).toUpperCase() + v.slice(1), c != null ? c.toFixed(dp) : 'no price']);
            const [a, b2] = vals;
            if (a[1] != null && b2[1] != null) rowsOut.push(['Difference', `${((b2[1] - a[1]) / pipSize).toFixed(1)} pips`]);
            return rowsOut;
          })()
          : [['Price', hb[4].toFixed(dp)] as [string, string]]),
        ...(near.length ? [['News', near[0].title.replace(/^\d\d:\d\d /, '').slice(0, 42) + (near[0].title.length > 48 ? '…' : '')] as [string, string]] : [])]} />}
    </svg>
  );
});

/** Research result (2018–2025, US releases): the move is complete within a minute and then holds. */
export const ReactionSpeed = memo(function ReactionSpeed() {
  const W = 520, H = 200, L = 34, cats: [string, number, string][] = [['Inflation', 17.3, 'vbusy'], ['Employment', 7.6, 'busy'], ['Growth', 5.4, 'calm']];
  const ts = [0, 1, 5, 15, 30, 60, 120], xs = [0, 0.12, 0.28, 0.46, 0.62, 0.8, 1];
  const x = (i: number) => L + xs[i] * (W - L - 10), y = (v: number) => H - 10 - (H - 30) * v / 20;
  const out: ReactNode[] = [];
  out.push(<rect key="m" x={x(0)} y={10} width={x(1) - x(0)} height={H - 20} fill="var(--release-soft)" />);
  out.push(<text key="mt" x={(x(0) + x(1)) / 2} y={26} fontSize={10} fontFamily="Inter" fontWeight={600} fill="var(--release)" textAnchor="middle">1st minute</text>);
  for (let g = 0; g <= 4; g++) out.push(<g key={`g${g}`}><line x1={L} x2={W - 10} y1={y(g * 5)} y2={y(g * 5)} stroke="var(--grid)" /><text x={L - 6} y={y(g * 5) + 4} fontSize={11} fill="var(--text-3)" textAnchor="end">{g * 5}</text></g>);
  for (const [n, v, c] of cats) {
    const vals = [0, v, v, v, v, v, v];
    out.push(<polyline key={n} points={vals.map((vv, i) => `${x(i)},${y(vv)}`).join(' ')} fill="none" stroke={toneVar(c)} strokeWidth={2.5} strokeLinejoin="round" />);
    out.push(<text key={`${n}l`} x={W - 8} y={y(v) - 6} fontSize={11} fontFamily="Inter" fontWeight={600} fill={toneVar(c)} textAnchor="end">{`${n} · ${v} bps`}</text>);
  }
  ts.forEach((t, i) => out.push(<text key={`t${i}`} x={x(i)} y={H + 8} fontSize={11} fill="var(--text-3)" textAnchor="middle">{t === 0 ? 'release' : `${t} min`}</text>));
  return <svg {...svgProps(W, H + 14)}>{out}</svg>;
});
