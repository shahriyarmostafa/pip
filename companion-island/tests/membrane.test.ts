import { test } from 'node:test';
import assert from 'node:assert/strict';
import { advance, outline, sprung } from '../src/membrane.ts';

test('outline stays valid for degenerate and overshooting sizes', () => {
  for (const [w, h, r] of [[0, 0, 0], [92, 20, 40], [440, 600, 40], [130, -3, -2]])
    assert.doesNotMatch(outline(w, h, r, w / 2, 20, 40, 1, 3), /NaN|Infinity/);
});

test('springs settle, even after being retargeted mid-flight', () => {
  const s = sprung(0, 250, 21);
  s.t = 100; advance(s, 0.05); s.t = -20;
  let frames = 0;
  while (advance(s, 1 / 60)) assert.ok(++frames < 600);
  assert.equal(s.x, -20);
});

test('viscoelastic deformation stays finite under extreme velocities and stretch', () => {
  const deformed = outline(304, 54, 27, 152, 41, 70, 1.5, 2.4, {
    vx: 9999,
    vy: -9999,
    vw: 50000,
    vh: -50000,
    stretch: 25,
  });
  assert.doesNotMatch(deformed, /NaN|Infinity/);
  const relaxed = outline(304, 54, 27, 152, 41, 70, 0, 0);
  assert.doesNotMatch(relaxed, /NaN|Infinity/);
  assert.notEqual(deformed, relaxed);
});
