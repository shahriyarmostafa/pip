import { useEffect, useRef, type ReactNode } from 'react';
import { motion } from 'motion/react';
import { spring } from './motion';
import { audio } from './audio';

const paths = {
  mic: 'M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3ZM5 11a7 7 0 0 0 14 0M12 18v3',
  chat: 'M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z',
  moon: 'M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z',
  focus: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM8 12h8',
  close: 'M6 14l6-6 6 6',
  x: 'M7 7l10 10M17 7L7 17',
  send: 'M12 19V5M6 11l6-6 6 6',
  stop: 'M7 7h10v10H7Z',
  copy: 'M9 9h10v10H9ZM5 15V5h10',
  redo: 'M20 11a8 8 0 1 0-2.3 6.3M20 4v7h-7',
  gear: 'M4 7h10M18 7h2M4 17h2M10 17h10M16 4.5v5M8 14.5v5',
  history: 'M4 12a8 8 0 1 0 2.5-5.8L4 8.5M4 4v4.5h4.5M12 8v5l3 2',
  plus: 'M12 5v14M5 12h14',
  voice: 'M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  power: 'M12 3v8M6.5 6.8a8 8 0 1 0 11 0',
};
export type IconName = keyof typeof paths;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d={paths[name]} />
    </svg>
  );
}

export function Button({ icon, label, onClick, active, children, className = '' }: {
  icon?: IconName; label: string; onClick: () => void; active?: boolean; children?: ReactNode; className?: string;
}) {
  return (
    <motion.button type="button" className={`btn ${active ? 'on' : ''} ${className}`} aria-label={label} title={label} aria-pressed={active}
      whileHover={{ scale: 1.06 }} whileTap={{ scale: 0.88 }} transition={spring.press}
      onClick={e => { e.stopPropagation(); onClick(); }}>
      {icon && <Icon name={icon} />}{children}
    </motion.button>
  );
}

/** Fluid voice ribbons that flow into the creature while listening and out of it while speaking. */
export function Ribbons({ width, height, inward, still }: { width: number; height: number; inward: boolean; still: boolean }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current!, g = c.getContext('2d')!;
    const dpr = devicePixelRatio || 1;
    c.width = width * dpr; c.height = height * dpr; g.scale(dpr, dpr);
    const color = getComputedStyle(c).color;
    const mid = width / 2, dir = inward ? 1 : -1;
    const layers = [[1, 0.052, 7, 2.2, 0.95], [0.72, 0.083, 9.5, 1.5, 0.5], [0.5, 0.12, 12, 1, 0.3]];
    let id = 0, amp = 0;
    const draw = (now: number) => {
      amp += ((still ? 0.25 : audio.level(now / 1000)) - amp) * 0.18;
      g.clearRect(0, 0, width, height);
      g.strokeStyle = color; g.lineCap = 'round';
      for (const [gain, freq, speed, line, alpha] of layers) {
        g.beginPath();
        for (let x = 0; x <= width; x += 3) {
          const from = Math.abs(x - mid);
          const taper = Math.sin((Math.PI * x) / width) * Math.min(1, Math.max(0, (from - 34) / 38));
          const phase = from * freq + (still ? 0 : (now / 1000) * speed * dir);
          const y = height / 2 + Math.sin(phase) * Math.sin(phase * 0.37 + gain * 4) * (4 + amp * height * 0.4) * gain * taper;
          x ? g.lineTo(x, y) : g.moveTo(x, y);
        }
        g.lineWidth = line; g.globalAlpha = alpha; g.stroke();
      }
      if (!still) id = requestAnimationFrame(draw);
    };
    id = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(id);
  }, [width, height, inward, still]);
  return <canvas ref={ref} className="ribbons" style={{ width, height }} aria-hidden />;
}

export function Orbit() {
  return <div className="orbit" role="status" aria-label="Thinking"><i /><i /><i /></div>;
}
