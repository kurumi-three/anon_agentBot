import * as PIXI from 'pixi.js';
import type { ActiveLive2DModel, CompanionCommand, Live2DModelProfile } from './types';

type CubismCoreModel = {
  setParameterValueById?: (id: string, value: number, weight?: number) => void;
  addParameterValueById?: (id: string, value: number, weight?: number) => void;
};

type Live2DModelInstance = PIXI.DisplayObject & {
  width: number;
  height: number;
  anchor?: { set: (x: number, y?: number) => void };
  scale: { set: (x: number, y?: number) => void };
  position: { set: (x: number, y?: number) => void };
  focus?: (x: number, y: number, instant?: boolean) => void;
  motion?: (group: string, index?: number, priority?: number) => Promise<boolean>;
  expression?: (id?: string | number) => Promise<boolean>;
  destroy: (options?: { children?: boolean; texture?: boolean; baseTexture?: boolean }) => void;
  internalModel?: {
    width?: number;
    height?: number;
    coreModel?: CubismCoreModel;
    on?: (event: string, fn: () => void) => void;
    off?: (event: string, fn: () => void) => void;
  };
};

type Live2DModule = {
  Live2DModel: {
    registerTicker: (ticker: typeof PIXI.Ticker) => void;
    from: (
      source: string,
      options?: { autoInteract?: boolean; autoUpdate?: boolean },
    ) => Promise<Live2DModelInstance>;
  };
};

let tickerRegistered = false;
let live2dModulePromise: Promise<Live2DModule> | null = null;

async function loadLive2DModule(): Promise<Live2DModule> {
  if (!live2dModulePromise) {
    live2dModulePromise = import('pixi-live2d-display-lipsyncpatch/cubism4') as unknown as Promise<Live2DModule>;
  }
  const mod = await live2dModulePromise;
  if (!tickerRegistered) {
    mod.Live2DModel.registerTicker(PIXI.Ticker);
    tickerRegistered = true;
  }
  return mod;
}

export function hasCubismCoreRuntime(): boolean {
  if (typeof window === 'undefined') return false;
  return Boolean((window as Window & { Live2DCubismCore?: unknown }).Live2DCubismCore);
}

export type Live2DStageCallbacks = {
  onLoaded?: (descriptor: ActiveLive2DModel, activeToggles: string[]) => void;
  onCleared?: () => void;
  onError?: (reason: string) => void;
};

/**
 * Self-contained PIXI + WebGL Cubism 4/5 renderer for `/pet/`.
 *
 * Isolates all WebGL lifecycle details: race-safe model switching, framing with
 * scale/half-body-dock, watermark & outfit toggle expressions, subtle reactions,
 * and lip-sync mouth override with clean release when audio stops.
 */
export class Live2DStageController {
  private readonly hostCanvas: HTMLCanvasElement;
  private readonly callbacks: Live2DStageCallbacks;
  private app: PIXI.Application | null = null;
  private model: Live2DModelInstance | null = null;
  private descriptor: ActiveLive2DModel | null = null;
  private activeToggles = new Set<string>();
  private loadSeq = 0;
  private scale = 1.0;
  private halfBodyDock = false;
  private bottomCrop = 0;
  private mouthLevel: number | null = null;
  private mouthChannel = 'ParamMouthOpenY';
  private textMouthLevel: number | null = null;
  private textMouthTarget = 0;
  private textMouthPhase = 0;
  private textMouthTimer: number | null = null;
  private gazeTargetX = 0;
  private gazeTargetY = 0;
  private gazeCurrentX = 0;
  private gazeCurrentY = 0;
  private gazeIdle = false;
  private hasGlobalGaze = false;
  private tiltAngleZ = 0;
  private tiltVelZ = 0;
  private tiltAngleY = 0;
  private tiltVelY = 0;
  private paused = false;
  private idleFps = false;
  private beforeUpdateHook: (() => void) | null = null;
  private expressionTimer: number | null = null;
  private workingActive = false;

  constructor(canvas: HTMLCanvasElement, callbacks: Live2DStageCallbacks = {}) {
    this.hostCanvas = canvas;
    this.callbacks = callbacks;
  }

  private ensureApp(): PIXI.Application {
    if (this.app) return this.app;
    const width = Math.max(160, this.hostCanvas.clientWidth || 280);
    const height = Math.max(180, this.hostCanvas.clientHeight || 340);
    this.app = new PIXI.Application({
      view: this.hostCanvas,
      width,
      height,
      backgroundAlpha: 0,
      antialias: true,
      autoDensity: true,
      preserveDrawingBuffer: true,
      resolution: Math.min(window.devicePixelRatio || 1, 2),
    });
    this.app.ticker.maxFPS = this.idleFps ? 24 : 60;
    if (this.paused) {
      this.app.ticker.stop();
    }
    return this.app;
  }

  getCanvas(): HTMLCanvasElement | null {
    return this.model ? this.hostCanvas : null;
  }

  isLoaded(): boolean {
    return Boolean(this.model);
  }

  resize(width: number, height: number): void {
    if (!this.app) return;
    const w = Math.max(120, Math.round(width));
    const h = Math.max(100, Math.round(height));
    this.app.renderer.resize(w, h);
    this.applyLayout();
  }

  setBottomCrop(crop: number): void {
    const next = Math.max(0, Math.min(0.82, Number.isFinite(crop) ? crop : 0));
    if (Math.abs(next - this.bottomCrop) < 1e-4) return;
    this.bottomCrop = next;
    this.applyLayout();
  }

  unload(): void {
    this.loadSeq += 1;
    if (this.expressionTimer !== null) {
      window.clearTimeout(this.expressionTimer);
      this.expressionTimer = null;
    }
    this.stopTextMouth();
    this.workingActive = false;
    this.mouthLevel = null;
    this.tiltAngleZ = 0;
    this.tiltVelZ = 0;
    this.tiltAngleY = 0;
    this.tiltVelY = 0;
    this.detachCurrentModel();
    this.descriptor = null;
    this.activeToggles.clear();
    if (this.app) {
      this.app.renderer.clear();
    }
    this.callbacks.onCleared?.();
  }

  private detachCurrentModel(): void {
    const prev = this.model;
    this.model = null;
    if (!prev) return;
    if (this.beforeUpdateHook && prev.internalModel?.off) {
      try {
        prev.internalModel.off('beforeModelUpdate', this.beforeUpdateHook);
      } catch {
        // Ignore hook detach errors.
      }
    }
    this.beforeUpdateHook = null;
    try {
      this.app?.stage.removeChild(prev);
      prev.destroy({ children: true, texture: true, baseTexture: true });
    } catch {
      // Ignore cleanup errors on destroyed GL contexts.
    }
  }

  async loadModel(descriptor: ActiveLive2DModel): Promise<boolean> {
    if (!descriptor.renderable || !descriptor.entryUrl) {
      this.unload();
      return false;
    }
    if (!hasCubismCoreRuntime()) {
      this.unload();
      this.callbacks.onError?.('缺少 live2dcubismcore.min.js（运行 tools/fetch_live2d_cubism_core.py 可离线准备），已回退占位外观。');
      return false;
    }

    const seq = ++this.loadSeq;
    const app = this.ensureApp();
    this.scale = Math.max(0.65, Math.min(1.60, Number(descriptor.scale || 1.0)));
    this.halfBodyDock = Boolean(descriptor.halfBodyDock);

    try {
      const { Live2DModel } = await loadLive2DModule();
      const loaded = await Live2DModel.from(descriptor.entryUrl, {
        autoInteract: false,
        autoUpdate: true,
      });

      if (seq !== this.loadSeq) {
        loaded.destroy({ children: true, texture: true, baseTexture: true });
        return false;
      }

      this.detachCurrentModel();
      this.model = loaded;
      this.descriptor = descriptor;
      this.mouthChannel = descriptor.profile?.channels?.ParamMouthOpenY || 'ParamMouthOpenY';

      this.activeToggles = new Set<string>(descriptor.profile?.activeToggles || []);
      for (const expr of descriptor.profile?.persistentExpressions || []) {
        this.activeToggles.add(expr);
      }

      if (loaded.anchor) {
        loaded.anchor.set(0.5, 0.5);
      }
      app.stage.addChild(loaded);
      this.applyLayout();

      this.beforeUpdateHook = () => {
        const model = this.model;
        const core = model?.internalModel?.coreModel;
        if (!model || !core) return;

        // 1. Damped global gaze (with gentle natural wander when cursor is idle)
        if (this.hasGlobalGaze && model.focus && this.app) {
          let tx = this.gazeTargetX;
          let ty = this.gazeTargetY;
          if (this.gazeIdle) {
            const t = performance.now() / 1000;
            tx = Math.sin(t * 0.42) * 0.16;
            ty = Math.cos(t * 0.29) * 0.08;
          }
          const alpha = this.gazeIdle ? 0.05 : 0.14;
          this.gazeCurrentX += (tx - this.gazeCurrentX) * alpha;
          this.gazeCurrentY += (ty - this.gazeCurrentY) * alpha;

          const w = this.app.renderer.width / (this.app.renderer.resolution || 1);
          const visibleH = this.app.renderer.height / (this.app.renderer.resolution || 1);
          const visibleRatio = Math.max(0.18, 1 - this.bottomCrop);
          const fullH = visibleH / visibleRatio;
          const headX = w * 0.5;
          const headY = fullH * 0.25;
          model.focus(headX + this.gazeCurrentX * w * 0.85, headY + this.gazeCurrentY * fullH * 0.55);
        }

        // 2. Spring-damped drag inertia & procedural nod/shake impulses
        this.tiltVelZ += -this.tiltAngleZ * 0.14;
        this.tiltVelZ *= 0.80;
        this.tiltAngleZ = Math.max(-13, Math.min(13, this.tiltAngleZ + this.tiltVelZ * 0.25));

        this.tiltVelY += -this.tiltAngleY * 0.16;
        this.tiltVelY *= 0.78;
        this.tiltAngleY = Math.max(-9, Math.min(9, this.tiltAngleY + this.tiltVelY * 0.25));

        if (typeof core.addParameterValueById === 'function') {
          if (Math.abs(this.tiltAngleZ) > 0.05) {
            core.addParameterValueById('ParamAngleZ', this.tiltAngleZ, 0.85);
            core.addParameterValueById('ParamBodyAngleX', this.tiltAngleZ * 0.55, 0.7);
          } else {
            this.tiltAngleZ = 0;
          }
          if (Math.abs(this.tiltAngleY) > 0.05) {
            core.addParameterValueById('ParamAngleY', this.tiltAngleY, 0.85);
          } else {
            this.tiltAngleY = 0;
          }
        }

        // 3. Mouth lip-sync (real audio amplitude takes priority over subtle text streaming rhythm)
        if (typeof core.setParameterValueById === 'function') {
          if (this.mouthLevel !== null) {
            core.setParameterValueById(this.mouthChannel, this.mouthLevel);
          } else if (this.textMouthLevel !== null) {
            this.textMouthLevel += (this.textMouthTarget - this.textMouthLevel) * 0.35;
            if (this.textMouthTarget <= 0.005 && this.textMouthLevel < 0.015) {
              this.textMouthLevel = null;
            } else {
              core.setParameterValueById(this.mouthChannel, Math.max(0, Math.min(0.65, this.textMouthLevel)));
            }
          }
        }
      };
      loaded.internalModel?.on?.('beforeModelUpdate', this.beforeUpdateHook);

      void this.applyPersistentExpressions();
      this.playIntentMotion('idle');
      this.callbacks.onLoaded?.(descriptor, [...this.activeToggles]);
      return true;
    } catch (err) {
      if (seq !== this.loadSeq) return false;
      this.detachCurrentModel();
      const msg = err instanceof Error ? err.message : String(err);
      this.callbacks.onError?.(`Live2D 模型加载失败（已回退占位外观）：${msg}`);
      return false;
    }
  }

  private applyLayout(): void {
    if (!this.model || !this.app) return;
    const w = this.app.renderer.width / (this.app.renderer.resolution || 1);
    const visibleH = this.app.renderer.height / (this.app.renderer.resolution || 1);
    const naturalW = this.model.internalModel?.width || this.model.width || 600;
    const naturalH = this.model.internalModel?.height || this.model.height || 1000;
    if (naturalW <= 0 || naturalH <= 0) return;

    // Match pet_window.py / live2d_pet.py: full body fits `fullH`, while `bottomCrop`
    // cleanly slices off the lower portion so the upper/half body sits right above the input bar.
    const visibleRatio = Math.max(0.18, 1 - this.bottomCrop);
    const fullH = visibleH / visibleRatio;
    const fit = Math.min((w * 0.94) / naturalW, (fullH * 0.96) / naturalH);
    this.model.scale.set(fit, fit);
    // Anchor horizontally centered, vertically aligned to the top of the full body
    // so cropping from the bottom reveals head + shoulders (half-body) naturally.
    this.model.position.set(w * 0.5, fullH * 0.51);
  }

  private async applyPersistentExpressions(): Promise<void> {
    if (!this.model?.expression) return;
    for (const name of this.activeToggles) {
      try {
        await this.model.expression(name);
      } catch {
        // Ignore unsupported expression names gracefully.
      }
    }
  }

  focusPoint(clientX: number, clientY: number): void {
    if (!this.model?.focus) return;
    const rect = this.hostCanvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = Math.max(-1, Math.min(1, ((clientX - rect.left) / rect.width - 0.5) * 2));
    const ny = Math.max(-1, Math.min(1, ((clientY - rect.top) / rect.height - 0.3) * 2));
    this.setGlobalGaze(nx, ny, 0);
  }

  setGlobalGaze(nx: number, ny: number, idleMs: number): void {
    this.hasGlobalGaze = true;
    this.gazeIdle = idleMs >= 4500;
    if (!this.gazeIdle) {
      this.gazeTargetX = Math.max(-1, Math.min(1, Number.isFinite(nx) ? nx : 0));
      this.gazeTargetY = Math.max(-1, Math.min(1, Number.isFinite(ny) ? ny : 0));
    }
  }

  applyDragImpulse(dx: number, dy: number): void {
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
    this.tiltVelZ = Math.max(-26, Math.min(26, this.tiltVelZ - dx * 0.22));
    this.tiltVelY = Math.max(-16, Math.min(16, this.tiltVelY + dy * 0.12));
  }

  pulseTextMouth(chunk: string): void {
    if (this.mouthLevel !== null || !chunk) return;
    const trimmed = chunk.trim();
    const tail = trimmed.slice(-1);
    const isPause = /[，。！？…,.!?;:；：\n]/.test(tail);
    if (isPause) {
      this.textMouthTarget = 0.05;
    } else {
      this.textMouthPhase += 1.45;
      this.textMouthTarget = 0.22 + (Math.sin(this.textMouthPhase) * 0.5 + 0.5) * 0.30;
    }
    if (this.textMouthLevel === null) {
      this.textMouthLevel = this.textMouthTarget * 0.5;
    }
    if (this.textMouthTimer !== null) {
      window.clearTimeout(this.textMouthTimer);
    }
    this.textMouthTimer = window.setTimeout(() => {
      this.textMouthTimer = null;
      this.textMouthTarget = 0;
    }, 220);
  }

  stopTextMouth(): void {
    if (this.textMouthTimer !== null) {
      window.clearTimeout(this.textMouthTimer);
      this.textMouthTimer = null;
    }
    this.textMouthTarget = 0;
    this.textMouthLevel = null;
  }

  private tryEmotionFromCandidates(candidates: string[], restoreMs: number): boolean {
    const profile = this.descriptor?.profile;
    if (!profile || !this.model?.expression) return false;
    for (const key of candidates) {
      const target = profile.emotionMap?.[key];
      if (target?.kind === 'expression' && typeof target.target === 'string') {
        void this.model.expression(target.target).catch(() => undefined);
        this.scheduleExpressionRestore(restoreMs);
        return true;
      }
    }
    return false;
  }

  reactPetHead(): void {
    // Gentle warm nod + happy/blush expression if model provides one
    this.tiltVelY = Math.min(14, this.tiltVelY + 9);
    this.tiltVelZ = Math.max(-14, Math.min(14, this.tiltVelZ + (Math.random() > 0.5 ? 6 : -6)));
    this.tryEmotionFromCandidates(['happy', 'smile', 'blush', 'warm', 'joy'], 3200);
    this.playIntentMotion('happy');
  }

  reactCheekPinch(): void {
    // Press-and-hold pinch/poke reaction: shy head tilt + shy/blush/pout expression
    this.tiltVelZ = this.tiltAngleZ >= 0 ? -15 : 15;
    this.tiltVelY = Math.max(-12, this.tiltVelY - 6);
    this.tryEmotionFromCandidates(['shy', 'blush', 'pout', 'surprised'], 2600);
    this.playIntentMotion('tap');
  }

  reactDragShake(): void {
    // Playful dizzy wobble after being shaken side-to-side during drag
    this.tiltVelZ = this.tiltAngleZ >= 0 ? -22 : 22;
    this.tiltVelY = Math.min(12, this.tiltVelY + 6);
    this.tryEmotionFromCandidates(['dizzy', 'surprised', 'shy', 'pout', 'annoyed'], 2800);
    this.playIntentMotion('tap');
  }

  setPaused(paused: boolean): void {
    const next = Boolean(paused);
    if (this.paused === next) return;
    this.paused = next;
    if (!this.app) return;
    if (next) {
      this.app.ticker.stop();
    } else {
      this.app.ticker.maxFPS = this.idleFps ? 24 : 60;
      this.app.ticker.start();
    }
  }

  setIdleFps(idle: boolean): void {
    const next = Boolean(idle);
    if (this.idleFps === next) return;
    this.idleFps = next;
    if (!this.app || this.paused) return;
    this.app.ticker.maxFPS = next ? 24 : 60;
  }

  setMouthLevel(level: number): void {
    if (level > 0.005) {
      this.mouthLevel = Math.max(0, Math.min(1, level));
    } else {
      this.mouthLevel = null;
    }
  }

  playIntentMotion(intent: 'idle' | 'tap' | 'happy' | 'working' | 'attention'): void {
    if (!this.model?.motion) return;
    const profile = this.descriptor?.profile;
    const mapped = profile?.motionMap?.[intent]
      || (intent === 'working' ? profile?.motionMap?.thinking : undefined)
      || (intent === 'attention' ? profile?.motionMap?.tap : undefined)
      || profile?.motionMap?.idle
      || profile?.motionGroups?.[0];
    if (!mapped) return;
    const priority = intent === 'idle' ? 1 : 2;
    void this.model.motion(mapped, undefined, priority).catch(() => undefined);
  }

  setWorking(active: boolean): void {
    if (this.workingActive === active) return;
    this.workingActive = active;
    if (!this.model) return;
    const workExpr = this.descriptor?.profile?.workingExpression;
    if (active) {
      if (workExpr && this.model.expression) {
        void this.model.expression(workExpr).catch(() => undefined);
      } else {
        this.playIntentMotion('working');
      }
    } else {
      void this.applyPersistentExpressions();
      this.playIntentMotion('idle');
    }
  }

  applyCommand(cmd: CompanionCommand): { scaleChanged?: number; halfBodyChanged?: boolean; activeToggles: string[] } {
    const profile: Live2DModelProfile | null = this.descriptor?.profile ?? null;
    let scaleChanged: number | undefined;
    let halfBodyChanged: boolean | undefined;

    if (typeof cmd.scale === 'number' && Number.isFinite(cmd.scale)) {
      this.scale = Math.max(0.65, Math.min(1.60, cmd.scale));
      scaleChanged = this.scale;
      this.applyLayout();
    }
    if (typeof cmd.half_body_dock === 'boolean') {
      this.halfBodyDock = cmd.half_body_dock;
      halfBodyChanged = this.halfBodyDock;
      this.applyLayout();
    }

    if (cmd.reset_toggles) {
      this.activeToggles = new Set<string>(profile?.persistentExpressions || []);
      void this.applyPersistentExpressions();
    }
    if (Array.isArray(cmd.disable_toggles)) {
      for (const item of cmd.disable_toggles) {
        this.activeToggles.delete(String(item));
      }
      void this.applyPersistentExpressions();
    }
    if (Array.isArray(cmd.enable_toggles)) {
      for (const item of cmd.enable_toggles) {
        this.activeToggles.add(String(item));
      }
      void this.applyPersistentExpressions();
    }

    if (cmd.expression && this.model?.expression) {
      void this.model.expression(cmd.expression).catch(() => undefined);
      this.scheduleExpressionRestore();
    } else if (cmd.emotion && profile?.emotionMap?.[cmd.emotion]) {
      const target = profile.emotionMap[cmd.emotion];
      if (target.kind === 'expression' && typeof target.target === 'string' && this.model?.expression) {
        void this.model.expression(target.target).catch(() => undefined);
        this.scheduleExpressionRestore();
      }
    }

    if (cmd.action) {
      if (['waving', 'cheerful', 'bounce'].includes(cmd.action)) this.playIntentMotion('happy');
      else if (['nod', 'tilt', 'shake'].includes(cmd.action)) this.playIntentMotion('tap');
      else this.playIntentMotion('working');
    }

    return { scaleChanged, halfBodyChanged, activeToggles: [...this.activeToggles] };
  }

  private scheduleExpressionRestore(delayMs = 5000): void {
    if (this.expressionTimer !== null) {
      window.clearTimeout(this.expressionTimer);
    }
    this.expressionTimer = window.setTimeout(() => {
      this.expressionTimer = null;
      void this.applyPersistentExpressions();
    }, delayMs);
  }

  destroy(): void {
    this.unload();
    if (this.app) {
      try {
        this.app.destroy(false, { children: true, texture: true, baseTexture: true });
      } catch {
        // Ignore teardown errors.
      }
      this.app = null;
    }
  }
}
