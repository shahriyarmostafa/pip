import { useEffect, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { isDesktop } from './desktop';

export interface CaptionState {
  text: string;
  heard: string;
  streaming: boolean;
  visible: boolean;
  badge?: string;
  badgeTone?: string;
}

export function SideCaptionView({ caption, standalone = false }: { caption: CaptionState; standalone?: boolean }) {
  return (
    <div className={standalone ? 'caption-stage standalone' : 'caption-stage'} aria-live="polite">
      <AnimatePresence>
        {caption.visible && (caption.text || caption.heard) && (
          <motion.div
            key="side-caption"
            className="side-caption"
            initial={{ opacity: 0, x: 18 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: 14 }}
            transition={{ duration: 0.22, ease: [0.23, 1, 0.32, 1] }}
          >
            {(caption.badge || caption.heard) && (
              <div className="side-caption-meta">
                {caption.heard && <div className="side-caption-heard">{caption.heard}</div>}
                {caption.badge && (
                  <span className={`side-caption-badge tone-${caption.badgeTone || 'agy'}`}>
                    <i />{caption.badge}
                  </span>
                )}
              </div>
            )}
            {caption.text && (
              <div className="side-caption-text">
                {caption.text}
                {caption.streaming && <span className="side-caption-caret" />}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

/** Dedicated transparent, click-through Tauri window mounted at ?view=caption. */
export function CaptionWindow() {
  const [caption, setCaption] = useState<CaptionState>({
    text: '',
    heard: '',
    streaming: false,
    visible: false,
  });

  useEffect(() => {
    if (!isDesktop) return;
    let off: (() => void) | undefined;
    let dead = false;
    (async () => {
      const { invoke } = await import('@tauri-apps/api/core');
      const { listen } = await import('@tauri-apps/api/event');
      const un = await listen<CaptionState>('caption-state', e => setCaption(e.payload));
      if (dead) {
        un();
        return;
      }
      off = un;
      try {
        const latest = await invoke<CaptionState>('get_caption');
        if (!dead && latest && latest.visible) setCaption(latest);
      } catch { /* ignore */ }
    })();
    return () => { dead = true; off?.(); };
  }, []);

  return <SideCaptionView caption={caption} standalone />;
}
