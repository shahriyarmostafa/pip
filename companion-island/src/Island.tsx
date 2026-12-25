// One body for every state. Springs drive its size, the creature's position and the skin around both,
// so they move together and can be retargeted mid-flight.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotionConfig } from 'motion/react';
import { Avatar, type AvatarArt, type AvatarMotionSample } from './Avatar';
import { Conversation } from './Conversation';
import { Button, Icon, Ribbons } from './ui';
import { geometry, physics, reveal, side } from './motion';
import { islandMode, avatarMood, type IslandMode } from './machine';
import { advance, outline, sprung } from './membrane';
import { audio } from './audio';
import type { Controller } from './useCompanion';

function useViewport() {
  const [v, set] = useState({ w: innerWidth, h: innerHeight });
  useEffect(() => {
    const f = () => set({ w: innerWidth, h: innerHeight });
    addEventListener('resize', f);
    return () => removeEventListener('resize', f);
  }, []);
  return v;
}

function useBody(
  mode: IslandMode,
  w: number,
  h: number,
  hidden: boolean,
  reduced: boolean,
  impulseRef: React.MutableRefObject<((kind: 'anticipate' | 'settle' | 'stretch' | 'tilt') => void) | null>,
) {
  const being = useRef<HTMLDivElement>(null);
  const skin = useRef<SVGPathElement>(null);
  const creature = useRef<HTMLButtonElement>(null);
  const g = geometry[mode];
  const [sim] = useState(() => {
    const s = (key: keyof typeof physics, x: number) => sprung(x, physics[key][0], physics[key][1]);
    return {
      w: s('w', w), h: s('h', h), r: s('r', g.r), ox: s('ox', 0), cy: s('cy', g.cy), size: s('size', g.size),
      lx: s('lean', 0), ly: s('lean', 0), hide: s('hide', 0), tuft: s('tuft', 0),
    };
  });
  const run = useRef({
    raf: 0,
    last: 0,
    amp: 0,
    peekUntil: 0,
    live: false,
    reduced,
    cy: g.cy,
    avatarStretch: 0,
    avatarOffsetX: 0,
    contractTimer: 0,
  });
  run.current.live = mode === 'listening' || mode === 'speaking';
  run.current.reduced = reduced;

  const frame = useCallback((now: number) => {
    const r = run.current;
    const dt = Math.min(0.033, (now - (r.last || now - 16)) / 1000);
    r.last = now;
    const peeking = now < r.peekUntil;
    sim.cy.t = r.cy + (peeking ? 16 : 0);
    sim.tuft.t = Math.max(-35, Math.min(35, -(sim.ox.v + sim.lx.v) * 0.14 - sim.cy.v * 0.1));
    let moving = false;
    for (const s of Object.values(sim)) {
      if (r.reduced) { s.x = s.t; s.v = 0; } else moving = advance(s, dt) || moving;
    }
    const target = r.live && !r.reduced ? 0.08 + audio.level(now / 1000) * 0.92 : 0;
    r.amp += (target - r.amp) * Math.min(1, dt * 14);
    if (!r.live && r.amp < 0.004) r.amp = 0;

    const W = sim.w.x, H = sim.h.x, size = Math.max(4, sim.size.x);
    const cx = W / 2 + sim.ox.x + r.avatarOffsetX * 0.25;
    const cy = sim.cy.x;
    const b = being.current, c = creature.current;
    if (b && c && skin.current) {
      b.style.width = `${W}px`;
      b.style.height = `${H}px`;
      b.style.transform = `translate3d(${-W / 2 + sim.lx.x}px, ${sim.ly.x + sim.hide.x}px, 0)`;
      b.style.setProperty('--r', `${Math.max(0, sim.r.x)}px`);
      c.style.transform = `translate3d(${cx - 50}px, ${cy - 50}px, 0) scale(${size / 100})`;
      c.style.setProperty('--amp', r.amp.toFixed(3));
      c.style.setProperty('--tuft', `${sim.tuft.x.toFixed(1)}deg`);
      skin.current.setAttribute(
        'd',
        outline(W, H, sim.r.x, cx, cy, size, r.amp, now / 1000, {
          vx: sim.ox.v + sim.lx.v,
          vy: sim.cy.v + sim.ly.v,
          vw: sim.w.v,
          vh: sim.h.v,
          stretch: r.reduced ? 0 : r.avatarStretch,
        }),
      );
    }
    r.raf = moving || r.live || r.amp > 0 || peeking || r.avatarStretch > 0.15 ? requestAnimationFrame(frame) : 0;
    if (!r.raf) r.last = 0;
  }, [sim]);

  const wake = useCallback(() => { if (!run.current.raf) run.current.raf = requestAnimationFrame(frame); }, [frame]);
  const peek = useCallback((ms: number) => { run.current.peekUntil = performance.now() + ms; wake(); }, [wake]);
  const onMotion = useCallback((sample: AvatarMotionSample) => {
    const r = run.current;
    const prev = r.avatarStretch;
    r.avatarStretch = sample.stretch;
    r.avatarOffsetX = sample.offsetX;
    if (sample.stretch > 0.25 || Math.abs(sample.stretch - prev) > 0.25) wake();
  }, [wake]);

  useLayoutEffect(() => {
    clearTimeout(run.current.contractTimer);
    const applyTargets = (anticipate: boolean) => {
      if (anticipate && !reduced) {
        // Coordinated anticipation: membrane & avatar pull softly inward before springing outward.
        sim.w.v -= 220;
        sim.h.v -= 130;
        sim.size.v -= 55;
        impulseRef.current?.('anticipate');
      } else if (!reduced && w < sim.w.t - 40) {
        impulseRef.current?.('settle');
      }
      sim.w.t = w; sim.h.t = h; sim.r.t = g.r; sim.size.t = g.size;
      sim.ox.t = g.left ? g.left - w / 2 : 0;
      run.current.cy = g.cy;
      sim.hide.t = hidden ? -(h + g.size) : 0;
      wake();
    };

    const bigExpand = (w - sim.w.t > 36 || h - sim.h.t > 60) && mode !== 'conversation';
    const bigContract = (sim.w.t - w > 120 || sim.h.t - h > 160) && !reduced;
    if (bigContract) {
      // Let inner controls begin fading out slightly before the island contracts around them.
      run.current.contractTimer = window.setTimeout(() => applyTargets(false), 55);
    } else {
      applyTargets(bigExpand);
    }
  }, [mode, w, h, hidden, reduced, g, sim, wake, impulseRef]);

  useEffect(() => () => {
    cancelAnimationFrame(run.current.raf);
    clearTimeout(run.current.contractTimer);
    run.current.raf = 0;
  }, []);

  const lean = useCallback((x: number, y: number) => {
    if (sim.lx.t !== x || sim.ly.t !== y) { sim.lx.t = x; sim.ly.t = y; wake(); }
  }, [sim, wake]);

  return { being, skin, creature, lean, peek, onMotion };
}

export function Island({ c, art }: { c: Controller; art: AvatarArt }) {
  const mode = islandMode(c.state);
  const reduced = !!useReducedMotionConfig();
  const view = useViewport();
  const g = geometry[mode];
  const w = Math.min(g.w, view.w - 20), h = Math.min(g.h, view.h - 24);
  const hoverTimer = useRef(0);
  const [near, setNear] = useState(false);
  const hidden = c.settings.autoHide && (mode === 'idle' || mode === 'sleeping') && !near;
  const impulseRef = useRef<((kind: 'anticipate' | 'settle' | 'stretch' | 'tilt') => void) | null>(null);
  const { being, skin, creature, lean, peek, onMotion } = useBody(mode, w, h, hidden, reduced, impulseRef);
  const { dispatch } = c;
  const { activity } = c.state;

  // The island leans toward an approaching cursor.
  useEffect(() => {
    const move = (x: number, y: number, native: boolean) => {
      setNear(y < 60 && Math.abs(x - innerWidth / 2) < 190);
      const boxes = [being.current, creature.current].map(e => e!.getBoundingClientRect());
      const [b] = boxes;
      const dx = x - (b.left + b.width / 2), dy = y - (b.top + b.height / 2);
      const gap = Math.hypot(Math.max(0, Math.abs(dx) - b.width / 2), Math.max(0, Math.abs(dy) - b.height / 2));
      const k = mode === 'idle' && !reduced && gap < 100 ? 1 - gap / 100 : 0;
      lean(Math.round(Math.max(-1, Math.min(1, dx / 90)) * 7 * k), Math.round(Math.sign(dy) * 4 * k));
      // Once the window turns click-through the page may never see pointerleave.
      if (native && mode === 'hover' && !boxes.some(r => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom)) {
        dispatch({ type: 'hover', hover: false });
      }
    };
    const dom = (e: PointerEvent) => move(e.clientX, e.clientY, false);
    const nat = (e: Event) => { const p = (e as CustomEvent).detail; move(p.x, p.y, true); };
    addEventListener('pointermove', dom);
    addEventListener('native-cursor', nat);
    return () => { removeEventListener('pointermove', dom); removeEventListener('native-cursor', nat); };
  }, [mode, reduced, lean, dispatch, being, creature]);

  const enter = () => { clearTimeout(hoverTimer.current); dispatch({ type: 'hover', hover: true }); };
  const leave = () => { hoverTimer.current = window.setTimeout(() => dispatch({ type: 'hover', hover: false }), 260); };
  const activate = () => { if (mode !== 'conversation') c.open(); };

  /** Tapping the creature is the voice control: talk, finish, or interrupt. */
  const tap = () => {
    if (activity === 'listening') c.toggleMic();
    else if (activity === 'speaking' || activity === 'processing' || activity === 'streaming') c.bargeIn();
    else if (mode === 'hover' || mode === 'conversation') c.listen();
    else c.open();
  };
  const tapLabel = activity === 'listening' ? 'Finish speaking' : mode === 'speaking' || mode === 'thinking' ? 'Interrupt and talk' : 'Talk to companion';

  const note = c.state.note;

  return (
    <div className="dock">
      <div ref={being} className="being" data-mode={mode}
        onPointerEnter={e => { if (e.pointerType === 'mouse') enter(); }}
        onPointerLeave={leave}
        onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) leave(); }}>
        <svg className="skin-layer" width="1" height="1"><path ref={skin} data-hit onClick={activate} /></svg>

        <div className="island" data-hit onClick={activate}
          role={mode === 'conversation' ? 'dialog' : 'button'} aria-label="Companion"
          tabIndex={mode === 'conversation' ? -1 : 0}
          onKeyDown={e => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); activate(); } }}
          onFocus={e => { if (e.target === e.currentTarget && e.currentTarget.matches(':focus-visible')) enter(); }}>
          <AnimatePresence initial={false}>
            <div key={mode} className={`content c-${mode}`}
              style={{ width: w, height: h }}>
              {mode === 'idle' && <motion.div className="end right" {...side(1)}>
                {c.state.queued.length > 0
                  ? <span className="count">{c.state.queued.length}</span>
                  : c.settings.handsFree && (
                    <span
                      className={`hf-dot tone-${c.routeMode === 'direct' ? 'direct' : c.routeMode === 'local' ? 'local' : c.routeMode === 'offline' ? 'offline' : 'agy'}`}
                      title={`${c.pipProfile === 'lite' ? 'Pip Lite (Snapshot)' : 'Pip (Live Screen)'} · Hands-free · ${c.routingPref === 'smart' ? 'Smart' : c.routingPref === 'online' ? 'Online' : c.routingPref === 'offline' || c.routingPref === 'local' ? 'Offline' : 'Auto'} (${c.isOnline ? 'Online' : 'Offline'} · ${c.routeMode === 'direct' ? 'Direct' : c.routeMode === 'local' ? 'Local Qwen' : c.routeMode === 'offline' ? 'Qwen' : 'Helium'})${c.routeNote ? ` — ${c.routeNote}` : ''}`}
                    />
                  )}
              </motion.div>}

              {mode === 'hover' && <>
                <motion.div className="end left" {...side(-1)}>
                  <Button icon="chat" label="Open conversation" onClick={c.open} />
                  <Button icon="mic" label={c.settings.handsFree ? 'Pause hands-free' : 'Enable hands-free'} active={c.settings.handsFree} onClick={c.toggleHandsFree} />
                </motion.div>
                <motion.div className="end right" {...side(1)}>
                  <Button icon="focus" label="Focus mode" active={c.settings.dnd} onClick={() => c.setSettings({ dnd: !c.settings.dnd })} />
                  <Button icon="moon" label="Sleep" onClick={() => { dispatch({ type: 'hover', hover: false }); dispatch({ type: 'sleep', asleep: true }); }} />
                </motion.div>
              </>}

              {(mode === 'listening' || mode === 'speaking') && <>
                <motion.div className="surface" {...reveal}><Ribbons width={w - 96} height={h} inward={mode === 'listening'} still={reduced} /></motion.div>
                <motion.div className="end left" {...side(-1)}><Button icon="x" label="End voice" onClick={c.endVoice} /></motion.div>
                <motion.div className="end right" {...side(1)}>
                  {mode === 'listening'
                    ? <Button icon="send" label="Finish speaking" className="primary" onClick={c.toggleMic} />
                    : <Button icon="stop" label="Stop speaking" onClick={c.stop} />}
                </motion.div>
                <span className="sr" role="status">{mode === 'listening' ? 'Listening' : 'Speaking'}</span>
              </>}

              {mode === 'thinking' && <>
                <motion.div className="end left motes" {...side(-1)}><i /><i /><i /></motion.div>
                <motion.div className="end right" {...side(1)}>
                  <button type="button" className="takeover-btn" onClick={e => { e.stopPropagation(); c.takeOver(); }}>Take over</button>
                </motion.div>
                <span className="sr" role="status">{activity === 'streaming' ? 'Writing' : 'Thinking'}</span>
              </>}

              {mode === 'notification' && note && <>
                <motion.div className="message" {...side(1)} role="status"><strong>{note.title}</strong><span>{note.body}</span></motion.div>
                <motion.div className="end right" {...side(1)}><Button icon="x" label="Dismiss" onClick={() => dispatch({ type: 'dismiss' })} /></motion.div>
              </>}

              {mode === 'success' && <motion.div className="end right tick" {...side(1)}>
                <Icon name={activity === 'interrupted' ? 'stop' : 'check'} />
                <span className="sr" role="status">{activity === 'interrupted' ? 'Stopped' : 'Done'}</span>
              </motion.div>}

              {mode === 'error' && <>
                <motion.div className="message" {...side(1)} role="status"><strong>That didn’t go through</strong><span>Your message is saved.</span></motion.div>
                <motion.div className="end right" {...side(1)}><Button icon="redo" label="Retry" onClick={() => { c.open(); c.regenerate(); }} /></motion.div>
              </>}

              {mode === 'offline' && <motion.div className="message" {...side(1)} role="status"><strong>Gemma is offline</strong><span>Start Ollama to reconnect</span></motion.div>}

              {mode === 'conversation' && <motion.div className="surface" {...reveal}><Conversation c={c} /></motion.div>}
            </div>
          </AnimatePresence>
        </div>

        <button type="button" ref={creature} className="creature-slot" data-hit aria-label={tapLabel} title={tapLabel}
          onClick={tap}>
          <Avatar
            art={art}
            mood={avatarMood(c.state)}
            emotion={c.state.emotion}
            ambient={c.state.ambient}
            reaction={c.reaction}
            reduced={reduced}
            onPeek={peek}
            onAmbient={c.triggerAmbient}
            onMotion={onMotion}
            impulseRef={impulseRef}
          />
        </button>
      </div>
    </div>
  );
}
