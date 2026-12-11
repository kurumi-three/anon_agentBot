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
    this.workingActive = false;
    this.mouthLevel = null;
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
        const core = this.model?.internalModel?.coreModel;
        if (!core || typeof core.setParameterValueById !== 'function') return;
        if (this.mouthLevel !== null) {
          core.setParameterValueById(this.mouthChannel, this.mouthLevel);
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
    this.model.focus(clientX - rect.left, clientY - rect.top);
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

  private scheduleExpressionRestore(): void {
    if (this.expressionTimer !== null) {
      window.clearTimeout(this.expressionTimer);
    }
    this.expressionTimer = window.setTimeout(() => {
      this.expressionTimer = null;
      void this.applyPersistentExpressions();
    }, 5000);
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
