'use client';

import Link from 'next/link';
import type { NewsItem } from '@/lib/retail/api';
import { useRetail } from '@/lib/retail/store';
import { Chip, hhmm, levelTone } from '../ui';

export function impactLabel(a: NewsItem): string {
  if (a.level === 'release') return a.release?.priced_in === false ? 'Release' : 'Release · priced in';
  if (a.level === 'not_fx') return 'Not about FX';
  if (a.top_ratio == null) return 'Size unknown';
  if (a.level === 'very_busy') return `Big move likely · ${a.top_ratio.toFixed(1)}×`;
  if (a.level === 'busy') return `Bigger moves likely · ${a.top_ratio.toFixed(1)}×`;
  return `Little effect · ${a.top_ratio.toFixed(1)}×`;
}

export function ArticleRowWide({ a }: { a: NewsItem }) {
  return (
    <Link href="/news" className="article" style={{ color: 'inherit' }} onClick={() => useRetail.getState().set({ articleId: a.id, panelOpen: true })}>
      <span className="t num">{hhmm(a.published_ms ?? a.received_ms)}</span>
      <span className="s" title={a.source}>{a.source}</span>
      <span className="h">{a.headline}</span>
      <span className="tags">{a.currencies.map((c) => <Chip key={c}>{c}</Chip>)}<Chip tone={levelTone(a.level)}>{impactLabel(a)}</Chip></span>
    </Link>
  );
}

export function ArticleRowCompact({ a, selected, onSelect }: { a: NewsItem; selected: boolean; onSelect: (id: string) => void }) {
  return (
    <div className={`article compact ${selected ? 'sel' : ''}`} onClick={() => onSelect(a.id)} role="button" tabIndex={0}
      onKeyDown={(e) => { if (e.key === 'Enter') onSelect(a.id); }}>
      <span className="t num">{hhmm(a.published_ms ?? a.received_ms)}</span>
      <span className="body"><span className="h">{a.headline}</span>
        <span className="meta"><span className="s">{a.source}</span>{a.currencies.map((c) => <Chip key={c}>{c}</Chip>)}<Chip tone={levelTone(a.level)}>{impactLabel(a)}</Chip></span></span>
    </div>
  );
}
