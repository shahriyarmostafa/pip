import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Button, Icon, Orbit } from './ui';
import { reveal, spring } from './motion';
import type { AgentEvent } from './machine';
import type { Settings } from './store';
import type { Controller, Chat } from './useCompanion';
import { isDesktop, quitDesktop } from './desktop';

const status: Partial<Record<AgentEvent, string>> = {
  listening: 'Listening', processing: 'Thinking', streaming: 'Replying', speaking: 'Speaking',
  error: 'Something went wrong', interrupted: 'Stopped', completed: 'Done',
};

// Survives the panel stepping aside for a voice exchange.
let draft = '';

export function Conversation({ c }: { c: Controller }) {
  const [view, setView] = useState<'chat' | 'history' | 'settings'>('chat');
  const [text, setText] = useState(draft);
  draft = text;
  const [copied, setCopied] = useState<number | null>(null);
  const log = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const stick = useRef(true);
  const { activity } = c.state;
  const busy = activity === 'processing' || activity === 'streaming' || activity === 'speaking';
  const offline = activity === 'disconnected';
  const messages = c.chat.messages;

  useEffect(() => { input.current?.focus({ preventScroll: true }); }, [view]);
  useLayoutEffect(() => { if (stick.current && log.current) log.current.scrollTop = log.current.scrollHeight; });
  useLayoutEffect(() => {
    const t = input.current;
    if (!t) return;
    t.style.height = '0px';
    t.style.height = `${Math.min(108, t.scrollHeight)}px`;
  }, [text, view]);

  const submit = () => {
    if (!text.trim() || busy || offline) return;
    stick.current = true;
    c.send(text);
    setText('');
  };
  const copy = async (i: number, value: string) => {
    try { await navigator.clipboard.writeText(value); setCopied(i); setTimeout(() => setCopied(null), 1400); }
    catch { c.notify('Copy blocked', 'Select the text and copy it manually.'); }
  };
  const toggle = (v: 'history' | 'settings') => setView(view === v ? 'chat' : v);

  const activeEngineLabel = (() => {
    if (c.settings.backend !== 'skydive') return c.model ?? 'Connecting';
    const pref = c.routingPref === 'local' ? 'offline' : c.routingPref;
    if (pref === 'offline') return 'Offline · Qwen';
    if (pref === 'online') return c.isOnline ? 'Online · Helium' : 'Online · No internet';
    if (pref === 'smart') return c.isOnline ? 'Smart · Qwen + Helium' : 'Smart · Offline (Qwen)';
    return c.isOnline ? 'Auto · Helium' : 'Auto · Offline (Qwen)';
  })();

  return (
    <div className="panel">
      <header>
        <Button icon="plus" label="New conversation" onClick={() => { c.newChat(); setView('chat'); }} />
        <Button icon="history" label="History" active={view === 'history'} onClick={() => toggle('history')} />
        <span className="gap" />
        <Button icon="gear" label="Settings" active={view === 'settings'} onClick={() => toggle('settings')} />
        <Button icon="close" label="Close (Esc)" onClick={c.close} />
        {isDesktop && <Button icon="power" label="Quit Companion" onClick={quitDesktop} />}
        <div className="title">
          <strong>{c.settings.backend === 'skydive' && c.pipProfile === 'lite' ? 'Pip Lite' : 'Pip'}</strong>
          <span className={offline ? 'off' : ''}><i />{offline ? 'Model unavailable' : status[activity] ?? activeEngineLabel}</span>
        </div>
      </header>

      <AnimatePresence mode="wait" initial={false}>
        <motion.div key={view} className="body" {...reveal}>
          {view === 'settings' && (
            <SettingsView
              s={c.settings}
              set={c.setSettings}
              routingPref={c.routingPref}
              setRoutingPref={c.setRoutingPref}
              pipProfile={c.pipProfile}
              setPipProfile={c.setPipProfile}
              isOnline={c.isOnline}
              routeMode={c.routeMode}
            />
          )}
          {view === 'history' && (
            <div className="scroll">
              {c.chats.filter(x => x.messages.length).map((x: Chat) => (
                <button key={x.id} className="row" onClick={() => { c.selectChat(x.id); setView('chat'); }}>
                  <span>{x.messages[0].content}</span><small>{x.messages.length} messages</small>
                </button>
              ))}
              {!c.chats.some(x => x.messages.length) && <p className="empty">Past conversations appear here.</p>}
            </div>
          )}
          {view === 'chat' && (
            <div className="scroll" ref={log} aria-live="polite"
              onScroll={e => { const t = e.currentTarget; stick.current = t.scrollHeight - t.scrollTop - t.clientHeight < 40; }}>
              {!messages.length && (
                <div className="empty">
                  <h2>What are we working on?</h2>
                  {['Plan my study session', 'Explain binary search', 'Help me debug an idea'].map(p => (
                    <button key={p} className="suggest" disabled={busy || offline} onClick={() => c.send(p)}>{p}</button>
                  ))}
                </div>
              )}
              {messages.map((m, i) => {
                const last = i === messages.length - 1;
                return (
                  <motion.div key={`${c.chat.id}-${i}`} className={`msg ${m.role}`}
                    initial={{ opacity: 0, y: 10, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }} transition={spring.content}>
                    <div className="text">
                      {m.content || (last && busy ? <Orbit /> : <em>No reply</em>)}
                      {last && activity === 'streaming' && <span className="caret" />}
                    </div>
                    {m.role === 'assistant' && !(last && busy) && (
                      <div className="actions">
                        <Button label="Copy reply" onClick={() => copy(i, m.content)}><Icon name={copied === i ? 'check' : 'copy'} /></Button>
                        {last && <Button icon="redo" label="Regenerate" onClick={c.regenerate} />}
                      </div>
                    )}
                  </motion.div>
                );
              })}
            </div>
          )}
        </motion.div>
      </AnimatePresence>

      {view === 'chat' && c.pendingConfirm && (
        <div style={{ margin: '0 10px 8px', padding: '10px 12px', borderRadius: 14, background: 'var(--raised)', border: '1px solid var(--accent)', display: 'flex', flexDirection: 'column', gap: 6 }}>
          <strong style={{ fontSize: 12.5 }}>{c.pendingConfirm.speak || 'Confirm action'}</strong>
          {c.pendingConfirm.reasons.length > 0 && (
            <small style={{ color: 'var(--dim)' }}>{c.pendingConfirm.reasons.join(' · ')}</small>
          )}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            <button className="suggest" style={{ padding: '4px 12px', fontSize: 12 }} onClick={c.cancelConfirm}>Cancel</button>
            <button className="suggest" style={{ padding: '4px 12px', fontSize: 12, background: 'var(--accent)', color: 'var(--surface)', fontWeight: 600 }} onClick={c.allowConfirm}>Allow</button>
          </div>
        </div>
      )}

      {view === 'chat' && (
        <footer>
          <Button icon="voice" label="Voice conversation" active={c.voiceMode} onClick={c.toggleVoice} />
          <div className="field">
            <textarea ref={input} rows={1} value={text} placeholder={offline ? 'Start Ollama to chat' : 'Ask anything'}
                  aria-label="Message" onChange={e => setText(e.target.value)}
                  onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
          </div>
          <Button icon="mic" label="Microphone" active={activity === 'listening'} onClick={c.toggleMic} className="mic" />
          {busy
            ? <Button icon="stop" label="Stop" className="primary" onClick={c.stop} />
            : <Button icon="send" label="Send" className="primary" onClick={submit} />}
        </footer>
      )}
    </div>
  );
}

const PROFILE_HINTS: Record<'live' | 'lite', string> = {
  live: 'Event-driven Live Screen keeps UIA, OCR, and a delta-gated RAM frame ready for instant sight.',
  lite: 'Snapshot trick: zero background screen scanning (0% observer CPU). Captures only on demand.',
};

const MODE_HINTS: Record<'auto' | 'smart' | 'online' | 'offline', string> = {
  auto: 'Uses Helium when online; switches to local Qwen when offline or out of quota.',
  smart: 'Uses local Qwen for quick tasks and Helium for complex or visual ones.',
  online: 'Uses Antigravity Helium only. Won’t fall back to Qwen or spend paid credits.',
  offline: 'Runs strictly on local Qwen (Ollama) with zero network access.',
};

const SIDE_CAR_URL = 'http://127.0.0.1:17420';

function SettingsView({
  s, set, routingPref, setRoutingPref, pipProfile, setPipProfile, isOnline, routeMode,
}: {
  s: Settings;
  set: (p: Partial<Settings>) => void;
  routingPref: Controller['routingPref'];
  setRoutingPref: Controller['setRoutingPref'];
  pipProfile: Controller['pipProfile'];
  setPipProfile: Controller['setPipProfile'];
  isOnline: boolean;
  routeMode: Controller['routeMode'];
}) {
  const [sidecarReady, setSidecarReady] = useState(false);
  const [mics, setMics] = useState<Array<{ index: number | null; name: string }>>([]);
  const [activeMic, setActiveMic] = useState<number | null>(null);
  const [sttAvailable, setSttAvailable] = useState(true);
  const [localModels, setLocalModels] = useState<string[]>([]);
  const [activeLocal, setActiveLocal] = useState('');
  const [modelsLoading, setModelsLoading] = useState(false);
  const [brains, setBrains] = useState<Array<{
    id: string; ollama_name: string; label: string; size_label: string; desc: string;
    installed: boolean; active: boolean;
  }>>([]);
  const [brainDl, setBrainDl] = useState<{ active: boolean; id: string; stage: string; percent: number; error: string }>({
    active: false, id: '', stage: 'idle', percent: 0, error: '',
  });

  const refreshBrains = () => {
    fetch(`${SIDE_CAR_URL}/brains`, { signal: AbortSignal.timeout(4000) })
      .then(r => r.json())
      .then((d: { brains?: typeof brains; download?: typeof brainDl }) => {
        setSidecarReady(true);
        if (Array.isArray(d.brains)) setBrains(d.brains);
        if (d.download) setBrainDl(d.download);
      })
      .catch(() => {});
  };

  const refreshMics = () => {
    fetch(`${SIDE_CAR_URL}/mic/devices`, { signal: AbortSignal.timeout(4000) })
      .then(r => r.json())
      .then((d: { active?: number | null; devices?: Array<{ index: number | null; name: string }>; stt_available?: boolean }) => {
        setSidecarReady(true);
        if (Array.isArray(d.devices)) setMics(d.devices);
        setActiveMic(d.active ?? null);
        if (typeof d.stt_available === 'boolean') setSttAvailable(d.stt_available);
      })
      .catch(() => {});
  };

  const refreshModels = () => {
    setModelsLoading(true);
    fetch(`${SIDE_CAR_URL}/models`, { signal: AbortSignal.timeout(4000) })
      .then(r => r.json())
      .then((d: { active?: string; models?: string[] }) => {
        setSidecarReady(true);
        if (Array.isArray(d.models)) setLocalModels(d.models);
        if (d.active) setActiveLocal(d.active);
      })
      .catch(() => {})
      .finally(() => setModelsLoading(false));
  };

  const refreshAll = () => {
    refreshModels();
    refreshBrains();
    refreshMics();
  };

  useEffect(() => {
    if (s.backend === 'skydive') refreshAll();
  }, [s.backend]);

  useEffect(() => {
    if (s.backend !== 'skydive' || sidecarReady) return;
    const id = window.setInterval(refreshAll, 2000);
    return () => clearInterval(id);
  }, [s.backend, sidecarReady]);

  useEffect(() => {
    if (s.backend !== 'skydive' || !brainDl.active) return;
    const id = window.setInterval(() => {
      refreshBrains();
      refreshModels();
    }, 1000);
    return () => clearInterval(id);
  }, [s.backend, brainDl.active]);

  const pickMic = (rawVal: string) => {
    const idx = rawVal === '' ? null : Number(rawVal);
    setActiveMic(Number.isNaN(idx as number) ? null : idx);
    fetch(`${SIDE_CAR_URL}/mic/device`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device_index: Number.isNaN(idx as number) ? null : idx }),
    }).catch(() => {});
  };

  const installBrain = (brainId: string) => {
    setBrainDl({ active: true, id: brainId, stage: 'downloading', percent: 0, error: '' });
    fetch(`${SIDE_CAR_URL}/brains/install`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: brainId }),
    })
      .then(r => r.json())
      .then((res: { ok?: boolean; error?: string }) => {
        if (!res.ok) setBrainDl({ active: false, id: brainId, stage: 'error', percent: 0, error: res.error || 'Download failed' });
        else refreshBrains();
      })
      .catch(() => setBrainDl({ active: false, id: brainId, stage: 'error', percent: 0, error: 'Sidecar unreachable' }));
  };

  const pickLocalModel = (nextModel: string) => {
    setActiveLocal(nextModel);
    set({ model: nextModel });
    fetch(`${SIDE_CAR_URL}/model`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: nextModel }),
    })
      .then(() => refreshBrains())
      .catch(() => {});
  };

  const activePref: 'auto' | 'smart' | 'online' | 'offline' =
    routingPref === 'local' ? 'offline' : routingPref;
  const liveTag = (() => {
    if (activePref === 'offline') return 'Local Qwen';
    if (!isOnline) return 'Offline · Qwen';
    if (routeMode === 'local') return 'Online · Qwen';
    if (routeMode === 'direct') return 'Online · Direct';
    return 'Online · Helium';
  })();
  const flag = (key: 'reduced' | 'autoHide' | 'dnd' | 'speak' | 'useMic' | 'handsFree', label: string) => (
    <label className="row"><span>{label}</span>
      <input type="checkbox" role="switch" checked={s[key]} onChange={e => set({ [key]: e.target.checked })} />
    </label>
  );
  return (
    <div className="scroll">
      <label className="row"><span>Appearance</span>
        <select value={s.theme} onChange={e => set({ theme: e.target.value as Settings['theme'] })}>
          <option value="dark">Dark</option><option value="light">Light</option><option value="system">System</option>
        </select>
      </label>
      {flag('handsFree', 'Hands-free voice (always listening)')}
      {flag('dnd', 'Focus mode (hold notifications)')}
      {flag('autoHide', 'Hide when idle')}
      {flag('reduced', 'Reduce motion')}
      {flag('speak', 'Speak replies (on-device voices only)')}
      {flag('useMic', 'Use real microphone for the waveform')}
      <label className="row"><span>Model source</span>
        <select value={s.backend} onChange={e => set({ backend: e.target.value as Settings['backend'] })}>
          <option value="skydive">Skydive Agent</option><option value="ollama">Ollama Chat</option><option value="simulated">Simulated</option>
        </select>
      </label>
      {s.backend === 'skydive' && (
        <>
          <div className="seg-group">
            <div className="seg-head">
              <span>Screen mode</span>
              <small>{pipProfile === 'live' ? 'Live Screen' : 'Snapshot'}</small>
            </div>
            <div className="seg two" role="group" aria-label="Pip screen mode">
              {([
                ['live', 'Pip'],
                ['lite', 'Pip Lite'],
              ] as const).map(([val, label]) => (
                <button
                  key={val}
                  type="button"
                  aria-pressed={pipProfile === val}
                  onClick={() => setPipProfile(val)}
                >
                  {label}
                </button>
              ))}
            </div>
            <small className="hint">{PROFILE_HINTS[pipProfile]}</small>
          </div>
          <div className="seg-group">
            <div className="seg-head">
              <span>AI routing</span>
              <small>{liveTag}</small>
            </div>
            <div className="seg" role="group" aria-label="AI routing mode">
              {([
                ['auto', 'Auto'],
                ['smart', 'Smart'],
                ['online', 'Online'],
                ['offline', 'Offline'],
              ] as const).map(([val, label]) => (
                <button
                  key={val}
                  type="button"
                  aria-pressed={activePref === val}
                  onClick={() => setRoutingPref(val)}
                >
                  {label}
                </button>
              ))}
            </div>
            <small className="hint">{MODE_HINTS[activePref]}</small>
          </div>
        </>
      )}
      {(s.backend === 'ollama' || s.backend === 'skydive') && <>
        <label className="row"><span>Address</span><input value={s.url} onChange={e => set({ url: e.target.value })} /></label>
        {s.backend === 'skydive' && (
          <>
            <label className="row">
              <span>Microphone</span>
              <span style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                <select
                  value={activeMic === null ? '' : String(activeMic)}
                  onChange={e => pickMic(e.target.value)}
                >
                  {(mics.length > 0 ? mics : [{ index: null, name: 'System Default' }]).map(d => (
                    <option key={d.index === null ? 'default' : String(d.index)} value={d.index === null ? '' : String(d.index)}>
                      {d.name}
                    </option>
                  ))}
                </select>
                <button type="button" onClick={refreshMics} title="Refresh microphones">↻</button>
              </span>
            </label>
            {sidecarReady && !sttAvailable && (
              <small className="hint">Voice STT backend unavailable in this build — check sidecar.log.</small>
            )}
          </>
        )}
        {s.backend === 'skydive' && localModels.length > 0 ? (
          <label className="row">
            <span>Local model</span>
            <span style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <select value={activeLocal || s.model || localModels[0]} onChange={e => pickLocalModel(e.target.value)}>
                {localModels.map(m => <option key={m} value={m}>{m}</option>)}
              </select>
              <button type="button" onClick={refreshAll} disabled={modelsLoading} title="Refresh installed Ollama models">↻</button>
            </span>
          </label>
        ) : (
          <>
            <label className="row">
              <span>{s.backend === 'skydive' ? 'Local model' : 'Model'}</span>
              <span style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                <input
                  value={s.model}
                  placeholder={s.backend === 'skydive' ? 'No Ollama models found' : 'Auto-detect Ollama model'}
                  onChange={e => set({ model: e.target.value })}
                />
                {s.backend === 'skydive' && (
                  <button type="button" onClick={refreshAll} disabled={modelsLoading} title="Refresh installed Ollama models">↻</button>
                )}
              </span>
            </label>
            {s.backend === 'skydive' && (
              <small className="hint">Start Ollama &amp; run <code>ollama pull qwen2.5:3b</code>, then click ↻.</small>
            )}
          </>
        )}
        {s.backend === 'skydive' && (
          <div className="seg-group" style={{ marginTop: 6 }}>
            <div className="seg-head">
              <span>Optional Pip Brains</span>
              <small>v1 / v2 / v3</small>
            </div>
            {brains.length === 0 ? (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  padding: '6px 8px',
                  borderRadius: 8,
                  background: 'var(--raised)',
                  border: '1px solid var(--line)',
                }}
              >
                <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                  {sidecarReady ? 'No Pip Brains metadata loaded.' : 'Starting Pip engine…'}
                </span>
                <button type="button" onClick={refreshAll} style={{ fontSize: 11, padding: '3px 8px' }}>Retry</button>
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {brains.map(b => {
                  const isDl = brainDl.active && brainDl.id === b.id;
                  const isErr = !brainDl.active && brainDl.stage === 'error' && brainDl.id === b.id;
                  return (
                    <div
                      key={b.id}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        padding: '6px 8px',
                        borderRadius: 8,
                        background: 'var(--raised)',
                        border: '1px solid var(--line)',
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: 12, fontWeight: 600 }}>
                          {b.label} <span style={{ color: 'var(--dim)', fontWeight: 400 }}>· {b.size_label}</span>
                        </div>
                        <div style={{ fontSize: 11, color: isErr ? '#f87171' : 'var(--dim)' }}>
                          {isDl
                            ? (brainDl.stage === 'installing' ? 'Installing in Ollama…' : `Downloading ${brainDl.percent}%…`)
                            : isErr
                              ? brainDl.error
                              : b.desc}
                        </div>
                      </div>
                      {b.installed ? (
                        b.active
                          ? <span style={{ fontSize: 11, color: 'var(--accent)', fontWeight: 600 }}>Active</span>
                          : <button type="button" onClick={() => pickLocalModel(b.ollama_name)} style={{ fontSize: 11, padding: '3px 8px' }}>Use</button>
                      ) : (
                        <button
                          type="button"
                          disabled={brainDl.active}
                          onClick={() => installBrain(b.id)}
                          style={{ fontSize: 11, padding: '3px 8px', whiteSpace: 'nowrap' }}
                        >
                          {isDl ? `${brainDl.percent}%` : 'Download'}
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
            <small className="hint">Optional — skip if you prefer your own Ollama model.</small>
          </div>
        )}
      </>}
      <p className="hint">Ctrl or ⌘ + Shift + Space opens the panel. Ctrl or ⌘ + Shift + M starts listening.</p>
    </div>
  );
}
