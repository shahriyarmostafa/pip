// Motion constants and the shape the island takes in every state.
import type { IslandMode } from './machine';

export const spring = {
  content: { type: 'spring', stiffness: 380, damping: 30, mass: 0.95 },
  press: { type: 'spring', stiffness: 680, damping: 24 },
} as const;

/**
 * [stiffness, damping] for the viscoelastic body and persistent avatar rig.
 * Deliberately staggered axes give subtle mass, anticipation, squash-stretch, and soft settling.
 */
export const physics = {
  w: [275, 22],
  h: [235, 19],
  r: [250, 26],
  ox: [205, 20],
  cy: [220, 16],
  size: [265, 19],
  lean: [135, 16],
  hide: [230, 26],
  tuft: [105, 7],
  squash: [290, 20],
  avatar: [240, 18],
  look: [160, 18],
} as const;

/** Contents slide out from behind the creature after sufficient space opens up. */
export const side = (from: -1 | 0 | 1) => ({
  initial: { opacity: 0, x: -16 * from, scale: 0.92 },
  animate: { opacity: 1, x: 0, scale: 1, transition: { ...spring.content, delay: 0.08 } },
  exit: { opacity: 0, x: -10 * from, scale: 0.94, pointerEvents: 'none' as const, transition: { duration: 0.09 } },
});

export const reveal = {
  initial: { opacity: 0, y: 6, scale: 0.985 },
  animate: { opacity: 1, y: 0, scale: 1, transition: { ...spring.content, delay: 0.06 } },
  exit: { opacity: 0, y: 4, pointerEvents: 'none' as const, transition: { duration: 0.09 } },
};

/** ox: creature offset from centre. 'left' pins it to the left side. */
interface Shape { w: number; h: number; r: number; size: number; cy: number; left?: number }

export const geometry: Record<IslandMode, Shape> = {
  idle: { w: 132, h: 36, r: 18, size: 40, cy: 23 },
  hover: { w: 304, h: 54, r: 27, size: 70, cy: 41 },
  listening: { w: 408, h: 68, r: 34, size: 90, cy: 52 },
  thinking: { w: 212, h: 50, r: 25, size: 74, cy: 43 },
  speaking: { w: 392, h: 66, r: 33, size: 96, cy: 54 },
  notification: { w: 392, h: 80, r: 34, size: 68, cy: 44, left: 42 },
  success: { w: 184, h: 44, r: 22, size: 58, cy: 32 },
  error: { w: 376, h: 68, r: 32, size: 64, cy: 38, left: 40 },
  sleeping: { w: 92, h: 20, r: 10, size: 30, cy: 11 },
  offline: { w: 252, h: 48, r: 24, size: 48, cy: 27, left: 32 },
  conversation: { w: 440, h: 600, r: 40, size: 78, cy: 54 },
};
