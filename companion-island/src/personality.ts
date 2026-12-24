// Personality & ambient presence controller (pure timing & pose math for testability).
import type { AmbientBehavior, Emotion, Mood } from './machine';

export type AmbientAction = 'peek' | 'stretch' | 'look' | 'tilt' | 'smile';

export const TIMING = {
  blinkMinMs: 3000,
  blinkMaxMs: 8000,
  blinkDurationMs: 115,
  doubleBlinkChance: 0.18,
  ambientMinMs: 20000,
  ambientMaxMs: 90000,
  peekMinMs: 650,
  peekMaxMs: 1000,
  relaxRatio: 0.45,
  sleepyRatio: 0.72,
} as const;

export const AMBIENT_POOL: readonly AmbientAction[] = ['peek', 'stretch', 'look', 'tilt', 'smile'];

export interface PoseTarget {
  tx: number;
  ty: number;
  rot: number;
  sx: number;
  sy: number;
}

/** Irregular blinking interval between 3–8 seconds (slower when sleepy). */
export function nextBlinkDelay(sleepy = false, rng: () => number = Math.random): number {
  const base = TIMING.blinkMinMs + rng() * (TIMING.blinkMaxMs - TIMING.blinkMinMs);
  return Math.round(sleepy ? Math.min(TIMING.blinkMaxMs, base * 1.15) : base);
}

/** Randomized ambient behavior interval between 20–90 seconds so presence stays subtle. */
export function nextAmbientDelay(rng: () => number = Math.random): number {
  return Math.round(TIMING.ambientMinMs + rng() * (TIMING.ambientMaxMs - TIMING.ambientMinMs));
}

/** Peeking duration between 650–1000ms. */
export function nextPeekDuration(rng: () => number = Math.random): number {
  return Math.round(TIMING.peekMinMs + rng() * (TIMING.peekMaxMs - TIMING.peekMinMs));
}

/** Shuffled bag picker so no ambient behavior repeats until all others have played. */
export function pickAmbientBehavior(
  bag: AmbientAction[],
  rng: () => number = Math.random,
): { action: AmbientAction; nextBag: AmbientAction[] } {
  const pool = bag.length > 0 ? [...bag] : [...AMBIENT_POOL].sort(() => rng() - 0.5);
  const action = pool.pop()!;
  return { action, nextBag: pool };
}

/** Gradual inactivity progression: awake -> relaxed -> sleepy -> sleeping. */
export function sleepStageForIdleMs(
  idleMs: number,
  sleepAfterSec: number,
): 'awake' | 'relaxed' | 'sleepy' | 'sleeping' {
  const totalMs = Math.max(1000, sleepAfterSec * 1000);
  if (idleMs >= totalMs) return 'sleeping';
  if (idleMs >= totalMs * TIMING.sleepyRatio) return 'sleepy';
  if (idleMs >= totalMs * TIMING.relaxRatio) return 'relaxed';
  return 'awake';
}

/**
 * Continuous pose target for the persistent avatar spring rig.
 * Combines breathing (3.8s awake / 6.2s sleep), activity posture, emotion, and ambient behavior.
 */
export function poseForState(
  mood: Mood,
  emotion: Emotion,
  ambient: AmbientBehavior,
  timeSec: number,
  amp: number,
  reduced: boolean,
): PoseTarget {
  if (reduced) {
    return { tx: 0, ty: 0, rot: 0, sx: 1, sy: 1 };
  }

  // Breathing cycle: 3.8s neutral, gentler/slower when relaxed or sleeping.
  let period = 3.8;
  let breathAmp = 0.026;
  if (mood === 'sleep') { period = 6.0; breathAmp = 0.032; }
  else if (mood === 'acting') { period = 1.9; breathAmp = 0.032; }
  else if (mood === 'listening') { period = 2.6; breathAmp = 0.028; }
  else if (mood === 'thinking') { period = 3.0; breathAmp = 0.024; }
  else if (emotion === 'relaxed' || emotion === 'sleepy') { period = 4.7; breathAmp = 0.028; }

  const wave = Math.sin((2 * Math.PI * timeSec) / period);
  let tx = 0;
  let ty = wave * 0.85;
  let rot = 0;
  let sx = 1 + wave * breathAmp;
  let sy = 1 - wave * breathAmp * 0.9;

  // Mood/activity baseline posture
  if (mood === 'listening') {
    rot += -5.5 + wave * 1.1;
    ty += -1.2;
    sx *= 1.02;
    sy *= 1.02;
  } else if (mood === 'thinking') {
    const sway = Math.sin(timeSec * 1.7);
    rot += sway * 6.5;
    tx += sway * 1.8;
  } else if (mood === 'blocked') {
    sy *= 0.93;
    sx *= 1.03;
    ty += 2.2;
  } else if (mood === 'sleep') {
    rot += 6.5 + wave * 1.5;
    sy *= 0.91;
    sx *= 1.04;
    ty += 3.0;
  }

  // Subtle emotional modulation layered cleanly over activity
  if (emotion === 'curious' && mood === 'idle') {
    rot += 6.0;
    ty += -1.0;
  } else if (emotion === 'happy' && mood !== 'sleep') {
    ty += -1.5;
    sx *= 1.025;
    sy *= 1.025;
  } else if (emotion === 'relaxed' && mood === 'idle') {
    rot += 2.0;
    sy *= 0.975;
    sx *= 1.015;
  } else if (emotion === 'sleepy' && mood !== 'sleep') {
    rot += 4.5;
    sy *= 0.94;
    sx *= 1.03;
    ty += 2.0;
  } else if (emotion === 'confused' && mood !== 'blocked') {
    rot += -5.0;
  }

  // Ambient layer overlays seamlessly (interrupted cleanly when activity changes)
  if (ambient === 'peeking' && mood === 'idle') {
    ty += 16.0;
    sy *= 1.04;
    sx *= 0.97;
  } else if (ambient === 'stretching' && mood === 'idle') {
    ty += -8.5;
    sx *= 0.94;
    sy *= 1.11;
    rot += -3.5 * Math.sin(timeSec * 2.2);
  }

  // Voice amplitude gives gentle buoyant energy while speaking/listening.
  const voiceScale = 1 + Math.max(0, Math.min(1, amp)) * 0.065;
  sx *= voiceScale;
  sy *= voiceScale;

  return { tx, ty, rot, sx, sy };
}
