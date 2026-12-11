/**
 * Real-time audio amplitude driver for Live2D mouth lip-sync (`ParamMouthOpenY`).
 *
 * Drives `onLevel(0..1)` from actual audio playback via Web Audio `AnalyserNode`,
 * and always calls `onLevel(0)` when playback ends, pauses, or errors so the
 * Live2D model releases mouth parameter ownership back to motions/expressions.
 */

export function computeRmsLevel(
  samples: Uint8Array,
  gain = 2.8,
  noiseFloor = 0.025,
): number {
  if (!samples || samples.length === 0) return 0;
  let sumSq = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const centered = (samples[i] - 128) / 128;
    sumSq += centered * centered;
  }
  const rms = Math.sqrt(sumSq / samples.length);
  if (rms <= noiseFloor) return 0;
  return Math.min(1, Math.max(0, (rms - noiseFloor) * gain));
}

export class LipSyncAudioPlayer {
  private readonly onLevel: (level: number) => void;
  private audioCtx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private audioEl: HTMLAudioElement | null = null;
  private sourceNode: MediaElementAudioSourceNode | null = null;
  private sampleBuf: Uint8Array<ArrayBuffer> | null = null;
  private rafId: number | null = null;
  private smoothLevel = 0;

  constructor(onLevel: (level: number) => void) {
    this.onLevel = onLevel;
  }

  isPlaying(): boolean {
    return Boolean(this.audioEl && !this.audioEl.paused && !this.audioEl.ended);
  }

  private releaseMouth(): void {
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.smoothLevel = 0;
    this.onLevel(0);
  }

  stop(): void {
    if (this.audioEl) {
      try {
        this.audioEl.pause();
        this.audioEl.currentTime = 0;
      } catch {
        // Ignore media reset errors.
      }
    }
    this.releaseMouth();
  }

  async playUrl(url: string): Promise<void> {
    this.stop();
    if (typeof window === 'undefined' || typeof Audio === 'undefined') return;

    const AudioCtx = window.AudioContext || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!this.audioEl) {
      this.audioEl = new Audio();
      this.audioEl.crossOrigin = 'anonymous';
      this.audioEl.addEventListener('ended', () => this.releaseMouth());
      this.audioEl.addEventListener('pause', () => this.releaseMouth());
      this.audioEl.addEventListener('error', () => this.releaseMouth());
    }

    if (AudioCtx && !this.audioCtx) {
      this.audioCtx = new AudioCtx();
      this.analyser = this.audioCtx.createAnalyser();
      this.analyser.fftSize = 256;
      this.sourceNode = this.audioCtx.createMediaElementSource(this.audioEl);
      this.sourceNode.connect(this.analyser);
      this.analyser.connect(this.audioCtx.destination);
      this.sampleBuf = new Uint8Array(new ArrayBuffer(this.analyser.fftSize));
    }

    if (this.audioCtx && this.audioCtx.state === 'suspended') {
      await this.audioCtx.resume().catch(() => undefined);
    }

    this.audioEl.src = url;
    try {
      await this.audioEl.play();
    } catch {
      this.releaseMouth();
      return;
    }

    const tick = () => {
      if (!this.audioEl || this.audioEl.paused || this.audioEl.ended) {
        this.releaseMouth();
        return;
      }
      if (this.analyser && this.sampleBuf) {
        this.analyser.getByteTimeDomainData(this.sampleBuf);
        const raw = computeRmsLevel(this.sampleBuf);
        this.smoothLevel = this.smoothLevel * 0.45 + raw * 0.55;
        this.onLevel(this.smoothLevel < 0.01 ? 0 : this.smoothLevel);
      }
      this.rafId = requestAnimationFrame(tick);
    };
    this.rafId = requestAnimationFrame(tick);
  }

  destroy(): void {
    this.stop();
    try {
      this.sourceNode?.disconnect();
      this.analyser?.disconnect();
      void this.audioCtx?.close();
    } catch {
      // Ignore cleanup errors.
    }
    this.sourceNode = null;
    this.analyser = null;
    this.audioCtx = null;
    this.audioEl = null;
  }
}
