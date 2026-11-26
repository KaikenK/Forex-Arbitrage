import type { Metadata } from 'next';
import { AppShell } from '@/components/retail/AppShell';
import './retail.css';

export const metadata: Metadata = {
  title: 'Arbex',
  description: 'FX price gaps and the news behind them, explained in plain English.',
};

// Applies a saved light/dark choice before the first paint, so the page never flashes.
const THEME_SCRIPT = "try{var t=localStorage.getItem('arbex-theme');if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t)}catch(e){}";

export default function RetailLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      <AppShell>{children}</AppShell>
    </>
  );
}
