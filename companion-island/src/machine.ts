// Pure 3-layer behavioral state machine.
// Activity layer (backend/user state), Emotional layer (contextual mood), Ambient layer (idle life).
// The backend only sends AgentEvents; the island shape is derived without unmounting the avatar.
export type AgentEvent =
  | 'idle' | 'listening' | 'processing' | 'streaming' | 'speaking'
  | 'completed' | 'interrupted' | 'disconnected' | 'error';

export type IslandMode =
  | 'idle' | 'hover' | 'listening' | 'thinking' | 'speaking' | 'conversation'
  | 'notification' | 'success' | 'error' | 'sleeping' | 'offline';

export type Mood =
  | 'idle' | 'listening' | 'thinking' | 'acting' | 'confirm' | 'done' | 'blocked' | 'sleep';

export type Emotion =
  | 'neutral' | 'curious' | 'happy' | 'focused' | 'surprised' | 'confused' | 'relaxed' | 'sleepy';

export type AmbientBehavior =
  | 'none' | 'breathing' | 'blinking' | 'looking' | 'peeking' | 'stretching' | 'sleeping';

export type Reaction = 'happy' | 'curious' | 'confused' | 'surprised' | 'wake' | 'nod' | 'wiggle';

export interface Note { id: number; title: string; body: string }

export interface State {
  activity: AgentEvent;
  emotion: Emotion;
  ambient: AmbientBehavior;
  open: boolean;
  hover: boolean;
  asleep: boolean;
  note: Note | null;
  queued: Note[];
  dnd: boolean;
  /** True from the moment you speak until that exchange ends. */
  voice: boolean;
}

export type Action =
  | { type: 'event'; event: AgentEvent }
  | { type: 'emotion'; emotion: Emotion }
  | { type: 'ambient'; ambient: AmbientBehavior }
  | { type: 'open'; open: boolean }
  | { type: 'hover'; hover: boolean }
  | { type: 'sleep'; asleep: boolean }
  | { type: 'notify'; note: Note }
  | { type: 'dismiss' }
  | { type: 'dnd'; dnd: boolean };

export const initial: State = {
  activity: 'idle',
  emotion: 'neutral',
  ambient: 'breathing',
  open: false,
  hover: false,
  asleep: false,
  note: null,
  queued: [],
  dnd: false,
  voice: false,
};

const ACTIVITY_EMOTION: Record<AgentEvent, Emotion> = {
  idle: 'neutral',
  listening: 'curious',
  processing: 'focused',
  streaming: 'focused',
  speaking: 'happy',
  completed: 'happy',
  interrupted: 'surprised',
  disconnected: 'confused',
  error: 'confused',
};

const NON_DISRUPTIVE_AMBIENTS = new Set<AmbientBehavior>(['none', 'breathing', 'blinking']);

export function reduce(s: State, a: Action): State {
  switch (a.type) {
    case 'event': {
      // While the model is unreachable only a recovery or an explicit state may replace "offline".
      if (s.activity === 'disconnected' && (a.event === 'completed' || a.event === 'interrupted')) return s;
      const voice = a.event === 'listening' || (s.voice && ['processing', 'streaming', 'speaking'].includes(a.event));
      const emotion: Emotion =
        a.event === 'idle' && s.activity === 'completed' ? 'happy' : ACTIVITY_EMOTION[a.event];
      const ambient: AmbientBehavior = a.event !== 'idle' ? 'breathing' : (s.ambient === 'sleeping' ? 'breathing' : s.ambient);
      return { ...s, activity: a.event, emotion, ambient, asleep: false, voice };
    }
    case 'emotion': {
      if (s.asleep && a.emotion !== 'sleepy') return s;
      return { ...s, emotion: a.emotion };
    }
    case 'ambient': {
      const busy = s.open || s.activity !== 'idle' || s.note !== null;
      if (busy && !NON_DISRUPTIVE_AMBIENTS.has(a.ambient)) return s;
      if (s.asleep && a.ambient !== 'sleeping' && a.ambient !== 'breathing') return s;
      return { ...s, ambient: a.ambient };
    }
    case 'open': {
      const emotion: Emotion = a.open
        ? (s.asleep ? 'curious' : (s.emotion === 'sleepy' ? 'neutral' : s.emotion))
        : s.emotion;
      return {
        ...s,
        open: a.open,
        asleep: false,
        hover: false,
        voice: a.open ? false : s.voice,
        note: a.open ? null : s.note,
        emotion,
        ambient: 'breathing',
      };
    }
    case 'hover': {
      if (a.hover) {
        const emotion: Emotion = s.activity === 'idle' ? 'curious' : s.emotion;
        return { ...s, hover: true, asleep: false, emotion, ambient: 'breathing' };
      }
      const emotion: Emotion = s.activity === 'idle' && s.emotion === 'curious' ? 'neutral' : s.emotion;
      return { ...s, hover: false, emotion };
    }
    case 'sleep': {
      if (a.asleep && (s.open || s.activity !== 'idle' || s.note)) return s;
      return a.asleep
        ? { ...s, asleep: true, emotion: 'sleepy', ambient: 'sleeping' }
        : { ...s, asleep: false, emotion: 'neutral', ambient: 'breathing' };
    }
    case 'notify':
      if (s.dnd) return { ...s, queued: [...s.queued, a.note] };
      return { ...s, note: a.note, asleep: false, emotion: 'surprised', ambient: 'breathing' };
    case 'dismiss': {
      const emotion: Emotion = s.activity === 'idle' && s.emotion === 'surprised' ? 'neutral' : s.emotion;
      return { ...s, note: null, emotion };
    }
    case 'dnd': {
      if (a.dnd) return { ...s, dnd: true, note: null };
      const n = s.queued.length;
      const note = n === 0 ? s.note : n === 1 ? s.queued[0]
        : { id: s.queued[n - 1].id, title: `${n} notifications while focused`, body: s.queued[n - 1].title };
      return { ...s, dnd: false, queued: [], note, emotion: note ? 'surprised' : s.emotion, ambient: 'breathing' };
    }
  }
}

export function islandMode(s: State): IslandMode {
  const spoken = s.activity === 'listening' || s.activity === 'speaking' || (s.voice && (s.activity === 'processing' || s.activity === 'streaming'));
  if (s.open && !spoken) return 'conversation';
  if (s.activity === 'listening') return 'listening';
  if (s.activity === 'processing' || s.activity === 'streaming') return 'thinking';
  if (s.activity === 'speaking') return 'speaking';
  if (s.activity === 'error') return 'error';
  if (s.note) return 'notification';
  if (s.activity === 'completed' || s.activity === 'interrupted') return 'success';
  if (s.hover) return 'hover';
  if (s.activity === 'disconnected') return 'offline';
  if (s.asleep) return 'sleeping';
  return 'idle';
}

export function avatarMood(s: State): Mood {
  const map: Record<AgentEvent, Mood> = {
    idle: 'idle', listening: 'listening', processing: 'thinking', streaming: 'acting',
    speaking: 'acting', completed: 'done', interrupted: 'confirm', disconnected: 'blocked', error: 'blocked',
  };
  return s.asleep ? 'sleep' : map[s.activity];
}
