// Persistent living Avatar.
// Your artwork is only ever scaled, rotated, moved, and smoothly crossfaded — never altered.
// Driven by a continuous, interruptible spring rig so state changes carry velocity seamlessly.
import { useEffect, useRef, useState } from 'react';
import { advance, sprung } from './membrane';
import type { AmbientBehavior, Emotion, Mood, Reaction } from './machine';
import {
  TIMING,
  nextAmbientDelay,
  nextBlinkDelay,
  nextPeekDuration,
  pickAmbientBehavior,
  poseForState,
  type AmbientAction,
} from './personality';

export type AvatarArt = Partial<Record<Mood | Emotion | 'blink', string>>;
type Face = 'open' | 'wide' | 'up' | 'half' | 'happy' | 'closed' | 'worried' | 'yawn';

const moodFaces: Record<Mood, Face> = {
  idle: 'open',
  listening: 'wide',
  thinking: 'up',
  acting: 'open',
  confirm: 'open',
  done: 'happy',
  blocked: 'worried',
  sleep: 'closed',
};

const emotionFaces: Partial<Record<Emotion, Face>> = {
  curious: 'open',
  happy: 'happy',
  surprised: 'wide',
  confused: 'worried',
  relaxed: 'half',
  sleepy: 'half',
};

export interface AvatarMotionSample {
  peekY: number;
  stretch: number;
  offsetX: number;
}

export interface AvatarProps {
  art: AvatarArt;
  mood: Mood;
  emotion: Emotion;
  ambient: AmbientBehavior;
  reaction: { kind: Reaction; n: number } | null;
  reduced: boolean;
  /** Asks the island to let the creature dangle below its edge. */
  onPeek: (ms: number) => void;
  /** Reports ambient state transitions cleanly to the 3-layer state machine. */
  onAmbient: (behavior: AmbientBehavior) => void;
  /** Continuous motion coupling so the membrane droplet follows the avatar organically. */
  onMotion?: (sample: AvatarMotionSample) => void;
  /** Imperative ref slot for anticipation impulses from the Island. */
  impulseRef?: React.MutableRefObject<((kind: 'anticipate' | 'settle' | 'stretch' | 'tilt') => void) | null>;
}

const reactionImpulses: Record<Reaction, { vx?: number; vy?: number; vr?: number; vsx?: number; vsy?: number; face?: Face; faceMs?: number }> = {
  happy: { vy: -195, vr: -95, vsx: 1.4, vsy: 1.5, face: 'happy', faceMs: 900 },
  curious: { vx: 45, vr: 145, vsx: 0.4, vsy: 0.6 },
  confused: { vx: -40, vr: -155, vsx: -0.3, vsy: -0.3, face: 'worried', faceMs: 900 },
  surprised: { vy: -175, vsx: -1.1, vsy: 2.1, face: 'wide', faceMs: 560 },
  wake: { vy: -130, vr: -115, vsx: 1.2, vsy: 1.7, face: 'wide', faceMs: 520 },
  nod: { vy: 135, vsy: -0.8, vsx: 0.5 },
  wiggle: { vr: -175, vy: -55, vsx: 0.4, vsy: 0.5, face: 'happy', faceMs: 850 },
};

export function Avatar({
  art,
  mood,
  emotion,
  ambient,
  reaction,
  reduced,
  onPeek,
  onAmbient,
  onMotion,
  impulseRef,
}: AvatarProps) {
  const root = useRef<HTMLDivElement>(null);
  const rigRef = useRef<HTMLDivElement>(null);
  const [blink, setBlink] = useState(false);
  const [moment, setMoment] = useState<Face | null>(null);
  const lastLook = useRef(0);

  // Persistent spring rig — NEVER unmounted or reset when state changes.
  const rig = useRef({
    tx: sprung(0, 220, 17),
    ty: sprung(0, 210, 16),
    rot: sprung(0, 190, 15),
    sx: sprung(1, 240, 18),
    sy: sprung(1, 220, 17),
    lx: sprung(0, 155, 16),
    ly: sprung(0, 155, 16),
    lookTargetX: 0,
    lookTargetY: 0,
  });

  // Live snapshot ref so the single rAF loop never restarts on state changes.
  const live = useRef({ mood, emotion, ambient, reduced, onMotion });
  live.current = { mood, emotion, ambient, reduced, onMotion };
  const wakeLoopRef = useRef<(() => void) | null>(null);

  // Continuous single rAF loop; throttles automatically when idle/sleeping/hidden to spare CPU for Gemma.
  useEffect(() => {
    let raf = 0;
    let sleepTimer = 0;
    let last = 0;
    let lastMotionEmit = 0;
    let lastTransform = '';
    let lastLx = '';
    let lastLy = '';
    let active = true;

    const tick = (now: number) => {
      raf = 0;
      if (!active) return;
      const cur = live.current;
      const dt = Math.min(0.033, (now - (last || now - 16)) / 1000);
      last = now;
      const t = now / 1000;
      const s = rig.current;

      const amp = parseFloat(root.current?.parentElement?.style.getPropertyValue('--amp') || '0') || 0;
      const pose = poseForState(cur.mood, cur.emotion, cur.ambient, t, amp, cur.reduced);

      s.tx.t = pose.tx;
      s.ty.t = pose.ty;
      s.rot.t = pose.rot;
      s.sx.t = pose.sx;
      s.sy.t = pose.sy;
      s.lx.t = cur.mood === 'sleep' || cur.reduced ? 0 : s.lookTargetX;
      s.ly.t = cur.mood === 'sleep' || cur.reduced ? 0 : s.lookTargetY;

      if (cur.reduced) {
        for (const key of ['tx', 'ty', 'rot', 'sx', 'sy', 'lx', 'ly'] as const) {
          s[key].x = s[key].t;
          s[key].v = 0;
        }
      } else {
        advance(s.tx, dt);
        advance(s.ty, dt);
        advance(s.rot, dt);
        advance(s.sx, dt);
        advance(s.sy, dt);
        advance(s.lx, dt);
        advance(s.ly, dt);
      }

      if (rigRef.current) {
        const tx = s.tx.x + s.lx.x * 2.6;
        const ty = s.ty.x + s.ly.x * 1.6;
        const rot = s.rot.x + s.lx.x * 4.8;
        const nextTransform =
          `translate3d(${tx.toFixed(2)}%, ${ty.toFixed(2)}%, 0) rotate(${rot.toFixed(2)}deg) scale(${s.sx.x.toFixed(4)}, ${s.sy.x.toFixed(4)})`;
        if (nextTransform !== lastTransform) {
          lastTransform = nextTransform;
          rigRef.current.style.transform = nextTransform;
        }
      }
      if (root.current) {
        const nextLx = s.lx.x.toFixed(2);
        const nextLy = s.ly.x.toFixed(2);
        if (nextLx !== lastLx) {
          lastLx = nextLx;
          root.current.style.setProperty('--lx', nextLx);
        }
        if (nextLy !== lastLy) {
          lastLy = nextLy;
          root.current.style.setProperty('--ly', nextLy);
        }
      }

      const settled =
        !cur.reduced &&
        cur.mood === 'idle' &&
        (cur.ambient === 'none' || cur.ambient === 'breathing' || cur.ambient === 'blinking') &&
        amp < 0.005 &&
        Math.abs(s.tx.x - s.tx.t) < 0.08 &&
        Math.abs(s.ty.x - s.ty.t) < 0.08 &&
        Math.abs(s.rot.x - s.rot.t) < 0.15 &&
        Math.abs(s.sx.x - s.sx.t) < 0.004 &&
        Math.abs(s.sy.x - s.sy.t) < 0.004 &&
        Math.abs(s.lx.x - s.lx.t) < 0.02 &&
        Math.abs(s.ly.x - s.ly.t) < 0.02 &&
        Math.abs(s.tx.v) < 0.5 &&
        Math.abs(s.ty.v) < 0.5 &&
        Math.abs(s.rot.v) < 0.5 &&
        Math.abs(s.sx.v) < 0.05 &&
        Math.abs(s.sy.v) < 0.05;

      // Report subtle motion coupling to the Island membrane only when actively moving.
      if (!settled && cur.onMotion && now - lastMotionEmit > 15) {
        lastMotionEmit = now;
        const peekY = Math.max(0, s.ty.x - 1.5);
        const stretch = cur.ambient === 'stretching' ? Math.max(0, (s.sy.x - 1) * 28) : (peekY > 0.5 ? Math.min(11, peekY * 0.55) : 0);
        cur.onMotion({ peekY, stretch, offsetX: s.tx.x });
      }

      if (document.hidden) {
        sleepTimer = window.setTimeout(() => { raf = requestAnimationFrame(tick); }, 400);
      } else if (cur.reduced) {
        sleepTimer = window.setTimeout(() => { raf = requestAnimationFrame(tick); }, 300);
      } else if (cur.mood === 'sleep') {
        // Light ~4fps breathing while sleeping to preserve laptop resources for local AI.
        sleepTimer = window.setTimeout(() => { raf = requestAnimationFrame(tick); }, 240);
      } else if (settled) {
        // Gentle ~7fps idle breathing to minimize background WebView2/DWM CPU.
        sleepTimer = window.setTimeout(() => { raf = requestAnimationFrame(tick); }, 140);
      } else {
        raf = requestAnimationFrame(tick);
      }
    };

    const wake = () => {
      if (!active) return;
      if (sleepTimer) {
        clearTimeout(sleepTimer);
        sleepTimer = 0;
      }
      if (!raf) raf = requestAnimationFrame(tick);
    };

    wakeLoopRef.current = wake;
    raf = requestAnimationFrame(tick);
    return () => {
      active = false;
      wakeLoopRef.current = null;
      cancelAnimationFrame(raf);
      clearTimeout(sleepTimer);
    };
  }, []);

  // Wake immediately to 60fps whenever behavioral state changes.
  useEffect(() => {
    wakeLoopRef.current?.();
  }, [mood, emotion, ambient, reaction?.n]);

  // Expose impulse trigger so Island anticipation/settlement couples directly into the avatar rig.
  useEffect(() => {
    if (!impulseRef) return;
    impulseRef.current = (kind) => {
      if (live.current.reduced) return;
      const s = rig.current;
      if (kind === 'anticipate') {
        s.ty.v += 95;
        s.sx.v += 0.9;
        s.sy.v -= 1.2;
      } else if (kind === 'settle') {
        s.ty.v += -55;
        s.sx.v += -0.45;
        s.sy.v += 0.65;
      } else if (kind === 'stretch') {
        s.ty.v += -120;
        s.sy.v += 1.6;
        s.sx.v += -0.9;
        s.rot.v += -45;
      } else if (kind === 'tilt') {
        s.rot.v += (Math.random() < 0.5 ? -1 : 1) * 140;
      }
      wakeLoopRef.current?.();
    };
    return () => { impulseRef.current = null; };
  }, [impulseRef]);

  // Contextual reactions add velocity impulses — interrupting mid-stretch blends naturally!
  useEffect(() => {
    if (!reaction || reduced) return;
    const imp = reactionImpulses[reaction.kind];
    const s = rig.current;
    if (imp.vx) s.tx.v += imp.vx;
    if (imp.vy) s.ty.v += imp.vy;
    if (imp.vr) s.rot.v += imp.vr;
    if (imp.vsx) s.sx.v += imp.vsx;
    if (imp.vsy) s.sy.v += imp.vsy;
    if (imp.face) {
      setMoment(imp.face);
      const id = window.setTimeout(() => setMoment(null), imp.faceMs ?? 800);
      return () => clearTimeout(id);
    }
  }, [reaction?.n, reduced]);

  // Respond smoothly when DevPanel or ambient controller triggers peeking / stretching / looking.
  useEffect(() => {
    if (reduced) return;
    if (ambient === 'peeking') {
      onPeek(nextPeekDuration());
      rig.current.lookTargetX = 0;
      rig.current.lookTargetY = 0.85;
      const id = window.setTimeout(() => {
        rig.current.lookTargetX = 0;
        rig.current.lookTargetY = 0;
      }, 900);
      return () => clearTimeout(id);
    }
    if (ambient === 'stretching') {
      setMoment('yawn');
      rig.current.ty.v -= 110;
      rig.current.sy.v += 1.4;
      rig.current.sx.v -= 0.7;
      const id = window.setTimeout(() => setMoment(null), 1400);
      return () => clearTimeout(id);
    }
    if (ambient === 'looking') {
      const dir = Math.random() < 0.5 ? -1 : 1;
      rig.current.lookTargetX = dir * 0.95;
      rig.current.lookTargetY = -0.2;
      const t1 = window.setTimeout(() => {
        rig.current.lookTargetX = -dir * 0.9;
        rig.current.lookTargetY = -0.1;
      }, 780);
      const t2 = window.setTimeout(() => {
        rig.current.lookTargetX = 0;
        rig.current.lookTargetY = 0;
      }, 1580);
      return () => { clearTimeout(t1); clearTimeout(t2); };
    }
  }, [ambient, reduced, onPeek]);

  // Cursor gaze tracking & playful rub-to-purr interaction.
  useEffect(() => {
    let lastX = 0, dir = 0, turns: number[] = [], idleAt = 0, purr = 0;
    const move = (x: number, y: number) => {
      const b = root.current?.getBoundingClientRect();
      if (!b || mood === 'sleep' || reduced) return;
      const dx = x - (b.left + b.width / 2), dy = y - (b.top + b.height / 2);
      const d = Math.hypot(dx, dy) || 1, k = Math.min(1, d / 160);
      lastLook.current = performance.now();
      const nextLx = (dx / d) * k;
      const nextLy = (dy / d) * k;
      const changed = Math.abs(nextLx - rig.current.lookTargetX) > 0.03 || Math.abs(nextLy - rig.current.lookTargetY) > 0.03;
      rig.current.lookTargetX = nextLx;
      rig.current.lookTargetY = nextLy;
      if (changed) wakeLoopRef.current?.();
      clearTimeout(idleAt);
      idleAt = window.setTimeout(() => {
        rig.current.lookTargetX = 0;
        rig.current.lookTargetY = 0;
        wakeLoopRef.current?.();
      }, 2400);

      if (d < b.width / 2) {
        const next = Math.sign(x - lastX);
        const now = performance.now();
        if (next && next !== dir) { dir = next; turns = [...turns.filter(t => now - t < 1100), now]; }
        if (turns.length > 4) {
          turns = [];
          setMoment('happy');
          rig.current.rot.v += -180;
          rig.current.ty.v += -65;
          rig.current.sy.v += 0.8;
          clearTimeout(purr);
          purr = window.setTimeout(() => setMoment(null), 1500);
        }
      }
      lastX = x;
    };
    const dom = (e: PointerEvent) => move(e.clientX, e.clientY);
    const native = (e: Event) => { const p = (e as CustomEvent).detail; move(p.x, p.y); };
    addEventListener('pointermove', dom);
    addEventListener('native-cursor', native);
    return () => {
      removeEventListener('pointermove', dom);
      removeEventListener('native-cursor', native);
      clearTimeout(idleAt);
      clearTimeout(purr);
      rig.current.lookTargetX = 0;
      rig.current.lookTargetY = 0;
    };
  }, [mood, reduced]);

  // Irregular blinking every 3–8 seconds, occasional soft double-blink.
  useEffect(() => {
    if (mood === 'sleep') return;
    let timer = 0;
    const close = (again: boolean) => {
      setBlink(true);
      timer = window.setTimeout(() => {
        setBlink(false);
        if (again) timer = window.setTimeout(() => close(false), 115);
        else schedule();
      }, TIMING.blinkDurationMs);
    };
    const schedule = () => {
      const delay = nextBlinkDelay(emotion === 'sleepy' || emotion === 'relaxed');
      timer = window.setTimeout(() => close(Math.random() < TIMING.doubleBlinkChance), delay);
    };
    schedule();
    return () => { clearTimeout(timer); setBlink(false); };
  }, [mood, emotion]);

  // Subtle ambient presence every 20–90 seconds when idle & awake (shuffled bag, non-repetitive).
  useEffect(() => {
    if (mood !== 'idle' || reduced || emotion === 'sleepy') return;
    let timer = 0, revert = 0, bag: AmbientAction[] = [];
    const schedule = () => {
      timer = window.setTimeout(() => {
        if (!document.hidden && performance.now() - lastLook.current > 2500) {
          const picked = pickAmbientBehavior(bag);
          bag = picked.nextBag;
          const act = picked.action;
          if (act === 'peek') {
            const dur = nextPeekDuration();
            onAmbient('peeking');
            onPeek(dur);
            revert = window.setTimeout(() => onAmbient('breathing'), dur + 200);
          } else if (act === 'stretch') {
            onAmbient('stretching');
            revert = window.setTimeout(() => onAmbient('breathing'), 1600);
          } else if (act === 'look') {
            onAmbient('looking');
            revert = window.setTimeout(() => onAmbient('breathing'), 1700);
          } else if (act === 'tilt') {
            rig.current.rot.v += (Math.random() < 0.5 ? -1 : 1) * 125;
          } else if (act === 'smile') {
            setMoment('happy');
            revert = window.setTimeout(() => setMoment(null), 1100);
          }
        }
        schedule();
      }, nextAmbientDelay());
    };
    schedule();
    return () => { clearTimeout(timer); clearTimeout(revert); };
  }, [mood, reduced, emotion, onAmbient, onPeek]);

  const face = moment ?? emotionFaces[emotion] ?? moodFaces[mood];
  const activeSrc =
    (blink && art.blink) ||
    art[mood] ||
    art[emotion] ||
    art.idle;

  // Crossfade custom artwork smoothly instead of abruptly swapping images.
  const [shownSrc, setShownSrc] = useState(activeSrc);
  const [prevSrc, setPrevSrc] = useState<string | undefined>(undefined);
  useEffect(() => {
    if (activeSrc === shownSrc) return;
    setPrevSrc(shownSrc);
    setShownSrc(activeSrc);
    const id = window.setTimeout(() => setPrevSrc(undefined), 260);
    return () => clearTimeout(id);
  }, [activeSrc, shownSrc]);

  return (
    <div ref={root} className="avatar" data-mood={mood} data-emotion={emotion} data-ambient={ambient} data-face={face} data-blink={blink}>
      <div ref={rigRef} className="layer avatar-rig">
        {shownSrc ? (
          <div className="avatar-stack">
            {prevSrc && <img className="avatar-img prev" src={prevSrc} alt="" draggable={false} />}
            <img className="avatar-img current" src={shownSrc} alt="" draggable={false} />
          </div>
        ) : (
          <StandIn />
        )}
      </div>
    </div>
  );
}

function StandIn() {
  return (
    <svg className="creature" viewBox="0 0 100 100" aria-hidden>
      <defs>
        <radialGradient id="body" cx=".36" cy=".26" r=".9">
          <stop offset="0" stopColor="#fff" stopOpacity=".55" />
          <stop offset=".45" stopColor="#fff" stopOpacity="0" />
          <stop offset="1" stopColor="#3b1420" stopOpacity=".38" />
        </radialGradient>
      </defs>
      <g className="tuft"><path d="M50 16C49 8 53 3 60 4" /><circle cx="61" cy="4.5" r="3.6" /></g>
      <path className="skin" d="M50 12C77 12 94 31 94 56C94 80 77 94 50 94C23 94 6 80 6 56C6 31 23 12 50 12Z" />
      <path fill="url(#body)" d="M50 12C77 12 94 31 94 56C94 80 77 94 50 94C23 94 6 80 6 56C6 31 23 12 50 12Z" />
      <g className="face">
        <ellipse className="cheek" cx="23" cy="65" rx="7" ry="4" />
        <ellipse className="cheek" cx="77" cy="65" rx="7" ry="4" />
        <g className="eyes">
          <g className="eye"><ellipse cx="35" cy="53" rx="6.5" ry="9" /><circle className="glint" cx="37.3" cy="49.5" r="2.3" /></g>
          <g className="eye"><ellipse cx="65" cy="53" rx="6.5" ry="9" /><circle className="glint" cx="67.3" cy="49.5" r="2.3" /></g>
        </g>
        <path className="arcs up" d="M28 56Q35 45 42 56M58 56Q65 45 72 56" />
        <path className="arcs down" d="M28 53Q35 60 42 53M58 53Q65 60 72 53" />
        <path className="brows" d="M28 43L41 39M72 43L59 39" />
        <ellipse className="mouth" cx="50" cy="71" rx="5" ry="4" />
      </g>
    </svg>
  );
}
