// Native bridge. Does nothing in a browser.
export const isDesktop = '__TAURI_INTERNALS__' in window;

export function quitDesktop() {
  if (!isDesktop) return;
  import('@tauri-apps/api/core')
    .then(({ invoke }) => invoke('quit_app'))
    .catch(() => {});
}

export interface CaptionPush {
  text: string;
  heard: string;
  streaming: boolean;
  visible: boolean;
  badge?: string;
  badgeTone?: string;
}

export function pushNativeCaption(payload: CaptionPush) {
  if (!isDesktop) return;
  import('@tauri-apps/api/core')
    .then(({ invoke }) => invoke('set_caption', {
      text: payload.text,
      heard: payload.heard,
      streaming: payload.streaming,
      visible: payload.visible,
      badge: payload.badge ?? '',
      badgeTone: payload.badgeTone ?? '',
    }))
    .catch(() => {});
}

export function startDesktopBridge(actions: {
  toggle: () => void;
  talk: () => void;
  focus: () => void;
  handsFree?: () => void;
}) {
  if (!isDesktop) return () => {};
  let off: Array<() => void> = [];
  let dead = false, timer = 0, last = '';
  (async () => {
    const { invoke } = await import('@tauri-apps/api/core');
    const { listen } = await import('@tauri-apps/api/event');
    const subs = await Promise.all([
      listen('toggle', () => actions.toggle()),
      listen('talk', () => actions.talk()),
      listen('focus-mode', () => actions.focus()),
      listen('hands-free', () => actions.handsFree?.()),
      listen<{ x: number; y: number }>('cursor', e => dispatchEvent(new CustomEvent('native-cursor', { detail: e.payload }))),
    ]);
    if (dead) return subs.forEach(u => u());
    off = subs;
    // Tell the shell which rectangles accept the mouse; everywhere else clicks pass through.
    timer = window.setInterval(() => {
      const rects = [...document.querySelectorAll('[data-hit]')].map(el => {
        const b = el.getBoundingClientRect();
        return [b.left, b.top, b.width, b.height].map(Math.round);
      });
      const key = JSON.stringify(rects);
      if (key !== last) { last = key; invoke('set_hit_rects', { rects }); }
    }, 60);
  })();
  return () => { dead = true; clearInterval(timer); off.forEach(u => u()); };
}
