// One amplitude source (0..1) shared by the waveform and avatar. Read per frame, never stored in React state.
type Source = 'off' | 'voiceIn' | 'voiceOut';
let source: Source = 'off';
let analyser: AnalyserNode | null = null;
let stream: MediaStream | null = null;
let ctx: AudioContext | null = null;
let buf: Uint8Array<ArrayBuffer>;
let externalLevel: number | null = null;
let session = 0;

export const audio = {
  set(next: Source) {
    source = next;
    if (next !== 'voiceIn') {
      this.stopMic();
      externalLevel = null;
    }
  },
  setExternalLevel(val: number | null) {
    externalLevel = val === null ? null : Math.max(0, Math.min(1, val));
  },
  async startMic() {
    const mine = ++session;
    try {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true });
      // The user may have cancelled while the permission prompt was open.
      if (mine !== session || source !== 'voiceIn') { s.getTracks().forEach(t => t.stop()); return; }
      stream = s;
      ctx = new AudioContext();
      analyser = ctx.createAnalyser();
      analyser.fftSize = 512;
      buf = new Uint8Array(analyser.fftSize);
      ctx.createMediaStreamSource(s).connect(analyser);
    } catch { /* no permission or no device: sidecar or simulated signal is used */ }
  },
  stopMic() {
    session++;
    stream?.getTracks().forEach(t => t.stop());
    ctx?.close();
    stream = null; ctx = null; analyser = null;
  },
  level(t = performance.now() / 1000): number {
    if (source === 'off') return 0;
    if (externalLevel !== null) return externalLevel;
    if (analyser) {
      analyser.getByteTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += ((v - 128) / 128) ** 2;
      return Math.min(1, Math.sqrt(sum / buf.length) * 5);
    }
    // Speech-like simulation: syllables inside phrases with pauses.
    const phrase = Math.max(0, Math.sin(t * 1.7) * 0.6 + Math.sin(t * 0.9 + 1) * 0.5 + 0.35);
    const syllable = Math.abs(Math.sin(t * 9.3) * Math.sin(t * 5.1 + 2));
    return Math.min(1, phrase * (0.25 + syllable));
  },
};
