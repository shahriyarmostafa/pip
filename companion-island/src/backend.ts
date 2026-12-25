export interface ChatTurn { role: 'system' | 'user' | 'assistant'; content: string }

const SYSTEM_PROMPT =
  'You are a concise, warm, helpful desktop companion running locally via Gemma 4. Keep replies clear and brief unless the user asks for detail.';

export interface Backend {
  /** Resolves with the model name, or null when the model cannot be reached. */
  health(): Promise<string | null>;
  stream(history: ChatTurn[], signal: AbortSignal): AsyncGenerator<string>;
}

const wait = (ms: number, signal: AbortSignal) => new Promise<void>((res, rej) => {
  if (signal.aborted) return rej(new DOMException('Aborted', 'AbortError'));
  const stop = () => { clearTimeout(id); rej(new DOMException('Aborted', 'AbortError')); };
  const id = setTimeout(() => { signal.removeEventListener('abort', stop); res(); }, ms);
  signal.addEventListener('abort', stop, { once: true });
});

const replies = [
  'Sure. Start with the smallest piece you can finish today, then build outward from it. Want me to sketch the first step?',
  'Here is the short version: keep the state in one place, derive everything else from it, and the animations mostly take care of themselves.',
  'I can help with that. This is a simulated reply, so connect Ollama in Settings when you want real answers from Gemma.',
];
let turn = 0;

export const simulated: Backend = {
  async health() { return 'Gemma (simulated)'; },
  async *stream(_history, signal) {
    await wait(1100, signal);
    for (const token of replies[turn++ % replies.length].match(/\S+\s*/g)!) {
      await wait(35 + Math.random() * 60, signal);
      yield token;
    }
  },
};

export interface ConfirmPrompt {
  type: 'confirm' | 'elevated';
  thought: string;
  speak: string;
  reasons: string[];
  actions: string[];
}

export type RouteMode = 'direct' | 'antigravity' | 'local' | 'offline';
export type RoutingPref = 'auto' | 'smart' | 'online' | 'offline' | 'local';
export type PipProfile = 'live' | 'lite';

export interface RouteStatus {
  routeMode?: RouteMode;
  routingPref?: RoutingPref;
  routeNote?: string;
  pipProfile?: PipProfile;
  liveScreenActive?: boolean;
  online?: boolean;
}

export function skydive(
  sidecarUrl: string,
  fallbackOllamaUrl: string,
  model: string,
  onConfirm?: (prompt: ConfirmPrompt | null) => void,
  onRouteChange?: (info: RouteStatus) => void,
): Backend {
  const base = sidecarUrl.replace(/\/+$/, '');
  const fallback = ollama(fallbackOllamaUrl, model);
  const emitRoute = (j: {
    route_mode?: string; routing_pref?: string; route_note?: string;
    pip_profile?: string; live_screen_active?: boolean; online?: boolean;
  }) => {
    if (!onRouteChange) return;
    if (
      !j.route_mode && !j.routing_pref && j.route_note === undefined
      && !j.pip_profile && j.live_screen_active === undefined && j.online === undefined
    ) return;
    onRouteChange({
      routeMode: j.route_mode as RouteMode | undefined,
      routingPref: j.routing_pref as RoutingPref | undefined,
      routeNote: j.route_note,
      pipProfile: j.pip_profile as PipProfile | undefined,
      liveScreenActive: j.live_screen_active,
      online: j.online,
    });
  };
  return {
    async health() {
      try {
        const r = await fetch(`${base}/health`, { signal: AbortSignal.timeout(2000) });
        if (r.ok) {
          const j = await r.json() as {
            agent?: boolean; model?: string; route_mode?: string; routing_pref?: string; route_note?: string;
            pip_profile?: string; live_screen_active?: boolean; online?: boolean;
          };
          emitRoute(j);
          if (j.agent) return `Skydive · ${j.model || model || 'gemma4:e2b'}`;
        }
      } catch { /* fall through to Ollama */ }
      return fallback.health();
    },
    async *stream(history, signal) {
      const lastUser = [...history].reverse().find(m => m.role === 'user')?.content?.trim() || '';
      if (!lastUser) return;

      let startRes: {
        ok?: boolean; run_id?: number; instant_reply?: string | null; error?: string;
        route_mode?: string; routing_pref?: string; route_note?: string;
        pip_profile?: string; live_screen_active?: boolean; online?: boolean;
      };
      try {
        const r = await fetch(`${base}/agent/run`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ goal: lastUser }),
          signal,
        });
        if (!r.ok) throw new Error(`sidecar ${r.status}`);
        startRes = await r.json();
        emitRoute(startRes);
      } catch (e) {
        if (signal.aborted) throw e;
        onConfirm?.(null);
        yield* fallback.stream(history, signal);
        return;
      }

      if (startRes.instant_reply) {
        onConfirm?.(null);
        yield startRes.instant_reply;
        return;
      }

      const myRunId = startRes.run_id ?? 0;
      let shownSteps = 0;
      let shownReplyLen = 0;
      const emitSnapshot = function* (st: {
        run_id: number;
        running: boolean;
        state: string;
        steps: string[];
        reply: string;
        confirm: ConfirmPrompt | null;
        done: boolean;
        error: string;
        route_mode?: string;
        routing_pref?: string;
        route_note?: string;
        pip_profile?: string;
        live_screen_active?: boolean;
      }) {
        if (myRunId && st.run_id !== myRunId) return 'stop' as const;
        emitRoute(st);
        onConfirm?.(st.confirm ?? null);

        while (shownSteps < st.steps.length) {
          const stepLine = st.steps[shownSteps++];
          yield (shownSteps === 1 ? '' : '\n') + `• ${stepLine}`;
        }

        if (st.reply && st.reply.length > shownReplyLen) {
          const chunk = st.reply.slice(shownReplyLen);
          const prefix = shownSteps > 0 && shownReplyLen === 0 ? '\n\n' : '';
          shownReplyLen = st.reply.length;
          yield prefix + chunk;
        }

        if (st.done) {
          onConfirm?.(null);
          if (st.error) {
            yield (shownSteps > 0 || shownReplyLen > 0 ? '\n' : '') + st.error;
          }
          return 'stop' as const;
        }
        return 'more' as const;
      };

      try {
        // Real-time SSE push stream for sub-2ms token delivery.
        let usedSse = false;
        try {
          const sse = await fetch(`${base}/agent/stream?run_id=${myRunId}`, { signal });
          if (sse.ok && sse.body) {
            usedSse = true;
            const reader = sse.body.pipeThrough(new TextDecoderStream()).getReader();
            let buf = '';
            while (!signal.aborted) {
              const { value, done } = await reader.read();
              buf += value ?? '';
              const lines = buf.split('\n');
              buf = done ? '' : lines.pop()!;
              for (const line of lines) {
                if (!line.startsWith('data: ')) continue;
                const raw = line.slice(6).trim();
                if (!raw) continue;
                const st = JSON.parse(raw);
                const gen = emitSnapshot(st);
                while (true) {
                  const step = gen.next();
                  if (step.done) {
                    if (step.value === 'stop') return;
                    break;
                  }
                  yield step.value;
                }
              }
              if (done) break;
            }
          }
        } catch (e) {
          if (signal.aborted) throw e;
          usedSse = false;
        }

        if (!usedSse) {
          while (!signal.aborted) {
            await wait(40, signal);
            const sr = await fetch(`${base}/agent/status`, { signal });
            if (!sr.ok) continue;
            const st = await sr.json();
            const gen = emitSnapshot(st);
            while (true) {
              const step = gen.next();
              if (step.done) {
                if (step.value === 'stop') return;
                break;
              }
              yield step.value;
            }
          }
        }
      } finally {
        onConfirm?.(null);
        if (signal.aborted) {
          fetch(`${base}/agent/stop`, { method: 'POST' }).catch(() => {});
        }
      }
    },
  };
}

export function ollama(url: string, model: string): Backend {
  const base = url.replace(/\/+$/, '');
  let resolved = model;
  return {
    async health() {
      try {
        const r = await fetch(`${base}/api/tags`, { signal: AbortSignal.timeout(2500) });
        if (!r.ok) return null;
        const names: string[] = (await r.json()).models.map((m: { name: string }) => m.name);
        const hit = model
          ? names.find(n => n === model || n === `${model}:latest`)
          : names.find(n => n.toLowerCase().includes('gemma'));
        if (hit) resolved = hit;
        return hit ?? null;
      } catch { return null; }
    },
    async *stream(history, signal) {
      if (!resolved && !(await this.health())) throw new TypeError('No Gemma model found');
      const messages: ChatTurn[] = history[0]?.role === 'system'
        ? history
        : [{ role: 'system', content: SYSTEM_PROMPT }, ...history];
      const r = await fetch(`${base}/api/chat`, {
        method: 'POST', signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: resolved,
          messages,
          stream: true,
          think: false,
          keep_alive: '15m',
          options: { num_ctx: 2048, num_thread: 4, num_predict: 320 },
        }),
      });
      if (!r.ok || !r.body) throw new Error(`Ollama returned ${r.status}`);
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending = '';
      while (true) {
        const { value, done } = await reader.read();
        pending += value ?? '';
        const lines = pending.split('\n');
        pending = done ? '' : lines.pop()!;
        for (const line of lines) {
          if (!line.trim()) continue;
          const j = JSON.parse(line);
          if (j.error) throw new Error(j.error);
          if (j.message?.content) yield j.message.content as string;
        }
        if (done) return;
      }
    },
  };
}
