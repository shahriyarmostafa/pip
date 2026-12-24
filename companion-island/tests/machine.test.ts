import { test } from 'node:test';
import assert from 'node:assert/strict';
import { initial, reduce, islandMode, avatarMood, type Action, type State } from '../src/machine.ts';

const run = (...a: Action[]): State => a.reduce(reduce, initial);
const note = { id: 1, title: 'Hi', body: 'There' };

test('typed exchanges stay in the conversation', () => {
  for (const event of ['processing', 'streaming', 'error', 'disconnected'] as const)
    assert.equal(islandMode(run({ type: 'open', open: true }, { type: 'event', event })), 'conversation');
});

test('speaking to it takes over the panel, then gives it back', () => {
  const heard = run({ type: 'open', open: true }, { type: 'event', event: 'listening' });
  assert.equal(islandMode(heard), 'listening');
  const thinking = reduce(heard, { type: 'event', event: 'processing' });
  assert.equal(islandMode(thinking), 'thinking');
  assert.equal(islandMode(reduce(thinking, { type: 'event', event: 'completed' })), 'conversation');
});

test('cannot fall asleep while busy', () => {
  const s = run({ type: 'event', event: 'processing' }, { type: 'sleep', asleep: true });
  assert.equal(s.asleep, false);
});

test('focus mode queues notifications and delivers them after', () => {
  const s = run({ type: 'dnd', dnd: true }, { type: 'notify', note }, { type: 'notify', note });
  assert.equal(islandMode(s), 'idle');
  assert.equal(islandMode(reduce(s, { type: 'dnd', dnd: false })), 'notification');
});

test('a late completion does not hide an offline model', () => {
  const s = run({ type: 'event', event: 'disconnected' }, { type: 'event', event: 'completed' });
  assert.equal(islandMode(s), 'offline');
  assert.equal(avatarMood(s), 'blocked');
});

test('3-layer state composes activity, emotion, and ambient without conflict', () => {
  const s = run({ type: 'emotion', emotion: 'curious' }, { type: 'ambient', ambient: 'stretching' });
  assert.equal(s.activity, 'idle');
  assert.equal(s.emotion, 'curious');
  assert.equal(s.ambient, 'stretching');

  // Important interaction (listening) immediately preempts ambient stretching.
  const interrupted = reduce(s, { type: 'event', event: 'listening' });
  assert.equal(interrupted.activity, 'listening');
  assert.equal(interrupted.emotion, 'curious');
  assert.equal(interrupted.ambient, 'breathing');
});

test('cannot trigger disruptive ambient behaviors while busy or sleeping', () => {
  const busy = run({ type: 'event', event: 'processing' }, { type: 'ambient', ambient: 'peeking' });
  assert.equal(busy.ambient, 'breathing');

  const asleep = run({ type: 'sleep', asleep: true }, { type: 'emotion', emotion: 'happy' });
  assert.equal(asleep.asleep, true);
  assert.equal(asleep.emotion, 'sleepy');
  assert.equal(asleep.ambient, 'sleeping');

  const woken = reduce(asleep, { type: 'hover', hover: true });
  assert.equal(woken.asleep, false);
  assert.equal(woken.emotion, 'curious');
  assert.equal(woken.ambient, 'breathing');
});
