import { createRoot } from 'react-dom/client';
import { useEffect, useRef } from 'react';
import { MotionConfig } from 'motion/react';
import { Island } from './Island';
import { CaptionWindow, SideCaptionView } from './CaptionOverlay';
import { DevPanel } from './DevPanel';
import { useCompanion } from './useCompanion';
import { isDesktop, startDesktopBridge } from './desktop';
import { useStored } from './store';
import type { AvatarArt } from './Avatar';
import './styles.css';

declare const __DEVPANEL__: boolean;

// Files named after a state (idle.png, thinking.webp, blink.png ...) in src/avatar ship with the app.
const bundled: AvatarArt = Object.fromEntries(
  Object.entries(import.meta.glob<string>('./avatar/*.{png,webp,gif,svg,jpg}', { eager: true, query: '?url', import: 'default' }))
    .map(([path, url]) => [path.split('/').pop()!.split('.')[0], url]),
);

/** Accent follows the most saturated colors in your avatar. */
function useAccent(src?: string) {
  useEffect(() => {
    const root = document.documentElement;
    if (!src) { root.style.removeProperty('--accent'); return; }
    const img = new Image();
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = c.height = 32;
      const g = c.getContext('2d')!;
      g.drawImage(img, 0, 0, 32, 32);
      const d = g.getImageData(0, 0, 32, 32).data;
      let x = 0, y = 0, total = 0;
      for (let i = 0; i < d.length; i += 4) {
        const [r, gr, b, a] = [d[i] / 255, d[i + 1] / 255, d[i + 2] / 255, d[i + 3] / 255];
        const max = Math.max(r, gr, b), sat = max - Math.min(r, gr, b);
        if (a < 0.8 || sat < 0.15) continue;
        const h = Math.atan2(Math.sqrt(3) * (gr - b), 2 * r - gr - b);
        x += Math.cos(h) * sat; y += Math.sin(h) * sat; total += sat;
      }
      if (total > 2) root.style.setProperty('--accent', `hsl(${Math.round((Math.atan2(y, x) * 180) / Math.PI + 360) % 360} 70% var(--accent-l))`);
    };
    img.src = src;
  }, [src]);
}

function App() {
  const c = useCompanion();
  const [custom, setArt] = useStored<AvatarArt>('companion.art', {});
  const art = { ...bundled, ...custom };
  const latest = useRef(c);
  latest.current = c;
  useAccent(art.idle);

  useEffect(() => {
    const root = document.documentElement;
    if (c.settings.theme === 'system') delete root.dataset.theme; else root.dataset.theme = c.settings.theme;
    root.classList.toggle('reduced', c.settings.reduced);
  }, [c.settings.theme, c.settings.reduced]);

  useEffect(() => {
    const toggle = () => (latest.current.state.open ? latest.current.close() : latest.current.open());
    const talk = () => latest.current.toggleMic();
    const focus = () => latest.current.setSettings({ dnd: !latest.current.settings.dnd });
    const handsFree = () => latest.current.toggleHandsFree();
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') latest.current.close();
      // Space talks over the assistant when you are not typing.
      const s = latest.current.state.activity;
      if (e.code === 'Space' && !e.ctrlKey && !e.metaKey && !e.repeat && (s === 'speaking' || s === 'processing' || s === 'streaming')
        && !(e.target as HTMLElement).matches('input,textarea,select,button')) {
        e.preventDefault(); latest.current.bargeIn();
      }
      // In the desktop app these are global shortcuts registered natively.
      if (isDesktop || !(e.ctrlKey || e.metaKey) || !e.shiftKey) return;
      if (e.code === 'Space') { e.preventDefault(); toggle(); }
      if (e.code === 'KeyM') { e.preventDefault(); talk(); }
    };
    addEventListener('keydown', key);
    const stopBridge = startDesktopBridge({ toggle, talk, focus, handsFree });
    return () => { removeEventListener('keydown', key); stopBridge(); };
  }, []);

  return (
    <MotionConfig reducedMotion={c.settings.reduced ? 'always' : 'user'}>
      <main className={isDesktop ? 'native' : 'desktop'}
        onPointerDown={e => { if (e.target === e.currentTarget) c.close(); }}>
        <Island c={c} art={art} />
        {!isDesktop && <SideCaptionView caption={c.caption} />}
      </main>
      {__DEVPANEL__ && <DevPanel c={c} art={art} setArt={setArt} />}
    </MotionConfig>
  );
}

const isCaptionWindow = new URLSearchParams(location.search).get('view') === 'caption';
createRoot(document.getElementById('root')!).render(isCaptionWindow ? <CaptionWindow /> : <App />);
