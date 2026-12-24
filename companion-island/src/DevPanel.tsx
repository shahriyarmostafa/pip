// Preview panel. Present in dev and demo builds, stripped from production.
import { useEffect, useRef, useState } from 'react';
import type { AvatarArt } from './Avatar';
import type { AgentEvent, AmbientBehavior, Emotion, Mood, Reaction } from './machine';
import { islandMode } from './machine';
import type { Controller } from './useCompanion';

const events: AgentEvent[] = ['idle', 'listening', 'processing', 'streaming', 'speaking', 'completed', 'interrupted', 'disconnected', 'error'];
const emotions: Emotion[] = ['neutral', 'curious', 'happy', 'focused', 'surprised', 'confused', 'relaxed', 'sleepy'];
const ambients: AmbientBehavior[] = ['breathing', 'looking', 'peeking', 'stretching', 'sleeping'];
const reactions: Reaction[] = ['happy', 'curious', 'confused', 'surprised', 'wake', 'nod', 'wiggle'];
const slots: (Mood | 'blink')[] = ['idle', 'listening', 'thinking', 'acting', 'confirm', 'done', 'blocked', 'sleep', 'blink'];

export function DevPanel({ c, art, setArt }: { c: Controller; art: AvatarArt; setArt: (a: AvatarArt) => void }) {
  const [shown, setShown] = useState(() => location.hash === '#dev');
  const stressTimer = useRef(0);
  const interruptTimer = useRef(0);
  const [stressing, setStressing] = useState(false);
  const fire = useRef(c);
  fire.current = c;

  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      const combo = (e.ctrlKey || e.metaKey) && e.shiftKey && e.code === 'KeyD';
      if (combo || (e.key === '`' && !(e.target as HTMLElement).matches('input,textarea'))) { e.preventDefault(); setShown(s => !s); }
    };
    addEventListener('keydown', k);
    return () => {
      removeEventListener('keydown', k);
      clearInterval(stressTimer.current);
      clearTimeout(interruptTimer.current);
    };
  }, []);

  // Forces one state and holds it, cancelling any running simulation first.
  const force = (event: AgentEvent) => {
    c.interrupt();
    c.dispatch({ type: 'dismiss' });
    c.emit(event);
  };

  const previewAmbient = (a: AmbientBehavior) => {
    if (a === 'sleeping') {
      force('idle');
      c.dispatch({ type: 'open', open: false });
      c.dispatch({ type: 'hover', hover: false });
      c.dispatch({ type: 'sleep', asleep: true });
      return;
    }
    force('idle');
    c.dispatch({ type: 'open', open: false });
    c.dispatch({ type: 'hover', hover: false });
    c.dispatch({ type: 'sleep', asleep: false });
    c.triggerAmbient(a);
  };

  // Tests mid-stretch interruption directly into listening with zero snap/reset.
  const testInterrupt = () => {
    clearTimeout(interruptTimer.current);
    previewAmbient('stretching');
    interruptTimer.current = window.setTimeout(() => {
      fire.current.listen();
    }, 320);
  };

  const stress = () => {
    let n = 0;
    setStressing(true);
    clearInterval(stressTimer.current);
    stressTimer.current = window.setInterval(() => {
      const x = fire.current, pick = Math.random();
      if (pick < 0.45) { x.interrupt(); x.emit(events[Math.floor(Math.random() * events.length)]); }
      else if (pick < 0.6) x.setEmotion(emotions[Math.floor(Math.random() * emotions.length)]);
      else if (pick < 0.72) x.triggerAmbient(ambients[Math.floor(Math.random() * ambients.length)]);
      else if (pick < 0.85) x.dispatch({ type: 'open', open: Math.random() < 0.5 });
      else x.notify('Stress test', 'Interrupting mid-animation');
      if (++n >= 45) {
        clearInterval(stressTimer.current);
        x.interrupt(); x.emit('idle');
        x.dispatch({ type: 'open', open: false }); x.dispatch({ type: 'hover', hover: false }); x.dispatch({ type: 'dismiss' });
        setStressing(false);
      }
    }, 90);
  };

  const load = (slot: Mood | 'blink', file?: File) => {
    if (!file) return;
    const r = new FileReader();
    r.onload = () => setArt({ ...art, [slot]: r.result as string });
    r.readAsDataURL(file);
  };

  if (!shown) return null;

  return (
    <aside className="dev" data-hit>
      <div className="dev-head"><strong>Preview controls</strong><button onClick={() => setShown(false)}>Hide</button></div>
      <p>
        Island: <code>{islandMode(c.state)}</code><br />
        Activity: <code>{c.state.activity}</code> · Emotion: <code>{c.state.emotion}</code><br />
        Ambient: <code>{c.state.ambient}</code>
      </p>

      <h3>Activity layer</h3>
      <div className="chips">{events.map(e => <button key={e} aria-pressed={c.state.activity === e} onClick={() => force(e)}>{e}</button>)}</div>

      <h3>Emotional layer</h3>
      <div className="chips">{emotions.map(em => <button key={em} aria-pressed={c.state.emotion === em} onClick={() => c.setEmotion(em)}>{em}</button>)}</div>

      <h3>Ambient layer</h3>
      <div className="chips">
        {ambients.map(am => <button key={am} aria-pressed={c.state.ambient === am} onClick={() => previewAmbient(am)}>{am}</button>)}
        <button onClick={testInterrupt}>interrupt stretch→mic</button>
      </div>

      <h3>Island</h3>
      <div className="chips">
        <button onClick={() => c.dispatch({ type: 'hover', hover: !c.state.hover })}>hover</button>
        <button onClick={() => (c.state.open ? c.close() : c.open())}>conversation</button>
        <button onClick={() => c.notify('Study block finished', 'Take five minutes away from the screen.')}>notification</button>
        <button onClick={() => { c.dispatch({ type: 'open', open: true }); c.send('Show me a simulated reply'); }}>full reply</button>
        <button onClick={stress} disabled={stressing}>{stressing ? 'stressing…' : 'stress test'}</button>
      </div>

      <h3>Reactions</h3>
      <div className="chips">{reactions.map(r => <button key={r} onClick={() => c.react(r)}>{r}</button>)}</div>

      <h3>Your avatar</h3>
      <div className="slots">
        {slots.map(s => (
          <label key={s} onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); load(s, e.dataTransfer.files[0]); }}>
            {art[s] ? <img src={art[s]} alt="" /> : <span>+</span>}{s}
            <input type="file" accept="image/*" onChange={e => load(s, e.target.files?.[0])} />
          </label>
        ))}
      </div>
      <p>Start with <b>idle</b>. Empty states reuse it.</p>
      <button onClick={() => setArt({})}>Remove artwork</button>
    </aside>
  );
}
