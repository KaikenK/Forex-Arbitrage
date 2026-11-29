'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { startLive } from '@/lib/retail/live';
import { useRetail, type Theme } from '@/lib/retail/store';
import { Icon, fxClosed, whenText } from './ui';
import { useNow } from './screens/Market';

const ROUTES: [string, string, string][] = [
  ['/', 'home', 'Market today'], ['/opportunities', 'opportunities', 'Opportunities'], ['/news', 'news', 'News'],
  ['/pairs', 'pairs', 'Pairs'], ['/releases', 'releases', 'Releases'], ['/replay', 'replay', 'Replay'], ['/connect', 'connect', 'Connect venues'],
  ['/status', 'status', 'System status'],
];

const DARK_QUERY = '(prefers-color-scheme: dark)';
const subscribeScheme = (cb: () => void) => {
  const m = window.matchMedia(DARK_QUERY);
  m.addEventListener('change', cb);
  return () => m.removeEventListener('change', cb);
};

export function useIsDark() {
  const theme = useRetail((s) => s.theme);
  // server snapshot is light; React re-renders after hydration without a mismatch
  const system = useSyncExternalStore(subscribeScheme, () => window.matchMedia(DARK_QUERY).matches, () => false);
  return theme ? theme === 'dark' : system;
}

function setTheme(theme: Theme) {
  useRetail.getState().set({ theme });
  try { if (theme) localStorage.setItem('arbex-theme', theme); } catch { /* storage unavailable */ }
  if (theme) document.documentElement.setAttribute('data-theme', theme);
}

function VenuesCard() {
  // select the stable snapshot object; deriving a new array inside the selector would re-render forever
  const pairs = useRetail((s) => s.snapshot?.pairs);
  const venues = useMemo(() => {
    const m = new Map<string, boolean>();
    for (const l of (pairs || []).flatMap((p) => p.venues)) m.set(l.venue, (m.get(l.venue) ?? true) && !!l.healthy);
    return m;
  }, [pairs]);
  return (
    <div className="venues">
      <div className="h">Your venues</div>
      {venues.size === 0 && <div className="small muted">Waiting for prices…</div>}
      {[...venues].map(([v, ok]) => (
        <div key={v}><span className="dot" style={{ background: ok ? 'var(--up)' : 'var(--busy)' }} /><b style={{ fontWeight: 500, textTransform: 'capitalize' }}>{v === 'truefx' ? 'TrueFX' : v}</b> · {ok ? 'connected' : 'delayed'}</div>
      ))}
    </div>
  );
}

/** Shown on every screen when the backend stops answering, so a silent outage never reads as a calm market. */
function OutageBanner() {
  const asOf = useRetail((s) => s.snapshot?.as_of);
  const now = useNow(2000);
  const [mountedAt] = useState(() => Date.now());
  if (!now) return null;
  const down = asOf ? now - asOf > 10_000 : now - mountedAt > 8_000;
  if (!down) return null;
  return (
    <div className="banner" style={{ background: 'var(--down-soft)', margin: '16px 24px 0' }}>
      <Icon name="info" />
      <div className="txt"><b>{asOf ? 'Arbex has stopped updating' : 'Cannot reach Arbex'}</b>
        <p>{asOf ? `The last update was ${Math.round((now - asOf) / 1000)} s ago. Prices, gaps and news on screen are frozen until the backend answers again.` : 'The backend on this computer is not answering. Nothing on screen is live until it does.'}</p></div>
    </div>
  );
}

/** Weekend notice: venues barely update, so the screens are quiet for a known reason. */
function MarketClosedBanner() {
  const now = useNow(60_000);
  const { closed, reopensMs } = fxClosed(now);
  if (!closed || !reopensMs) return null;
  return (
    <div className="banner" style={{ background: 'var(--bg-subtle)', margin: '16px 24px 0' }}>
      <Icon name="info" />
      <div className="txt"><b>The currency market is closed for the weekend</b>
        <p>It reopens {whenText(reopensMs)} your time (Sunday 22:00 UTC). Until then the venues barely update, so no new gaps appear; Arbex shows the last trading session instead where it can.</p></div>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const dark = useIsDark();
  const connected = useRetail((s) => s.wsConnected);

  useEffect(() => {
    startLive();
    let saved: string | null = null;
    try { saved = localStorage.getItem('arbex-theme'); } catch { /* storage unavailable */ }
    if (saved === 'light' || saved === 'dark') useRetail.getState().set({ theme: saved });
    if (window.innerWidth <= 1100) useRetail.getState().set({ panelOpen: false });
  }, []);

  const active = (href: string) => (href === '/' ? path === '/' : path.startsWith(href));
  return (
    <div className="rx">
      <div className="app">
        <aside className="sidebar">
          <div className="logo"><div className="mark">A</div><div><b>Arbex</b><small>FX, explained</small></div></div>
          {ROUTES.map(([href, icon, label]) => (
            <Link key={href} href={href} className={`nav ${active(href) ? 'active' : ''}`}><Icon name={icon} />{label}</Link>
          ))}
          <div className="grow" />
          <VenuesCard />
          <div className="small muted" style={{ padding: '6px 4px 0' }}>
            <span className="dot" style={{ background: connected ? 'var(--up)' : 'var(--down)' }} />{connected ? 'Live stream connected' : 'Reconnecting…'}
          </div>
          <div className="theme-toggle">
            <button className={dark ? '' : 'on'} onClick={() => setTheme('light')}><Icon name="sun" size={16} />Light</button>
            <button className={dark ? 'on' : ''} onClick={() => setTheme('dark')}><Icon name="moon" size={16} />Dark</button>
          </div>
        </aside>
        <div id="view">
          <div className="mobile-top">
            <div className="logo" style={{ padding: 0 }}><div className="mark">A</div><div><b>Arbex</b></div></div>
            <span style={{ flex: 1 }} />
            <button className="tab" aria-label="Switch theme" onClick={() => setTheme(dark ? 'light' : 'dark')}><Icon name={dark ? 'sun' : 'moon'} size={16} /></button>
            <Link className="tab" href={path.startsWith('/status') ? '/connect' : '/status'}>{path.startsWith('/status') ? 'Venues' : 'Status'}</Link>
          </div>
          <OutageBanner />
          <MarketClosedBanner />
          {children}
        </div>
      </div>
      <nav className="bottom-nav">
        {ROUTES.slice(0, 5).map(([href, icon, label]) => (
          <Link key={href} href={href} className={active(href) ? 'active' : ''}><Icon name={icon} size={22} />{label.split(' ')[0]}</Link>
        ))}
      </nav>
    </div>
  );
}
