// The island's liquid viscoelastic skin:
// velocity-preserving springs and an organic SVG droplet outline that reacts to momentum.
export interface Spring { x: number; v: number; t: number; k: number; c: number }
export const sprung = (x: number, k: number, c: number): Spring => ({ x, v: 0, t: x, k, c });

export interface MembraneDeform {
  /** Horizontal body velocity (px/s) for subtle momentum tilt/drag. */
  vx?: number;
  /** Vertical body velocity (px/s) for subtle vertical tension. */
  vy?: number;
  /** Horizontal expansion velocity (px/s) for side-wall bow/compression. */
  vw?: number;
  /** Vertical expansion velocity (px/s) for top/bottom elastic tension. */
  vh?: number;
  /** Extra organic droplet pull when the avatar peeks or stretches downward. */
  stretch?: number;
}

/** Returns true while the spring is still moving. */
export function advance(s: Spring, dt: number): boolean {
  const step = Math.min(0.05, Math.max(0, Number.isFinite(dt) ? dt : 0));
  for (let left = step; left > 0; left -= 1 / 240) {
    const h = Math.min(left, 1 / 240);
    s.v += (-s.k * (s.x - s.t) - s.c * s.v) * h;
    s.x += s.v * h;
  }
  if (Math.abs(s.v) < 0.08 && Math.abs(s.x - s.t) < 0.08) { s.x = s.t; s.v = 0; return false; }
  return true;
}

const clamp = (v: number, lo: number, hi: number) => {
  if (!Number.isFinite(v)) return 0;
  return v < lo ? lo : v > hi ? hi : v;
};

const n = (v: number) => (Number.isFinite(v) ? v : 0).toFixed(2);

/**
 * Outline in island-local pixels.
 * - Side edges bow subtly inward/outward with expansion velocity (viscoelastic tension).
 * - Lower edge cradles the creature (cx, cy, size) with a smooth droplet.
 * - Momentum shear tilts the belly organically when moving horizontally.
 * - Voice amplitude ripples along the lower membrane smoothly.
 */
export function outline(
  w: number,
  h: number,
  r: number,
  cx: number,
  cy: number,
  size: number,
  amp: number,
  time: number,
  deform?: MembraneDeform,
) {
  w = Math.max(8, Number.isFinite(w) ? w : 8);
  h = Math.max(8, Number.isFinite(h) ? h : 8);
  r = Math.max(2, Math.min(Number.isFinite(r) ? r : 2, w / 2, h / 2));
  cx = Number.isFinite(cx) ? cx : w / 2;
  cy = Number.isFinite(cy) ? cy : h / 2;
  size = Math.max(0, Number.isFinite(size) ? size : 0);
  amp = clamp(amp, 0, 2);
  time = Number.isFinite(time) ? time : 0;

  // Restrained viscoelastic coefficients — organic and premium, never cartoonish.
  const vw = clamp((deform?.vw ?? 0) * 0.0028, -4.5, 4.5);
  const vh = clamp((deform?.vh ?? 0) * 0.0022, -3.5, 3.5);
  const vx = clamp((deform?.vx ?? 0) * 0.006, -3.6, 3.6);
  const vy = clamp((deform?.vy ?? 0) * 0.004, -3.0, 3.0);
  const pull = clamp(deform?.stretch ?? 0, 0, 14);

  const k = r * 0.36;
  const reach = size / 2 + 5;
  const depth = Math.max(0, cy + reach - h) + pull;

  // Subtle side-wall bow: expanding pulls side walls taut (slight concave), settling swells softly out.
  const sideBow = clamp(-vw * 0.72 + vh * 0.35, -4.2, 4.2);
  const rightMidY = (r + (h - r)) * 0.5;
  const rightBowX = w + sideBow;
  const leftBowX = -sideBow;

  // Top edge stays anchored to the desktop edge with minimal tension so it feels connected.
  const topTension = clamp(-vh * 0.18, -1.2, 1.2);
  let d =
    `M0 ${n(r)}` +
    `C0 ${n(k)} ${n(k)} 0 ${n(r)} 0` +
    `Q${n(w * 0.5)} ${n(topTension)} ${n(w - r)} 0` +
    `C${n(w - k)} 0 ${n(w)} ${n(k)} ${n(w)} ${n(r)}` +
    `Q${n(rightBowX)} ${n(rightMidY)} ${n(w)} ${n(h - r)}`;

  const steps = 96;
  const spread = Math.max(8, reach * (1.08 + Math.min(0.18, pull * 0.012)));
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    const x = (w * (1 + Math.cos(Math.PI * t))) / 2;
    const edge = Math.min(x, w - x);
    const q = edge < r ? 1 - edge / r : 0;
    const base = h - r + r * Math.pow(Math.max(0, 1 - Math.pow(q, 2.4)), 1 / 2.4);
    const dx = x - cx;
    const drop = depth * Math.exp(-Math.pow(Math.abs(dx) / spread, 2.6));
    const env = Math.sin(Math.PI * t);
    // Subtle momentum drag tilts the belly slightly opposite horizontal motion.
    const inertia = (-vx * (dx / Math.max(24, w * 0.5)) * 0.9 + vy * 0.65) * env * env;
    // Soft liquid ripple driven by voice amplitude + tiny organic elasticity while expanding.
    const elasticRipple = Math.min(1.6, Math.abs(vh) * 0.25) * env * Math.sin(x * 0.045 - time * 8.5);
    const wave =
      amp * 5.6 * env * env * (Math.sin(x * 0.05 - time * 7) + 0.5 * Math.sin(x * 0.11 + time * 10)) +
      elasticRipple;
    d += `L${n(x)} ${n(base + drop + inertia + wave)}`;
  }

  d += `Q${n(leftBowX)} ${n(rightMidY)} 0 ${n(r)}Z`;
  return d;
}
