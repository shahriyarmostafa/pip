import { useEffect, useState } from 'react';

export function useStored<T>(key: string, fallback: T) {
  const [value, set] = useState<T>(() => {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return fallback;
      const v = JSON.parse(raw);
      return fallback && typeof fallback === 'object' && !Array.isArray(fallback) ? { ...fallback, ...v } : v;
    } catch { return fallback; }
  });
  useEffect(() => {
    const id = setTimeout(() => {
      try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* full or blocked */ }
    }, 250);
    return () => clearTimeout(id);
  }, [key, value]);
  return [value, set] as const;
}

export interface Settings {
  theme: 'system' | 'dark' | 'light';
  reduced: boolean;
  autoHide: boolean;
  dnd: boolean;
  speak: boolean;
  useMic: boolean;
  handsFree: boolean;
  backend: 'skydive' | 'simulated' | 'ollama';
  url: string;
  model: string;
  sleepAfter: number;
}

export const defaults: Settings = {
  theme: 'dark', reduced: false, autoHide: false, dnd: false, speak: false, useMic: true, handsFree: true,
  backend: 'skydive', url: 'http://127.0.0.1:11434', model: 'qwen2.5:1.5b', sleepAfter: 45,
};
