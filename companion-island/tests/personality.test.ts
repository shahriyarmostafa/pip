import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  AMBIENT_POOL,
  TIMING,
  nextAmbientDelay,
  nextBlinkDelay,
  nextPeekDuration,
  pickAmbientBehavior,
  poseForState,
  sleepStageForIdleMs,
} from '../src/personality.ts';

test('blink, ambient, and peek timings stay within organic guidelines', () => {
  for (const r of [0, 0.25, 0.5, 0.75, 1]) {
    const rng = () => r;
    const b = nextBlinkDelay(false, rng);
    assert.ok(b >= TIMING.blinkMinMs && b <= TIMING.blinkMaxMs);
    const a = nextAmbientDelay(rng);
    assert.ok(a >= TIMING.ambientMinMs && a <= TIMING.ambientMaxMs);
    const p = nextPeekDuration(rng);
    assert.ok(p >= TIMING.peekMinMs && p <= TIMING.peekMaxMs);
  }
});

test('shuffled bag picks every ambient behavior before repeating', () => {
  let bag: ReturnType<typeof pickAmbientBehavior>['nextBag'] = [];
  const seen = new Set<string>();
  for (let i = 0; i < AMBIENT_POOL.length; i++) {
    const res = pickAmbientBehavior(bag);
    seen.add(res.action);
    bag = res.nextBag;
  }
  assert.equal(seen.size, AMBIENT_POOL.length);
  assert.equal(bag.length, 0);
});

test('gradual sleep stages advance awake -> relaxed -> sleepy -> sleeping', () => {
  assert.equal(sleepStageForIdleMs(0, 40), 'awake');
  assert.equal(sleepStageForIdleMs(20_000, 40), 'relaxed');
  assert.equal(sleepStageForIdleMs(30_000, 40), 'sleepy');
  assert.equal(sleepStageForIdleMs(40_000, 40), 'sleeping');
});

test('poseForState responds continuously and resets cleanly for reduced motion', () => {
  const idle = poseForState('idle', 'neutral', 'breathing', 1.0, 0, false);
  const peek = poseForState('idle', 'neutral', 'peeking', 1.0, 0, false);
  assert.ok(peek.ty > idle.ty + 10);

  const reduced = poseForState('idle', 'happy', 'stretching', 1.0, 0.8, true);
  assert.deepEqual(reduced, { tx: 0, ty: 0, rot: 0, sx: 1, sy: 1 });
});
