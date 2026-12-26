// Connects the state machine, the model backend, audio and timers.
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { initial, reduce, type AgentEvent, type AmbientBehavior, type Emotion, type Reaction } from './machine';
import { ollama, simulated, skydive, type ChatTurn, type ConfirmPrompt, type PipProfile, type RouteMode, type RouteStatus, type RoutingPref } from './backend';
import { audio } from './audio';
import { TIMING } from './personality';
import { defaults, useStored, type Settings } from './store';
import { pushNativeCaption } from './desktop';
import type { CaptionState } from './CaptionOverlay';

export interface Chat { id: number; messages: ChatTurn[] }
let noteId = 0;
const VOICE_URL = 'http://127.0.0.1:17420';

export function useCompanion() {
  const [state, dispatch] = useReducer(reduce, initial);
  const [settings, setAll] = useStored<Settings>('companion.settings.v7', (() => {
    try {
      const legacy = localStorage.getItem('companion.settings.v6') || localStorage.getItem('companion.settings.v5') || localStorage.getItem('companion.settings.v4') || localStorage.getItem('companion.settings.v3') || localStorage.getItem('companion.settings.v2') || localStorage.getItem('companion.settings');
      if (!legacy) return defaults;
      const p = JSON.parse(legacy) as Partial<Settings>;
      return {
        ...defaults,
        theme: p.theme ?? defaults.theme,
        reduced: p.reduced ?? defaults.reduced,
        autoHide: p.autoHide ?? defaults.autoHide,
        dnd: p.dnd ?? defaults.dnd,
        sleepAfter: p.sleepAfter ?? defaults.sleepAfter,
        url: p.url ?? defaults.url,
        model: defaults.model,
        backend: 'skydive',
        speak: false,
        handsFree: true,
      };
    } catch { return defaults; }
  })());
  const setSettings = useCallback((p: Partial<Settings>) => setAll(s => ({ ...s, ...p })), [setAll]);
  const [chats, setChats] = useStored<Chat[]>('companion.chats', [{ id: 1, messages: [] }]);
  const [chatId, setChatId] = useState(() => chats[0]?.id ?? 1);
  const chat = chats.find(c => c.id === chatId) ?? chats[0] ?? { id: chatId, messages: [] };
  const [model, setModel] = useState<string | null>(null);
  const [routeMode, setRouteMode] = useState<RouteMode>('antigravity');
  const [routingPref, setRoutingPrefState] = useState<RoutingPref>('auto');
  const [pipProfile, setPipProfileState] = useState<PipProfile>('live');
  const [liveScreenActive, setLiveScreenActive] = useState(true);
  const [routeNote, setRouteNote] = useState('');
  const [isOnline, setIsOnline] = useState(true);
  const [voiceMode, setVoiceMode] = useState(false);
  const [pendingConfirm, setPendingConfirm] = useState<ConfirmPrompt | null>(null);
  const [caption, setCaption] = useState<CaptionState>({ text: '', heard: '', streaming: false, visible: false });
  const captionHideTimer = useRef(0);
  const autoSeqRef = useRef(-1);
  const autoResumeTimer = useRef(0);
  const cancelHoldUntilRef = useRef(0);
  const autoOpenedConfirmRef = useRef(false);
  const [reaction, setReaction] = useState<{ kind: Reaction; n: number } | null>(null);
  const react = useCallback((kind: Reaction) => setReaction(r => ({ kind, n: (r?.n ?? 0) + 1 })), []);
  const setEmotion = useCallback((emotion: Emotion) => dispatch({ type: 'emotion', emotion }), []);
  const triggerAmbient = useCallback((ambient: AmbientBehavior) => dispatch({ type: 'ambient', ambient }), []);
  const abort = useRef<AbortController | null>(null);
  const timers = useRef<number[]>([]);
  const voicePoll = useRef(0);
  const voiceSession = useRef(0);
  const sidecarRecording = useRef(false);
  const live = useRef({ state, voiceMode, settings, routeMode, routingPref });
  live.current = { state, voiceMode, settings, routeMode, routingPref };

  const badgeMeta = (mode: RouteMode, pref: RoutingPref = live.current.routingPref): { badge: string; badgeTone: string } => {
    if (mode === 'direct') return { badge: 'Direct', badgeTone: 'direct' };
    if (mode === 'local') return { badge: pref === 'smart' ? 'Smart · Qwen' : 'Local Qwen', badgeTone: 'local' };
    if (mode === 'offline') return { badge: 'Offline · Qwen', badgeTone: 'offline' };
    if (pref === 'smart') return { badge: 'Smart · Helium', badgeTone: 'agy' };
    if (pref === 'online') return { badge: 'Online · Helium', badgeTone: 'agy' };
    return { badge: 'Helium', badgeTone: 'agy' };
  };

  const showCaption = useCallback((next: { text: string; heard?: string; streaming?: boolean; autoHideMs?: number; badge?: string; badgeTone?: string }) => {
    clearTimeout(captionHideTimer.current);
    const meta = badgeMeta(live.current.routeMode, live.current.routingPref);
    setCaption(prev => ({
      text: next.text,
      heard: next.heard ?? prev.heard,
      streaming: !!next.streaming,
      visible: true,
      badge: next.badge ?? meta.badge,
      badgeTone: next.badgeTone ?? meta.badgeTone,
    }));
    if (next.autoHideMs && next.autoHideMs > 0) {
      captionHideTimer.current = window.setTimeout(() => {
        setCaption(prev => ({ ...prev, streaming: false, visible: false }));
      }, next.autoHideMs);
    }
  }, []);

  const hideCaption = useCallback(() => {
    clearTimeout(captionHideTimer.current);
    setCaption(prev => ({ ...prev, streaming: false, visible: false }));
  }, []);

  useEffect(() => {
    pushNativeCaption(caption);
  }, [caption]);

  const scheduleAutoResume = useCallback((delayMs = 260) => {
    clearTimeout(autoResumeTimer.current);
    if (!live.current.settings.handsFree || live.current.settings.backend !== 'skydive') return;
    autoResumeTimer.current = window.setTimeout(() => {
      if (live.current.settings.handsFree && live.current.settings.backend === 'skydive') {
        fetch(`${VOICE_URL}/mic/auto/resume`, { method: 'POST' }).catch(() => {});
      }
    }, delayMs);
  }, []);

  const handleConfirmChange = useCallback((prompt: ConfirmPrompt | null) => {
    setPendingConfirm(prompt);
    // Only open the panel automatically when the user must click or say Allow / Cancel on a risky action.
    if (prompt && !live.current.state.open) {
      autoOpenedConfirmRef.current = true;
      dispatch({ type: 'open', open: true });
    } else if (!prompt && autoOpenedConfirmRef.current) {
      autoOpenedConfirmRef.current = false;
      dispatch({ type: 'open', open: false });
    }
  }, []);

  const handleRouteChange = useCallback((info: RouteStatus) => {
    if (info.routingPref) {
      setRoutingPrefState(info.routingPref);
      live.current.routingPref = info.routingPref;
    }
    if (info.routeMode) {
      setRouteMode(info.routeMode);
      live.current.routeMode = info.routeMode;
      const meta = badgeMeta(info.routeMode, info.routingPref ?? live.current.routingPref);
      setCaption(prev => prev.visible ? { ...prev, badge: meta.badge, badgeTone: meta.badgeTone } : prev);
    }
    if (info.routeNote !== undefined) setRouteNote(info.routeNote);
    if (info.pipProfile === 'live' || info.pipProfile === 'lite') {
      setPipProfileState(info.pipProfile);
    }
    if (info.liveScreenActive !== undefined) setLiveScreenActive(info.liveScreenActive);
    if (info.online !== undefined) setIsOnline(info.online);
  }, []);

  const setPipProfile = useCallback((profile: PipProfile) => {
    setPipProfileState(profile);
    fetch(`${VOICE_URL}/profile`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ profile }),
    })
      .then(r => r.json())
      .then((j: { ok?: boolean; pip_profile?: PipProfile; live_screen_active?: boolean }) => {
        if (!j.ok) return;
        handleRouteChange({ pipProfile: j.pip_profile, liveScreenActive: j.live_screen_active });
      })
      .catch(() => {});
  }, [handleRouteChange]);

  const setRoutingPref = useCallback((pref: RoutingPref) => {
    setRoutingPrefState(pref);
    live.current.routingPref = pref;
    fetch(`${VOICE_URL}/mode`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: pref }),
    })
      .then(r => r.json())
      .then((j: { ok?: boolean; route_mode?: RouteMode; routing_pref?: RoutingPref; route_note?: string; online?: boolean; model?: string }) => {
        if (!j.ok) return;
        handleRouteChange({ routeMode: j.route_mode, routingPref: j.routing_pref, routeNote: j.route_note, online: j.online });
        if (j.model) setModel(`Skydive · ${j.model}`);
      })
      .catch(() => {});
  }, [handleRouteChange]);

  const backend = useMemo(() => {
    if (settings.backend === 'skydive') return skydive(VOICE_URL, settings.url, settings.model, handleConfirmChange, handleRouteChange);
    if (settings.backend === 'ollama') return ollama(settings.url, settings.model);
    return simulated;
  }, [settings.backend, settings.url, settings.model, handleConfirmChange, handleRouteChange]);

  const allowConfirm = useCallback(() => {
    setPendingConfirm(null);
    if (autoOpenedConfirmRef.current) {
      autoOpenedConfirmRef.current = false;
      dispatch({ type: 'open', open: false });
    }
    fetch(`${VOICE_URL}/agent/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ allow: true }),
    }).catch(() => {});
  }, []);

  const cancelConfirm = useCallback(() => {
    setPendingConfirm(null);
    if (autoOpenedConfirmRef.current) {
      autoOpenedConfirmRef.current = false;
      dispatch({ type: 'open', open: false });
    }
    fetch(`${VOICE_URL}/agent/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ allow: false }),
    }).catch(() => {});
  }, []);

  // Timers outlive renders, so they call through this ref to see the current chat.
  const api = useRef({ listen: () => {}, finishListening: () => {} });
  const later = (fn: () => void, ms: number) => { timers.current.push(window.setTimeout(fn, ms)); };

  const emit = useCallback((event: AgentEvent) => {
    audio.set(event === 'listening' ? 'voiceIn' : event === 'speaking' ? 'voiceOut' : 'off');
    dispatch({ type: 'event', event });
  }, []);

  /** Cancels whatever is in flight so a new action never collides with an old timer. */
  const interrupt = useCallback((opts?: { userCancel?: boolean }) => {
    voiceSession.current++;
    clearInterval(voicePoll.current);
    voicePoll.current = 0;
    if (sidecarRecording.current) {
      sidecarRecording.current = false;
      fetch(`${VOICE_URL}/mic/cancel`, { method: 'POST' }).catch(() => {});
    }
    if (opts?.userCancel) {
      cancelHoldUntilRef.current = performance.now() + 3500;
      clearTimeout(autoResumeTimer.current);
      fetch(`${VOICE_URL}/mic/auto/cancel`, { method: 'POST' }).catch(() => {});
      fetch(`${VOICE_URL}/agent/stop`, { method: 'POST' }).catch(() => {});
    }
    fetch(`${VOICE_URL}/tts/stop`, { method: 'POST' }).catch(() => {});
    abort.current?.abort();
    abort.current = null;
    timers.current.forEach(clearTimeout);
    timers.current = [];
    window.speechSynthesis?.cancel();
    audio.set('off');
    audio.setExternalLevel(null);
  }, []);

  const settle = (event: AgentEvent, ms: number) => { emit(event); later(() => emit('idle'), ms); };

  const notify = useCallback((title: string, body: string) => {
    dispatch({ type: 'notify', note: { id: ++noteId, title, body } });
  }, []);

  const listen = () => {
    cancelHoldUntilRef.current = 0;
    interrupt();
    const mySession = voiceSession.current;
    if (live.current.settings.backend === 'skydive') {
      dispatch({ type: 'open', open: false });
    }
    emit('listening');
    react('curious');

    // Try real local faster-whisper voice sidecar first (with auto silence stop + live RMS).
    fetch(`${VOICE_URL}/mic/start`, { method: 'POST', signal: AbortSignal.timeout(4000) })
      .then(async (r) => {
        if (!r.ok || mySession !== voiceSession.current) throw new Error('sidecar unavailable');
        sidecarRecording.current = true;
        let sawTranscribing = false;
        voicePoll.current = window.setInterval(async () => {
          if (mySession !== voiceSession.current) { clearInterval(voicePoll.current); return; }
          try {
            const sr = await fetch(`${VOICE_URL}/mic/status`);
            if (!sr.ok || mySession !== voiceSession.current) return;
            const st = await sr.json() as {
              recording: boolean; transcribing: boolean; done: boolean; level: number; text: string; error: string;
            };
            if (st.recording) {
              audio.setExternalLevel(st.level);
            }
            if (st.transcribing && !sawTranscribing) {
              sawTranscribing = true;
              sidecarRecording.current = false;
              audio.setExternalLevel(null);
              emit('processing');
            }
            if (st.done) {
              clearInterval(voicePoll.current);
              voicePoll.current = 0;
              sidecarRecording.current = false;
              audio.setExternalLevel(null);
              const spoken = (st.text || '').trim();
              if (spoken) {
                dispatch({ type: 'open', open: false });
                if (live.current.settings.backend === 'skydive') {
                  showCaption({ text: '', heard: spoken, streaming: true });
                }
                send(spoken, { voice: true });
              } else {
                emit('idle');
                setVoiceMode(false);
                if (st.error) notify('Microphone issue', st.error);
                else notify("Didn't catch that", 'Try speaking a bit louder or closer to the mic.');
              }
            }
          } catch { /* ignore transient poll failure */ }
        }, 40);
      })
      .catch(() => {
        if (mySession !== voiceSession.current) return;
        // Fallback when running standalone HTML demo without the Python voice sidecar.
        if (settings.useMic) audio.startMic();
        later(() => api.current.finishListening(), 4200);
      });
  };

  const finishListening = () => {
    if (sidecarRecording.current) {
      const mySession = voiceSession.current;
      clearInterval(voicePoll.current);
      voicePoll.current = 0;
      sidecarRecording.current = false;
      audio.setExternalLevel(null);
      emit('processing');
      fetch(`${VOICE_URL}/mic/stop`, { method: 'POST' })
        .then(r => r.json())
        .then((res: { text?: string; error?: string }) => {
          if (mySession !== voiceSession.current) return;
          const spoken = (res.text || '').trim();
          if (spoken) {
            dispatch({ type: 'open', open: false });
            if (live.current.settings.backend === 'skydive') {
              showCaption({ text: '', heard: spoken, streaming: true });
            }
            send(spoken, { voice: true });
          } else {
            emit('idle');
            setVoiceMode(false);
            notify("Didn't catch that", res.error || 'Try speaking a bit louder.');
          }
        })
        .catch(() => {
          if (mySession !== voiceSession.current) return;
          emit('idle');
          setVoiceMode(false);
        });
      return;
    }
    interrupt();
    if (live.current.settings.backend === 'simulated') { send('What should I focus on today?'); return; }
    emit('idle');
    setVoiceMode(false);
    notify('Voice sidecar offline', 'Run D:\\companion-island\\run.bat to enable local speech.');
  };

  const speak = (text: string) => {
    const mySession = voiceSession.current;
    emit('speaking');
    const ms = Math.min(12000, 1200 + text.length * 55);
    const done = () => {
      if (mySession !== voiceSession.current) return;
      interrupt();
      if (live.current.voiceMode) api.current.listen(); else settle('completed', 1300);
    };
    const fallbackBrowserTTS = () => {
      if (mySession !== voiceSession.current) return;
      const voice = live.current.settings.speak && window.speechSynthesis?.getVoices().find(v => v.localService && v.lang.startsWith('en'));
      if (voice) {
        const u = new SpeechSynthesisUtterance(text);
        u.voice = voice;
        let ended = false;
        u.onend = () => { if (!ended && live.current.state.activity === 'speaking') { ended = true; done(); } };
        speechSynthesis.speak(u);
        later(done, ms * 3);
      } else later(done, ms);
    };

    if (!live.current.settings.speak) { later(done, ms); return; }

    fetch(`${VOICE_URL}/tts/speak`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
      signal: AbortSignal.timeout(1500),
    })
      .then((r) => {
        if (!r.ok || mySession !== voiceSession.current) throw new Error('tts offline');
        let startedSpeaking = false;
        const startedAt = performance.now();
        voicePoll.current = window.setInterval(async () => {
          if (mySession !== voiceSession.current) { clearInterval(voicePoll.current); return; }
          try {
            const sr = await fetch(`${VOICE_URL}/tts/status`);
            if (!sr.ok) return;
            const st = await sr.json() as { speaking: boolean };
            if (st.speaking) startedSpeaking = true;
            if ((startedSpeaking && !st.speaking) || (!startedSpeaking && performance.now() - startedAt > 2000)) {
              clearInterval(voicePoll.current);
              voicePoll.current = 0;
              done();
            }
          } catch {
            clearInterval(voicePoll.current);
            voicePoll.current = 0;
            done();
          }
        }, 140);
        later(done, ms * 3);
      })
      .catch(fallbackBrowserTTS);
  };

  const run = async (target: number, history: ChatTurn[], opts?: { voice?: boolean }) => {
    interrupt();
    const ctl = new AbortController();
    abort.current = ctl;
    const write = (content: string) => setChats(all => {
      const next: Chat = { id: target, messages: [...history, { role: 'assistant', content }] };
      return all.some(c => c.id === target) ? all.map(c => c.id === target ? next : c) : [next, ...all];
    });
    write('');
    emit('processing');
    // For full Skydive desktop tasks, never pop open the big chat box — stream pure transparent text on the right side!
    const isSkydive = live.current.settings.backend === 'skydive';
    const isVoice = Boolean(opts?.voice);
    const lastHeard = [...history].reverse().find(m => m.role === 'user')?.content?.trim() || '';
    const useCaption = isSkydive && (isVoice || !live.current.state.open);
    let reply = '';
    if (useCaption) showCaption({ text: '', heard: lastHeard, streaming: true });
    try {
      for await (const token of backend.stream(history, ctl.signal)) {
        if (ctl.signal.aborted) return;
        if (!reply) emit('streaming');
        reply += token;
        write(reply);
        if (isSkydive && (isVoice || !live.current.state.open)) {
          showCaption({ text: reply, heard: lastHeard, streaming: true });
        }
      }
      react('happy');
      if (live.current.settings.speak) speak(reply);
      else {
        if (isSkydive && (isVoice || !live.current.state.open)) {
          showCaption({ text: reply, heard: lastHeard, streaming: false, autoHideMs: 8500 });
        }
        settle('completed', 1100);
      }
    } catch (e) {
      if (ctl.signal.aborted) return;
      react('confused');
      if (isSkydive && (isVoice || !live.current.state.open)) {
        showCaption({ text: 'Connection issue — check Ollama or the sidecar.', heard: lastHeard, streaming: false, autoHideMs: 6500 });
      }
      if (e instanceof TypeError) emit('disconnected'); else settle('error', 4000);
    } finally {
      scheduleAutoResume(280);
    }
  };

  const send = (text: string, opts?: { voice?: boolean }) => {
    cancelHoldUntilRef.current = 0;
    react('nod');
    run(chat.id, [...chat.messages.filter(m => m.content), { role: 'user', content: text.trim() }], opts);
  };
  const regenerate = () => {
    const end = chat.messages.map(m => m.role).lastIndexOf('user');
    if (end >= 0) run(chat.id, chat.messages.slice(0, end + 1));
  };
  const stop = () => {
    const wasSkydive = live.current.settings.backend === 'skydive';
    interrupt({ userCancel: true });
    setPendingConfirm(null);
    setVoiceMode(false);
    react('surprised');
    if (wasSkydive) {
      const msg = "Stopped — you're back in control.";
      if (!live.current.state.open) showCaption({ text: msg, heard: '', streaming: false, autoHideMs: 5000 });
      setChats(all => {
        const cur = all.find(c => c.id === chat.id);
        if (!cur) return all;
        const next: Chat = { ...cur, messages: [...cur.messages.filter(m => m.content), { role: 'assistant', content: msg }] };
        return all.map(c => c.id === chat.id ? next : c);
      });
    }
    settle('interrupted', 1100);
    scheduleAutoResume(3500);
  };
  const takeOver = stop;
  const toggleHandsFree = useCallback(() => {
    setSettings({ handsFree: !live.current.settings.handsFree });
  }, [setSettings]);
  const toggleMic = () => state.activity === 'listening' ? finishListening() : listen();
  const toggleVoice = () => {
    if (voiceMode) { setVoiceMode(false); interrupt({ userCancel: true }); emit('idle'); scheduleAutoResume(3500); }
    else { setVoiceMode(true); listen(); }
  };

  const endVoice = () => { interrupt({ userCancel: true }); setVoiceMode(false); react('nod'); emit('idle'); scheduleAutoResume(3500); };
  /** Talking over the assistant: drop what it was doing and listen. */
  const bargeIn = () => { listen(); react('surprised'); };

  const open = () => { dispatch({ type: 'open', open: true }); react('wiggle'); };
  const close = () => {
    if (state.activity === 'listening' || voiceMode) { interrupt({ userCancel: true }); emit('idle'); setVoiceMode(false); scheduleAutoResume(3500); }
    dispatch({ type: 'open', open: false });
  };
  const newChat = () => {
    interrupt(); emit('idle');
    const id = Date.now();
    setChats(all => [{ id, messages: [] }, ...all.filter(c => c.messages.length)].slice(0, 20));
    setChatId(id);
  };
  const selectChat = (id: number) => { interrupt(); emit('idle'); setChatId(id); };

  api.current = { listen, finishListening };

  const sendLatest = useRef(send);
  sendLatest.current = send;

  // Always-on hands-free voice loop: persistent local WebSocket with HTTP fallback.
  useEffect(() => {
    if (!settings.handsFree || settings.backend !== 'skydive') {
      fetch(`${VOICE_URL}/mic/auto/stop`, { method: 'POST' }).catch(() => {});
      return;
    }
    let alive = true;
    let sawHearing = false;
    let sawTrans = false;
    let lastPartial = '';
    let lastAutoStartAt = performance.now();
    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    fetch(`${VOICE_URL}/mic/auto/start`, { method: 'POST', signal: AbortSignal.timeout(4000) }).catch(() => {});

    const applyMicStatus = (st: {
      enabled: boolean; paused: boolean; hearing: boolean; transcribing: boolean;
      seq: number; text: string; partial?: string; level: number; error: string;
    }) => {
      if (!alive) return;
      if (autoSeqRef.current < 0) autoSeqRef.current = st.seq;
      if (st.seq < autoSeqRef.current) autoSeqRef.current = st.seq;
      if (!st.enabled && !st.error && performance.now() - lastAutoStartAt > 1500) {
        lastAutoStartAt = performance.now();
        fetch(`${VOICE_URL}/mic/auto/start`, { method: 'POST' }).catch(() => {});
      }
      if (st.hearing && !st.paused) {
        if (performance.now() < cancelHoldUntilRef.current) return;
        sawHearing = true;
        audio.setExternalLevel(st.level);
        if (live.current.state.open) {
          dispatch({ type: 'open', open: false });
        }
        const act = live.current.state.activity;
        if (act === 'idle' || act === 'completed' || act === 'interrupted') {
          emit('listening');
          react('curious');
        }
        if (st.partial && st.partial !== lastPartial) {
          lastPartial = st.partial;
          showCaption({ text: '', heard: st.partial, streaming: true });
        }
      } else if (st.transcribing && !sawTrans) {
        sawTrans = true;
        sawHearing = false;
        audio.setExternalLevel(null);
        emit('processing');
      } else if (!st.hearing && !st.transcribing && (sawHearing || sawTrans)) {
        const hadPartial = Boolean(lastPartial);
        sawHearing = false;
        sawTrans = false;
        lastPartial = '';
        audio.setExternalLevel(null);
        if (live.current.state.activity === 'listening') {
          if (hadPartial) hideCaption();
          emit('idle');
        }
      }
      if (st.seq > autoSeqRef.current && st.text) {
        autoSeqRef.current = st.seq;
        sawHearing = false;
        sawTrans = false;
        lastPartial = '';
        audio.setExternalLevel(null);
        fetch(`${VOICE_URL}/mic/auto/pause`, { method: 'POST' }).catch(() => {});
        dispatch({ type: 'open', open: false });
        showCaption({ text: '', heard: st.text, streaming: true });
        sendLatest.current(st.text, { voice: true });
      }
    };

    const connectWs = () => {
      if (!alive) return;
      try {
        const wsUrl = VOICE_URL.replace(/^http/i, 'ws') + '/ws';
        ws = new WebSocket(wsUrl);
        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(String(ev.data)) as { type?: string; data?: any };
            if (msg.type === 'mic_auto' && msg.data) {
              applyMicStatus(msg.data);
            } else if (msg.type === 'guide' && msg.data?.message) {
              showCaption({ text: String(msg.data.message), heard: '', streaming: false });
            }
          } catch { /* ignore malformed frame */ }
        };
        ws.onclose = () => {
          ws = null;
          if (!alive) return;
          reconnectTimer = window.setTimeout(connectWs, 600);
        };
        ws.onerror = () => {
          try { ws?.close(); } catch { /* ignore */ }
        };
      } catch {
        if (alive) reconnectTimer = window.setTimeout(connectWs, 600);
      }
    };
    connectWs();

    const fallbackPollId = window.setInterval(async () => {
      if (!alive || (ws && ws.readyState === WebSocket.OPEN)) return;
      try {
        const r = await fetch(`${VOICE_URL}/mic/auto/status`);
        if (!r.ok || !alive) return;
        applyMicStatus(await r.json());
      } catch { /* sidecar restarting */ }
    }, 250);

    return () => {
      alive = false;
      clearInterval(fallbackPollId);
      if (reconnectTimer !== null) clearTimeout(reconnectTimer);
      try { ws?.close(); } catch { /* ignore */ }
      clearTimeout(autoResumeTimer.current);
      audio.setExternalLevel(null);
    };
  }, [settings.handsFree, settings.backend, emit, react, showCaption]);

  // Model health. Only meaningful for Ollama; never interrupts a reply in progress.
  useEffect(() => {
    let alive = true;
    const check = async () => {
      const name = await backend.health();
      if (!alive) return;
      setModel(name);
      const a = live.current.state.activity;
      if (!name && a === 'idle') emit('disconnected');
      if (name && a === 'disconnected') { emit('idle'); react('wake'); }
    };
    check();
    const id = setInterval(check, 5000);
    return () => { alive = false; clearInterval(id); };
  }, [backend, emit, react]);

  useEffect(() => dispatch({ type: 'dnd', dnd: settings.dnd }), [settings.dnd]);
  useEffect(() => () => {
    clearTimeout(captionHideTimer.current);
    clearTimeout(autoResumeTimer.current);
    interrupt();
  }, [interrupt]);

  useEffect(() => {
    if (!state.note) return;
    react('surprised');
    const id = setTimeout(() => dispatch({ type: 'dismiss' }), 5200);
    return () => clearTimeout(id);
  }, [state.note?.id, react]);

  // Gradual sleep progression: awake -> relaxed (45%) -> sleepy (72%) -> sleeping (100%).
  useEffect(() => {
    if (state.activity !== 'idle' || state.open || state.hover || state.note || state.asleep) return;
    const totalMs = Math.max(1000, settings.sleepAfter * 1000);
    const tRelax = window.setTimeout(() => dispatch({ type: 'emotion', emotion: 'relaxed' }), totalMs * TIMING.relaxRatio);
    const tSleepy = window.setTimeout(() => dispatch({ type: 'emotion', emotion: 'sleepy' }), totalMs * TIMING.sleepyRatio);
    const tSleep = window.setTimeout(() => dispatch({ type: 'sleep', asleep: true }), totalMs);
    return () => { clearTimeout(tRelax); clearTimeout(tSleepy); clearTimeout(tSleep); };
  }, [state.activity, state.open, state.hover, state.note, state.asleep, settings.sleepAfter]);

  const wasAsleep = useRef(false);
  useEffect(() => {
    if (wasAsleep.current && !state.asleep) react('wake');
    wasAsleep.current = state.asleep;
  }, [state.asleep, react]);

  return {
    state, dispatch, settings, setSettings, chats, chat, model, routeMode, routingPref, pipProfile, liveScreenActive, routeNote, isOnline, setRoutingPref, setPipProfile, voiceMode, pendingConfirm, caption, hideCaption, allowConfirm, cancelConfirm,
    reaction, react, setEmotion, triggerAmbient,
    emit, interrupt, endVoice, bargeIn, notify, send, regenerate, stop, takeOver, listen, toggleMic, toggleVoice, toggleHandsFree, open, close, newChat, selectChat,
  };
}
export type Controller = ReturnType<typeof useCompanion>;
