import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlphaHitMask, HIT_REFRESH_INTERVAL_MS } from './hit-mask';
import { LipSyncAudioPlayer } from './lip-sync';
import { Live2DStageController } from './live2d-stage';
import { PetApiClient, type PetWsEvent } from './pet-client';
import {
  petHostBridge,
  type ActiveLive2DModel,
  type CompanionCommand,
  type PetBubble,
  type PetChatModelsSelection,
  type PetThemeSnapshot,
  type PetUploadedAttachment,
} from './types';

type ActivePopover = 'none' | 'model' | 'more' | 'context';
type ContextDrawer = 'none' | 'actions' | 'outfits' | 'prefs';

const PET_ACTION_CHIPS: Array<{ label: string; cmd: CompanionCommand }> = [
  { label: '挥手', cmd: { action: 'waving' } },
  { label: '雀跃', cmd: { action: 'cheerful', emotion: 'happy' } },
  { label: '认真', cmd: { emotion: 'serious' } },
  { label: '害羞', cmd: { emotion: 'shy' } },
  { label: '点头', cmd: { action: 'nod' } },
  { label: '摇头', cmd: { action: 'shake' } },
  { label: '歪头', cmd: { action: 'tilt' } },
];

const PET_SCALE_PRESETS = [0.75, 1.0, 1.25, 1.5] as const;

const DRAG_THRESHOLD_PX = 6;
const HALF_BODY_DOCK_CROP = 0.42;
const SCALE_WHEEL_STEP = 0.08;
const MIN_SCALE = 0.65;
const MAX_SCALE = 1.60;
const SPRITE_BASE_W = 220;
const SPRITE_BASE_FULL_H = 320;
const CHAT_DEFAULT_H = 170;
const CHAT_MIN_H = 110;
const CHAT_MAX_H = 380;

export const BUBBLE_FADE_WINDOW_MS = 700;
export const BUBBLE_UNPAUSE_GRACE_MS = 2200;
const BUBBLE_TICK_MS = 200;
const PET_HEAD_RUB_WINDOW_MS = 1100;
const PET_HEAD_RUB_DISTANCE_PX = 85;
const PET_HEAD_COOLDOWN_MS = 3800;
const LONG_PRESS_MS = 550;
const LONG_PRESS_COOLDOWN_MS = 2200;
const DRAG_SHAKE_WINDOW_MS = 1100;
const DRAG_SHAKE_REVERSALS = 3;
const DRAG_SHAKE_DISTANCE_PX = 180;
const DRAG_SHAKE_COOLDOWN_MS = 4500;
const MAX_DROP_IMAGE_BYTES = 10 * 1024 * 1024;
const IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif|bmp)$/i;

export type QuickChatMsg = {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  createdAt: number;
  remainingMs: number;
};

/** Adaptive bubble dwell time: short replies fade quickly, longer ones stay readable. */
export function computeBubbleDwellMs(text: string): number {
  const len = text.trim().length;
  return Math.max(4200, Math.min(18_000, 3500 + len * 130));
}

/** Advance recent-bubble countdown; pauses cleanly while hovering/typing and preserves history. */
export function tickBubbleMessages(
  messages: QuickChatMsg[],
  deltaMs: number,
  paused: boolean,
  showAll: boolean,
): QuickChatMsg[] {
  if (paused || showAll || deltaMs <= 0 || messages.length === 0) return messages;
  let changed = false;
  const next = messages.map((msg) => {
    if (msg.remainingMs <= 0) return msg;
    changed = true;
    return { ...msg, remainingMs: Math.max(0, msg.remainingMs - deltaMs) };
  });
  return changed ? next : messages;
}

/** Give still-visible bubbles a short reading grace period after hover/focus pause ends. */
export function applyBubbleUnpauseGrace(messages: QuickChatMsg[]): QuickChatMsg[] {
  let changed = false;
  const next = messages.map((msg) => {
    if (msg.remainingMs > 0 && msg.remainingMs < BUBBLE_UNPAUSE_GRACE_MS) {
      changed = true;
      return { ...msg, remainingMs: BUBBLE_UNPAUSE_GRACE_MS };
    }
    return msg;
  });
  return changed ? next : messages;
}

export type DragShakeTracker = {
  lastDir: number;
  reversals: number;
  distance: number;
  windowStart: number;
  cooldownUntil: number;
};

/**
 * Detect playful rapid side-to-side shaking while dragging the pet window.
 * Completely orthogonal to double-click (toggle chat/half-body).
 */
export function advanceDragShake(
  tracker: DragShakeTracker,
  dx: number,
  now: number,
): boolean {
  if (now < tracker.cooldownUntil || Math.abs(dx) < 4) return false;
  if (tracker.windowStart === 0 || now - tracker.windowStart > DRAG_SHAKE_WINDOW_MS) {
    tracker.windowStart = now;
    tracker.distance = Math.abs(dx);
    tracker.reversals = 0;
    tracker.lastDir = dx > 0 ? 1 : -1;
    return false;
  }
  const dir = dx > 0 ? 1 : -1;
  if (tracker.lastDir !== 0 && dir !== tracker.lastDir) {
    tracker.reversals += 1;
  }
  tracker.lastDir = dir;
  tracker.distance += Math.abs(dx);
  if (tracker.reversals >= DRAG_SHAKE_REVERSALS && tracker.distance >= DRAG_SHAKE_DISTANCE_PX) {
    tracker.cooldownUntil = now + DRAG_SHAKE_COOLDOWN_MS;
    tracker.windowStart = 0;
    tracker.distance = 0;
    tracker.reversals = 0;
    tracker.lastDir = 0;
    return true;
  }
  return false;
}

export function detectSpriteZone(relY: number, effectiveCrop = 0): 'head' | 'body' {
  const clampedCrop = Math.max(0, Math.min(0.82, Number.isFinite(effectiveCrop) ? effectiveCrop : 0));
  const headThreshold = Math.min(0.75, 0.36 / Math.max(0.25, 1 - clampedCrop));
  return relY < headThreshold ? 'head' : 'body';
}

export function shouldShowWorkbenchJump(text: string): boolean {
  return text.length > 240 || text.includes('```');
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.readAsDataURL(file);
  });
}

function trimNotice(text: string, max = 160): string {
  const cleaned = text.replace(/\s+/g, ' ').trim();
  if (cleaned.length <= max) return cleaned;
  return cleaned.slice(0, max - 1) + '…';
}

/**
 * Exact parity with `pet_window.py:_sprite_crops` and `_update_sprite_size`:
 * - `rest` = `companionBottomCrop` (default 0.0)
 * - `chat` = `companionChatBottomCrop` (defaults to `rest` when unset, never crops arbitrarily)
 * - when `halfBodyDock` is enabled, rest state uses `max(rest, 0.42)`.
 */
export function resolveEffectiveBottomCrop(
  chatOpen: boolean,
  bottomCrop: number,
  chatBottomCrop: number | null,
  halfBodyDock: boolean,
): number {
  const rest = Math.max(0, Math.min(0.82, Number.isFinite(bottomCrop) ? bottomCrop : 0));
  const chat = chatBottomCrop !== null && Number.isFinite(chatBottomCrop)
    ? Math.max(0, Math.min(0.82, chatBottomCrop))
    : rest;
  if (chatOpen) return chat;
  return halfBodyDock ? Math.max(rest, HALF_BODY_DOCK_CROP) : rest;
}

function applyThemeVars(theme?: PetThemeSnapshot): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const dark = Boolean(theme?.dark);
  const brand = theme?.brand || (dark ? '#60a5fa' : '#3b82f6');
  const brandInk = theme?.brandInk || brand;
  const brandFill = theme?.brandFill || (dark ? '#1f2d46' : '#edf3ff');
  const brandLine = theme?.brandLine || (dark ? '#2e4772' : '#bfd6fb');
  root.style.setProperty('--pet-bg', dark ? '#181b22' : '#ffffff');
  root.style.setProperty('--pet-dialog-bg', dark ? 'rgba(24, 27, 34, 0.92)' : 'rgba(255, 255, 255, 0.95)');
  root.style.setProperty('--pet-bg-soft', dark ? '#20242e' : '#f4f6fa');
  root.style.setProperty('--pet-hover', dark ? '#252a36' : '#f1f4f9');
  root.style.setProperty('--pet-border', dark ? '#2e3442' : '#d8dee8');
  root.style.setProperty('--pet-ink', dark ? '#eceef4' : '#181b22');
  root.style.setProperty('--pet-muted', dark ? '#868e9f' : '#727a8a');
  root.style.setProperty('--pet-brand', brand);
  root.style.setProperty('--pet-brand-ink', brandInk);
  root.style.setProperty('--pet-brand-fill', brandFill);
  root.style.setProperty('--pet-brand-line', brandLine);
  root.style.setProperty('--pet-badge-bg', dark ? 'rgba(23, 25, 31, 0.88)' : 'rgba(255, 255, 255, 0.93)');
}

export function PetApp() {
  const host = petHostBridge();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stageRef = useRef<Live2DStageController | null>(null);
  const hitMaskRef = useRef<AlphaHitMask | null>(null);
  const lipSyncRef = useRef<LipSyncAudioPlayer | null>(null);
  const clientRef = useRef<PetApiClient | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const msgEndRef = useRef<HTMLDivElement | null>(null);

  const [model, setModel] = useState<ActiveLive2DModel | null>(null);
  const [modelLabel, setModelLabel] = useState('');
  const [chatModels, setChatModels] = useState<PetChatModelsSelection | null>(null);
  const [activeToggles, setActiveToggles] = useState<string[]>([]);
  const [live2dReady, setLive2dReady] = useState(false);
  const [halfBodyDock, setHalfBodyDock] = useState(false);
  const [scale, setScale] = useState(1.0);
  const [working, setWorking] = useState(false);
  const [lastFailedText, setLastFailedText] = useState<string | null>(null);
  const [hoverSprite, setHoverSprite] = useState(false);
  const [passthroughMode, setPassthroughMode] = useState(false);
  const [fullscreenHide, setFullscreenHide] = useState(true);
  const [ghosted, setGhosted] = useState(false);
  const [dropActive, setDropActive] = useState(false);
  const [badgeToast, setBadgeToast] = useState<string | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [chatHeight, setChatHeight] = useState(CHAT_DEFAULT_H);
  const [showAllHistory, setShowAllHistory] = useState(false);
  const [activePopover, setActivePopover] = useState<ActivePopover>('none');
  const [contextDrawer, setContextDrawer] = useState<ContextDrawer>('none');
  const activePopoverRef = useRef<ActivePopover>('none');
  activePopoverRef.current = activePopover;
  const [draft, setDraft] = useState('');
  const [pendingAttachments, setPendingAttachments] = useState<PetUploadedAttachment[]>([]);
  const [sending, setSending] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<QuickChatMsg[]>([]);
  const [streamingReply, setStreamingReply] = useState('');
  const [streamHover, setStreamHover] = useState(false);
  const [inputFocused, setInputFocused] = useState(false);
  const [notice, setNotice] = useState<PetBubble | null>(null);
  const [noticeHover, setNoticeHover] = useState(false);
  const [noticeRemainingMs, setNoticeRemainingMs] = useState<number | null>(null);

  const activeSessionRef = useRef<string | null>(null);
  activeSessionRef.current = activeSessionId;
  const chatOpenRef = useRef(false);
  chatOpenRef.current = chatOpen;
  const workingRef = useRef(false);
  workingRef.current = working;
  const passthroughRef = useRef(false);
  passthroughRef.current = passthroughMode;
  const streamTextRef = useRef('');
  const badgeTimerRef = useRef<number | null>(null);
  const clickTimerRef = useRef<number | null>(null);
  const longPressTimerRef = useRef<number | null>(null);
  const longPressFiredRef = useRef(false);
  const longPressCooldownUntilRef = useRef(0);
  const noticeSeqRef = useRef(0);
  const msgSeqRef = useRef(0);
  const ignoreMouseRef = useRef(true);
  const draggingRef = useRef(false);
  const pointerDownRef = useRef<{ x: number; y: number; active: boolean }>({ x: 0, y: 0, active: false });
  const dragMovedRef = useRef(false);
  const dragDepthRef = useRef(0);
  const resizeDragRef = useRef<{ active: boolean; startY: number; startH: number }>({
    active: false,
    startY: 0,
    startH: CHAT_DEFAULT_H,
  });
  const modelKeyRef = useRef<string>('');
  const headRubRef = useRef<{
    lastX: number;
    lastDir: number;
    reversals: number;
    distance: number;
    windowStart: number;
    cooldownUntil: number;
  }>({ lastX: 0, lastDir: 0, reversals: 0, distance: 0, windowStart: 0, cooldownUntil: 0 });
  const dragShakeRef = useRef<DragShakeTracker>({
    lastDir: 0,
    reversals: 0,
    distance: 0,
    windowStart: 0,
    cooldownUntil: 0,
  });
  const effectiveCropRef = useRef(0);

  const effectiveCrop = useMemo(
    () => resolveEffectiveBottomCrop(chatOpen, model?.bottomCrop ?? 0, model?.chatBottomCrop ?? null, halfBodyDock),
    [chatOpen, halfBodyDock, model?.bottomCrop, model?.chatBottomCrop],
  );
  effectiveCropRef.current = effectiveCrop;

  const stageWidth = Math.round(SPRITE_BASE_W * scale);
  const stageFullHeight = Math.round(SPRITE_BASE_FULL_H * scale);
  const stageVisibleHeight = Math.max(108, Math.round(stageFullHeight * (1 - effectiveCrop)));
  const assistantName = model?.assistantName || '桌宠';

  const showBadgeToast = useCallback((text: string, durationMs = 1600) => {
    setBadgeToast(text);
    if (badgeTimerRef.current !== null) window.clearTimeout(badgeTimerRef.current);
    badgeTimerRef.current = window.setTimeout(() => {
      setBadgeToast(null);
    }, durationMs);
  }, []);

  const pushNotice = useCallback((next: Omit<PetBubble, 'id'>, durationMs?: number) => {
    const id = ++noticeSeqRef.current;
    setNotice({ ...next, id });
    if (next.sticky) {
      setNoticeRemainingMs(null);
    } else {
      const effectiveMs = typeof durationMs === 'number' && durationMs > 0
        ? durationMs
        : computeBubbleDwellMs(next.text);
      setNoticeRemainingMs(effectiveMs);
    }
  }, []);

  const setIgnoreMouse = useCallback((next: boolean) => {
    if (passthroughRef.current) {
      if (!ignoreMouseRef.current) {
        ignoreMouseRef.current = true;
        host?.setIgnoreMouse?.(true);
      }
      return;
    }
    const effective = draggingRef.current || resizeDragRef.current.active ? false : next;
    if (ignoreMouseRef.current === effective) return;
    ignoreMouseRef.current = effective;
    host?.setIgnoreMouse?.(effective);
  }, [host]);

  const refreshChatModels = useCallback(async () => {
    const client = clientRef.current;
    if (!client) return;
    const sel = await client.fetchChatModels();
    if (!sel) return;
    setChatModels(sel);
    const cur = sel.current;
    if (cur) {
      setModelLabel([cur.name, cur.model].map(s => s.trim()).filter(Boolean).join(' / '));
    }
  }, []);

  const handleSelectModel = useCallback(async (providerId: string) => {
    const client = clientRef.current;
    const rev = chatModels?.revision || '';
    if (!client || !providerId) return;
    setActivePopover('none');
    const res = await client.selectChatModel(providerId, rev);
    if (!res.ok) {
      pushNotice({ text: res.error || '切换模型失败', tone: 'error' }, 4500);
      return;
    }
    await refreshChatModels();
    showBadgeToast(workingRef.current ? '模型已切换，下轮生效' : '模型已切换', 1800);
  }, [chatModels?.revision, pushNotice, refreshChatModels, showBadgeToast]);

  const reloadActiveModel = useCallback(async (force = false) => {
    const client = clientRef.current;
    const stage = stageRef.current;
    if (!client || !stage) return;

    const [desc] = await Promise.all([
      client.fetchActiveModel(),
      refreshChatModels(),
    ]);
    if (!desc) return;
    setModel(desc);
    applyThemeVars(desc.theme);
    setHalfBodyDock(Boolean(desc.halfBodyDock));
    setScale(Math.max(MIN_SCALE, Math.min(MAX_SCALE, Number(desc.scale || 1.0))));

    const key = desc.renderable
      ? `${desc.assetKey || ''}|${desc.entryUrl || ''}`
      : `placeholder|${desc.status}|${desc.enabled}`;

    if (!force && key === modelKeyRef.current) return;
    modelKeyRef.current = key;

    if (!desc.renderable) {
      stage.unload();
      setLive2dReady(false);
      hitMaskRef.current?.invalidate();
      void client.reportCapabilities({ available: true, live2d: false, model_name: '' });
      return;
    }

    const ok = await stage.loadModel(desc);
    setLive2dReady(ok);
    if (ok) {
      window.setTimeout(() => {
        hitMaskRef.current?.refresh(stage.getCanvas(), performance.now(), true);
      }, 160);
    }
  }, []);

  const bubblePaused = streamHover || inputFocused || Boolean(streamingReply) || draft.trim().length > 0;
  const prevBubblePausedRef = useRef(bubblePaused);

  useEffect(() => {
    if (prevBubblePausedRef.current && !bubblePaused) {
      setMessages(prev => applyBubbleUnpauseGrace(prev));
    }
    prevBubblePausedRef.current = bubblePaused;
  }, [bubblePaused]);

  // Adaptive bubble countdown with hover/typing pause and smooth fade-out window.
  useEffect(() => {
    if (!chatOpen || showAllHistory || bubblePaused || messages.length === 0) return;
    const hasActive = messages.some(m => m.remainingMs > 0);
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      setMessages(prev => tickBubbleMessages(prev, BUBBLE_TICK_MS, false, false));
    }, BUBBLE_TICK_MS);
    return () => window.clearInterval(timer);
  }, [chatOpen, showAllHistory, bubblePaused, messages]);

  // Notice countdown with hover freeze and smooth fade-out.
  const prevNoticeHoverRef = useRef(noticeHover);
  useEffect(() => {
    if (prevNoticeHoverRef.current && !noticeHover && noticeRemainingMs !== null && noticeRemainingMs < BUBBLE_UNPAUSE_GRACE_MS) {
      setNoticeRemainingMs(BUBBLE_UNPAUSE_GRACE_MS);
    }
    prevNoticeHoverRef.current = noticeHover;
  }, [noticeHover, noticeRemainingMs]);

  useEffect(() => {
    if (!notice || notice.sticky || noticeHover || noticeRemainingMs === null) return;
    if (noticeRemainingMs <= 0) {
      setNotice(null);
      setNoticeRemainingMs(null);
      return;
    }
    const timer = window.setInterval(() => {
      setNoticeRemainingMs(cur => (cur === null ? null : Math.max(0, cur - BUBBLE_TICK_MS)));
    }, BUBBLE_TICK_MS);
    return () => window.clearInterval(timer);
  }, [notice, noticeHover, noticeRemainingMs]);

  const visibleMessages = useMemo(() => {
    if (showAllHistory) return messages;
    return messages.filter(m => m.remainingMs > 0);
  }, [messages, showAllHistory]);

  // Sync half-body crop and Electron window geometry whenever chatOpen / crop / scale changes.
  useEffect(() => {
    host?.setChatExpanded?.(chatOpen);
    const stage = stageRef.current;
    if (stage) {
      stage.setBottomCrop(effectiveCrop);
      stage.resize(stageWidth, stageVisibleHeight);
      window.setTimeout(() => {
        hitMaskRef.current?.refresh(stage.getCanvas(), performance.now(), true);
      }, 90);
    }
  }, [chatOpen, effectiveCrop, host, stageVisibleHeight, stageWidth]);

  useEffect(() => {
    if (chatOpen) {
      window.requestAnimationFrame(() => {
        inputRef.current?.focus();
        msgEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
      });
    } else {
      setActivePopover('none');
      setShowAllHistory(false);
    }
  }, [chatOpen, visibleMessages.length, streamingReply]);

  // Auto-grow multiline composer (1 line 30px -> max 84px, exact match to chat_panel.py:_Composer).
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = '26px';
    el.style.height = `${Math.max(26, Math.min(80, el.scrollHeight))}px`;
  }, [draft, chatOpen]);

  // Initialize stage, hit-mask, lip-sync, API client, and WebSocket event reactions.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    applyThemeVars();

    const client = new PetApiClient();
    clientRef.current = client;
    const hitMask = new AlphaHitMask();
    hitMaskRef.current = hitMask;

    const stage = new Live2DStageController(canvas, {
      onLoaded: (desc, loadedToggles) => {
        setLive2dReady(true);
        setActiveToggles(loadedToggles);
        void client.reportCapabilities({
          available: true,
          live2d: true,
          model_name: desc.name,
          emotions: desc.profile?.emotions || [],
          expressions: desc.profile?.expressions || [],
          toggles: desc.profile?.toggles || [],
          active_toggles: loadedToggles,
          scale: desc.scale,
          half_body_dock: desc.halfBodyDock,
        });
      },
      onCleared: () => {
        setLive2dReady(false);
        hitMask.invalidate();
      },
      onError: (reason) => {
        setLive2dReady(false);
        pushNotice({ text: reason, tone: 'error', actionLabel: '打开桌宠形象', settingsPage: 'appearance' }, 9000);
      },
    });
    stageRef.current = stage;

    const lipSync = new LipSyncAudioPlayer((level) => {
      stage.setMouthLevel(level);
    });
    lipSyncRef.current = lipSync;

    const maskTimer = window.setInterval(() => {
      const glCanvas = stage.getCanvas();
      if (glCanvas) {
        hitMask.refresh(glCanvas, performance.now(), false);
      }
    }, HIT_REFRESH_INTERVAL_MS);

    const unsubWs = client.onEvent((evt: PetWsEvent) => {
      const payload = evt.payload || {};
      const eventSessionId = typeof payload.sessionId === 'string'
        ? payload.sessionId
        : typeof payload.session_id === 'string'
          ? payload.session_id
          : '';

      if (evt.type === 'admin.settings_changed') {
        const section = String(payload.section || '');
        if (!section || section === 'appearance' || section === 'general' || section === 'models') {
          void reloadActiveModel(true);
        }
        return;
      }

      if (evt.type === 'companion.command') {
        const cmd = payload as CompanionCommand & { audio_url?: string };
        const result = stage.applyCommand(cmd);
        setActiveToggles(result.activeToggles);
        if (typeof result.scaleChanged === 'number') {
          setScale(result.scaleChanged);
          host?.setScale?.(result.scaleChanged);
        }
        if (typeof result.halfBodyChanged === 'boolean') {
          setHalfBodyDock(result.halfBodyChanged);
        }
        if (cmd.bubble) {
          showBadgeToast(String(cmd.bubble), 2200);
        }
        if (typeof cmd.audio_url === 'string' && cmd.audio_url) {
          void lipSync.playUrl(cmd.audio_url);
        }
        return;
      }

      if (evt.type === 'agent.runtime.started' || evt.type === 'agent.tool.updated' || evt.type === 'agent.thought.updated') {
        setWorking(true);
        stage.setWorking(true);
        if (evt.type === 'agent.runtime.started' && eventSessionId && eventSessionId === activeSessionRef.current) {
          streamTextRef.current = '';
          setStreamingReply('');
        }
        return;
      }

      if (evt.type === 'agent.runtime.delta') {
        if (eventSessionId && eventSessionId === activeSessionRef.current) {
          const delta = typeof payload.delta === 'string'
            ? payload.delta
            : typeof payload.text === 'string'
              ? payload.text
              : '';
          if (delta) {
            streamTextRef.current += delta;
            if (!lipSync.isPlaying()) {
              stage.pulseTextMouth(delta);
            }
            if (chatOpenRef.current) {
              setStreamingReply(streamTextRef.current);
            }
          }
        }
        return;
      }

      if (evt.type === 'agent.runtime.interaction') {
        setWorking(false);
        stage.setWorking(false);
        stage.playIntentMotion('attention');
        const prompt = typeof payload.title === 'string' && payload.title
          ? payload.title
          : '有一项操作正在等待你的确认';
        pushNotice({
          text: trimNotice(prompt),
          tone: 'attention',
          actionLabel: '前往处理',
          sessionId: eventSessionId || activeSessionRef.current || undefined,
          sticky: true,
        });
        return;
      }

      if (evt.type === 'agent.runtime.error') {
        setWorking(false);
        stage.setWorking(false);
        stage.stopTextMouth();
        setStreamingReply('');
        const message = typeof payload.error === 'string' && payload.error
          ? payload.error
          : '任务执行出现异常，请点击查看详情';
        pushNotice({
          text: trimNotice(message),
          tone: 'error',
          actionLabel: '查看详情',
          sessionId: eventSessionId || activeSessionRef.current || undefined,
          sticky: true,
        });
        return;
      }

      if (evt.type === 'service.health.changed') {
        const healthy = payload.healthy;
        const summary = typeof payload.summary === 'string' ? payload.summary : '';
        if (healthy === false && summary) {
          stage.playIntentMotion('attention');
          pushNotice({
            text: trimNotice(summary),
            tone: 'error',
            actionLabel: '打开服务状态',
            settingsPage: 'diagnostics',
            sticky: true,
          });
        }
        return;
      }

      if (evt.type === 'agent.runtime.finished' || evt.type === 'agent.turn.finished') {
        setWorking(false);
        stage.setWorking(false);
        stage.stopTextMouth();
        if (eventSessionId && eventSessionId === activeSessionRef.current) {
          const finalReply = (typeof payload.reply === 'string'
            ? payload.reply
            : typeof payload.text === 'string'
              ? payload.text
              : streamTextRef.current).trim();
          streamTextRef.current = '';
          setStreamingReply('');
          if (finalReply) {
            stage.playIntentMotion('happy');
            setMessages(prev => [
              ...prev.slice(-19),
              {
                id: ++msgSeqRef.current,
                role: 'assistant',
                text: finalReply,
                createdAt: Date.now(),
                remainingMs: computeBubbleDwellMs(finalReply),
              },
            ]);
            if (!chatOpenRef.current) {
              showBadgeToast(trimNotice(finalReply, 42), Math.min(6000, computeBubbleDwellMs(finalReply)));
            }
          }
        }
      }
    });

    const unsubHostStatus = host?.onStatus?.((payload) => {
      if (payload.bubble) {
        showBadgeToast(payload.bubble, 2400);
      }
    });

    const unsubToggleChat = host?.onToggleChat?.(() => {
      setChatOpen(open => !open);
    });

    const unsubQuickAsk = host?.onQuickAsk?.(() => {
      setChatOpen(true);
      window.requestAnimationFrame(() => inputRef.current?.focus());
    });

    const unsubCursorState = host?.onCursorState?.((state) => {
      stage.setGlobalGaze(state.nx, state.ny, state.idleMs);
      stage.setIdleFps(state.idleMs >= 25_000 && !workingRef.current && !chatOpenRef.current);
      setPassthroughMode(state.passthrough);
      setGhosted(state.passthrough && state.insideSprite);
    });

    const unsubDragDelta = host?.onDragDelta?.((delta) => {
      stage.applyDragImpulse(delta.dx, delta.dy);
      if (advanceDragShake(dragShakeRef.current, delta.dx, Date.now())) {
        stage.reactDragShake();
        showBadgeToast('别晃啦～', 1900);
      }
    });

    const unsubRenderPaused = host?.onRenderPaused?.((paused) => {
      stage.setPaused(paused);
    });

    const unsubPassthrough = host?.onPassthroughChanged?.((enabled) => {
      setPassthroughMode(enabled);
      if (!enabled) setGhosted(false);
    });

    void host?.getPetInfo?.().then((info) => {
      if (typeof info?.passthrough === 'boolean') {
        setPassthroughMode(info.passthrough);
      }
      if (typeof info?.fullscreenHide === 'boolean') {
        setFullscreenHide(info.fullscreenHide);
      }
    }).catch(() => undefined);

    client.startEvents();
    void reloadActiveModel(true);

    return () => {
      window.clearInterval(maskTimer);
      if (badgeTimerRef.current !== null) window.clearTimeout(badgeTimerRef.current);
      if (clickTimerRef.current !== null) window.clearTimeout(clickTimerRef.current);
      if (longPressTimerRef.current !== null) window.clearTimeout(longPressTimerRef.current);
      unsubWs();
      unsubHostStatus?.();
      unsubToggleChat?.();
      unsubQuickAsk?.();
      unsubCursorState?.();
      unsubDragDelta?.();
      unsubRenderPaused?.();
      unsubPassthrough?.();
      client.stopEvents();
      lipSync.destroy();
      stage.destroy();
    };
  }, [host, pushNotice, reloadActiveModel, showBadgeToast]);

  // Pointer hit-testing (alpha mask for WebGL Live2D, DOM hit for chat UI/placeholder), drag, resize & Ctrl+Wheel scale.
  useEffect(() => {
    const onMouseMove = (event: MouseEvent) => {
      if (resizeDragRef.current.active) {
        const dy = event.clientY - resizeDragRef.current.startY;
        const nextH = Math.max(CHAT_MIN_H, Math.min(CHAT_MAX_H, resizeDragRef.current.startH + dy));
        setChatHeight(nextH);
        return;
      }

      if (pointerDownRef.current.active) {
        const dx = event.clientX - pointerDownRef.current.x;
        const dy = event.clientY - pointerDownRef.current.y;
        if (!draggingRef.current && Math.hypot(dx, dy) >= DRAG_THRESHOLD_PX) {
          if (longPressTimerRef.current !== null) {
            window.clearTimeout(longPressTimerRef.current);
            longPressTimerRef.current = null;
          }
          draggingRef.current = true;
          dragMovedRef.current = true;
          setIgnoreMouse(false);
          host?.dragStart?.();
        }
        if (draggingRef.current) {
          host?.dragMove?.();
          return;
        }
      }

      stageRef.current?.focusPoint(event.clientX, event.clientY);

      const topEl = document.elementFromPoint(event.clientX, event.clientY);
      const hitOverlay = Boolean(topEl && topEl.closest('[data-pet-ui="1"]'));
      if (hitOverlay) {
        setIgnoreMouse(false);
        return;
      }

      if (live2dReady && canvasRef.current && hitMaskRef.current) {
        const rect = canvasRef.current.getBoundingClientRect();
        const hitPixels = hitMaskRef.current.hitTest(event.clientX, event.clientY, rect);
        setHoverSprite(hitPixels);
        setIgnoreMouse(!hitPixels);

        // Head-petting gesture: gentle horizontal rubbing over the head zone (scales with bottom crop)
        if (hitPixels && !passthroughRef.current && rect.height > 0) {
          const relY = (event.clientY - rect.top) / rect.height;
          if (detectSpriteZone(relY, effectiveCropRef.current) === 'head') {
            const now = Date.now();
            const rub = headRubRef.current;
            if (now >= rub.cooldownUntil) {
              if (now - rub.windowStart > PET_HEAD_RUB_WINDOW_MS) {
                rub.windowStart = now;
                rub.distance = 0;
                rub.reversals = 0;
                rub.lastDir = 0;
                rub.lastX = event.clientX;
              } else {
                const dx = event.clientX - rub.lastX;
                if (Math.abs(dx) >= 3) {
                  const dir = dx > 0 ? 1 : -1;
                  if (rub.lastDir !== 0 && dir !== rub.lastDir) {
                    rub.reversals += 1;
                  }
                  rub.lastDir = dir;
                  rub.distance += Math.abs(dx);
                  rub.lastX = event.clientX;
                  if (rub.distance >= PET_HEAD_RUB_DISTANCE_PX && rub.reversals >= 1) {
                    rub.cooldownUntil = now + PET_HEAD_COOLDOWN_MS;
                    rub.distance = 0;
                    rub.reversals = 0;
                    stageRef.current?.reactPetHead();
                    showBadgeToast('蹭蹭～', 1600);
                  }
                }
              }
            }
          }
        }
        return;
      }

      const hitPlaceholder = Boolean(topEl && topEl.closest('[data-pet-placeholder="1"]'));
      setHoverSprite(hitPlaceholder);
      setIgnoreMouse(!hitPlaceholder);
    };

    const onMouseUp = () => {
      if (longPressTimerRef.current !== null) {
        window.clearTimeout(longPressTimerRef.current);
        longPressTimerRef.current = null;
      }
      if (resizeDragRef.current.active) {
        resizeDragRef.current.active = false;
      }
      if (!pointerDownRef.current.active) return;
      pointerDownRef.current.active = false;
      if (draggingRef.current) {
        draggingRef.current = false;
        dragShakeRef.current.windowStart = 0;
        dragShakeRef.current.distance = 0;
        dragShakeRef.current.reversals = 0;
        dragShakeRef.current.lastDir = 0;
        host?.dragEnd?.();
      }
    };

    const onMouseLeave = () => {
      if (longPressTimerRef.current !== null) {
        window.clearTimeout(longPressTimerRef.current);
        longPressTimerRef.current = null;
      }
      if (!draggingRef.current && !resizeDragRef.current.active) {
        setHoverSprite(false);
        setIgnoreMouse(true);
      }
    };

    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey || event.deltaY === 0) return;
      event.preventDefault();
      setScale((cur) => {
        const delta = event.deltaY < 0 ? SCALE_WHEEL_STEP : -SCALE_WHEEL_STEP;
        const next = Math.round(Math.max(MIN_SCALE, Math.min(MAX_SCALE, cur + delta)) * 100) / 100;
        if (next !== cur) {
          host?.setScale?.(next);
          showBadgeToast(`立绘大小 · ${Math.round(next * 100)}%`, 1200);
        }
        return next;
      });
    };

    const onContextMenu = (event: MouseEvent) => {
      event.preventDefault();
      setContextDrawer('none');
      setActivePopover(cur => (cur === 'context' ? 'none' : 'context'));
      setIgnoreMouse(false);
    };

    const onWindowMouseDown = (event: MouseEvent) => {
      if (activePopoverRef.current === 'none') return;
      const target = event.target as HTMLElement | null;
      if (target && target.closest('[data-pet-popover="1"]')) return;
      setActivePopover('none');
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (activePopoverRef.current !== 'none') {
          setActivePopover('none');
          return;
        }
        if (chatOpenRef.current) {
          setChatOpen(false);
        }
      }
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mousedown', onWindowMouseDown);
    window.addEventListener('mouseup', onMouseUp);
    window.addEventListener('mouseleave', onMouseLeave);
    window.addEventListener('wheel', onWheel, { passive: false });
    window.addEventListener('contextmenu', onContextMenu);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mousedown', onWindowMouseDown);
      window.removeEventListener('mouseup', onMouseUp);
      window.removeEventListener('mouseleave', onMouseLeave);
      window.removeEventListener('wheel', onWheel);
      window.removeEventListener('contextmenu', onContextMenu);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [host, live2dReady, setIgnoreMouse, showBadgeToast]);

  const handleCharacterMouseDown = (event: React.MouseEvent) => {
    if (event.button !== 0) return;
    pointerDownRef.current = { x: event.clientX, y: event.clientY, active: true };
    dragMovedRef.current = false;
    longPressFiredRef.current = false;
    if (longPressTimerRef.current !== null) {
      window.clearTimeout(longPressTimerRef.current);
    }
    longPressTimerRef.current = window.setTimeout(() => {
      longPressTimerRef.current = null;
      if (!pointerDownRef.current.active || draggingRef.current) return;
      pointerDownRef.current.active = false;
      longPressFiredRef.current = true;
      const now = Date.now();
      if (now >= longPressCooldownUntilRef.current) {
        longPressCooldownUntilRef.current = now + LONG_PRESS_COOLDOWN_MS;
        stageRef.current?.reactCheekPinch();
        showBadgeToast('别戳啦～', 1800);
      }
    }, LONG_PRESS_MS);
  };

  // Exact gesture split from pet_window.py: single-click = pat/react, double-click = toggle chat/half-body.
  // Press-and-hold (550ms) triggers cheek-pinch; rapid drag-shake triggers dizzy reaction (zero conflict with dblclick).
  const handleCharacterClick = () => {
    if (longPressFiredRef.current) {
      longPressFiredRef.current = false;
      return;
    }
    if (dragMovedRef.current) {
      dragMovedRef.current = false;
      return;
    }
    if (clickTimerRef.current !== null) {
      window.clearTimeout(clickTimerRef.current);
    }
    clickTimerRef.current = window.setTimeout(() => {
      clickTimerRef.current = null;
      stageRef.current?.playIntentMotion('tap');
      if (!chatOpenRef.current) {
        showBadgeToast(`● ${assistantName} 在这里`, 1400);
      }
    }, 220);
  };

  const handleCharacterDoubleClick = () => {
    if (longPressTimerRef.current !== null) {
      window.clearTimeout(longPressTimerRef.current);
      longPressTimerRef.current = null;
    }
    if (clickTimerRef.current !== null) {
      window.clearTimeout(clickTimerRef.current);
      clickTimerRef.current = null;
    }
    setChatOpen(open => !open);
  };

  const ingestDroppedOrPastedFiles = useCallback(async (files: File[]) => {
    const client = clientRef.current;
    if (!files.length || !client) return;
    setChatOpen(true);
    const nonImageRefs: string[] = [];

    for (const file of files.slice(0, 6)) {
      const isImage = file.type.startsWith('image/') || IMAGE_EXT_RE.test(file.name);
      if (isImage) {
        if (file.size > MAX_DROP_IMAGE_BYTES) {
          pushNotice({ text: `图片「${file.name}」超过 10MB，无法附带`, tone: 'error' }, 5000);
          continue;
        }
        try {
          const dataUrl = await readFileAsDataUrl(file);
          if (!dataUrl) continue;
          const uploaded = await client.uploadImage(dataUrl, file.name || 'image.png');
          if (uploaded.ok && uploaded.attachment) {
            setPendingAttachments(prev => [...prev.slice(-3), uploaded.attachment!]);
            stageRef.current?.playIntentMotion('tap');
          } else {
            pushNotice({ text: uploaded.error || '图片上传失败', tone: 'error' }, 5000);
          }
        } catch {
          pushNotice({ text: `无法读取图片「${file.name}」`, tone: 'error' }, 5000);
        }
      } else {
        const nativePath = host?.getPathForFile?.(file) || '';
        const label = nativePath.trim() || file.name;
        if (label) nonImageRefs.push(label);
      }
    }

    if (nonImageRefs.length > 0) {
      const snippet = nonImageRefs.map(p => (/\s/.test(p) ? `"${p}"` : p)).join(' ');
      setDraft(prev => (prev.trim() ? `${prev.trim()} ${snippet}` : `请帮我看看这个文件：${snippet}`));
      stageRef.current?.playIntentMotion('tap');
    }
    window.requestAnimationFrame(() => inputRef.current?.focus());
  }, [host, pushNotice]);

  const submitMessage = async (rawText: string) => {
    const text = rawText.trim();
    const attached = pendingAttachments;
    if ((!text && attached.length === 0) || sending || !clientRef.current) return;
    const displayText = text || `（发送了 ${attached.length} 张图片）`;
    setSending(true);
    setDraft('');
    setPendingAttachments([]);
    setLastFailedText(null);
    setWorking(true);
    stageRef.current?.setWorking(true);
    setMessages(prev => [
      ...prev.slice(-19),
      {
        id: ++msgSeqRef.current,
        role: 'user',
        text: displayText,
        createdAt: Date.now(),
        remainingMs: computeBubbleDwellMs(displayText),
      },
    ]);

    const res = await clientRef.current.sendQuickMessage(text, activeSessionRef.current, attached);
    setSending(false);
    if (!res.ok) {
      setWorking(false);
      stageRef.current?.setWorking(false);
      setLastFailedText(text);
      if (attached.length > 0) setPendingAttachments(attached);
      pushNotice({ text: res.error || '发送失败', tone: 'error', actionLabel: '打开模型设置', settingsPage: 'settings' }, 7000);
      return;
    }
    if (res.sessionId) {
      setActiveSessionId(res.sessionId);
    }
  };

  const handleNoticeAction = () => {
    if (!notice) return;
    if (notice.settingsPage) {
      host?.openSettings?.(notice.settingsPage);
    } else {
      host?.openWorkbench?.(notice.sessionId || activeSessionRef.current || undefined);
    }
    setNotice(null);
  };

  const shortStatus = working ? '思考中…' : '就绪';
  const statusTooltip = modelLabel
    ? `${assistantName} · ${shortStatus}（当前模型：${modelLabel}，点击铭牌可快速切换）`
    : `${assistantName} · ${shortStatus}（点击铭牌切换模型）`;

  const availableToggles = model?.profile?.toggles || [];

  const triggerOutfitToggle = (exprName: string) => {
    const isOn = activeToggles.includes(exprName);
    const cmd: CompanionCommand = isOn ? { disable_toggles: [exprName] } : { enable_toggles: [exprName] };
    const result = stageRef.current?.applyCommand(cmd);
    if (result) setActiveToggles(result.activeToggles);
    void clientRef.current?.dispatchControl(cmd);
  };

  const resetOutfits = () => {
    const cmd: CompanionCommand = { reset_toggles: true };
    const result = stageRef.current?.applyCommand(cmd);
    if (result) setActiveToggles(result.activeToggles);
    void clientRef.current?.dispatchControl(cmd);
  };

  const applyScalePreset = (nextScale: number) => {
    setScale(nextScale);
    host?.setScale?.(nextScale);
    void clientRef.current?.dispatchControl({ scale: nextScale });
  };

  const renderInlineModels = () => {
    const choices = chatModels?.choices || [];
    const selectedId = chatModels?.selectedProviderId || '';
    if (choices.length === 0) {
      return <div className="pet-popover-empty">暂无可用聊天模型</div>;
    }
    return (
      <div className="pet-model-list">
        {choices.map((item) => {
          const selected = item.id === selectedId;
          const showProvider = Boolean(item.name && item.name !== item.model);
          return (
            <button
              key={item.id}
              type="button"
              className={'pet-model-row' + (selected ? ' is-selected' : '')}
              onClick={() => void handleSelectModel(item.id)}
            >
              <span className="pet-model-check" aria-hidden="true">{selected ? '✓' : ''}</span>
              <span className="pet-model-name" title={item.model}>{item.model}</span>
              {showProvider && <span className="pet-model-badge">{item.name}</span>}
            </button>
          );
        })}
      </div>
    );
  };

  const showTopBadge = !chatOpen && (Boolean(badgeToast) || hoverSprite);

  const noticeFading = Boolean(
    notice && !notice.sticky && !noticeHover && noticeRemainingMs !== null && noticeRemainingMs <= BUBBLE_FADE_WINDOW_MS,
  );

  return (
    <div
      className={'pet-shell' + (chatOpen ? ' is-chat-open' : '') + (dropActive ? ' is-drop-active' : '')}
      onDragEnter={(e) => {
        if (!Array.from(e.dataTransfer?.types || []).includes('Files')) return;
        e.preventDefault();
        dragDepthRef.current += 1;
        setDropActive(true);
        setIgnoreMouse(false);
      }}
      onDragOver={(e) => {
        if (!Array.from(e.dataTransfer?.types || []).includes('Files')) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
      }}
      onDragLeave={(e) => {
        if (!Array.from(e.dataTransfer?.types || []).includes('Files')) return;
        e.preventDefault();
        dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
        if (dragDepthRef.current === 0) setDropActive(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        dragDepthRef.current = 0;
        setDropActive(false);
        const files = Array.from(e.dataTransfer?.files || []);
        if (files.length > 0) {
          void ingestDroppedOrPastedFiles(files);
        }
      }}
    >
      {/* 1. 消息滚动区（完全透明无框，沉底贴在立绘头顶上方，对齐 chat_panel.py） */}
      <div className="pet-top-area" style={chatOpen ? { height: `${chatHeight}px` } : undefined}>
        {notice && (
          <div
            className={`pet-notice tone-${notice.tone}${noticeFading ? ' is-fading' : ''}`}
            data-pet-ui="1"
            onMouseEnter={() => setNoticeHover(true)}
            onMouseLeave={() => setNoticeHover(false)}
          >
            <button type="button" className="pet-notice-close" aria-label="关闭提醒" onClick={() => setNotice(null)}>×</button>
            <div className="pet-notice-text">{notice.text}</div>
            {notice.actionLabel && (
              <button type="button" className="pet-notice-action" onClick={handleNoticeAction}>
                {notice.actionLabel} →
              </button>
            )}
          </div>
        )}

        {chatOpen && (visibleMessages.length > 0 || streamingReply) && (
          <div
            className="pet-msg-stream"
            data-pet-ui="1"
            aria-label="桌宠对话消息"
            onMouseEnter={() => setStreamHover(true)}
            onMouseLeave={() => setStreamHover(false)}
          >
            <div className="pet-msg-spacer" />
            {visibleMessages.map((msg) => {
              const fading = !showAllHistory && !bubblePaused && msg.remainingMs > 0 && msg.remainingMs <= BUBBLE_FADE_WINDOW_MS;
              const longAssistant = msg.role === 'assistant' && shouldShowWorkbenchJump(msg.text);
              return (
                <div key={msg.id} className={`pet-msg-row role-${msg.role}${fading ? ' is-fading' : ''}`}>
                  <div className="pet-msg-bubble">
                    <div>{msg.text}</div>
                    {longAssistant && (
                      <button
                        type="button"
                        className="pet-msg-workbench-link"
                        onClick={() => host?.openWorkbench?.(activeSessionRef.current || undefined)}
                      >
                        在工作台看全文 →
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
            {streamingReply && (
              <div className="pet-msg-row role-assistant">
                <div className="pet-msg-bubble">{streamingReply}</div>
              </div>
            )}
            <div ref={msgEndRef} />
          </div>
        )}
      </div>

      {/* 2. 立绘区（右对齐锚定右下角；展开聊天按 companionChatBottomCrop 裁切，未配则维持原样） */}
      <div className="pet-sprite-row">
        <div
          className={
            'pet-stage-wrap'
            + (passthroughMode ? ' is-passthrough' : '')
            + (ghosted ? ' is-ghosted' : '')
            + (dropActive ? ' is-drop-target' : '')
          }
          style={{ width: `${stageWidth}px`, height: `${stageVisibleHeight}px` }}
          onMouseDown={handleCharacterMouseDown}
          onClick={handleCharacterClick}
          onDoubleClick={handleCharacterDoubleClick}
        >
          {showTopBadge && (
            <div className="pet-hover-badge">
              {badgeToast || `● ${assistantName}`}
            </div>
          )}

          {dropActive && (
            <div className="pet-drop-hint">松开文件或图片直接发给 {assistantName}</div>
          )}

          <canvas
            ref={canvasRef}
            id="live2d-stage"
            className={'pet-live2d-canvas' + (live2dReady ? ' active' : '')}
            style={{ width: `${stageWidth}px`, height: `${stageVisibleHeight}px` }}
          />

          {!live2dReady && (
            <div
              className={'pet-placeholder' + (working ? ' is-working' : '')}
              data-pet-placeholder="1"
              title={model?.message || '双击开关聊天 · 拖动移动 · Ctrl+滚轮缩放'}
            >
              <img src="/pet/placeholder.png" alt="PersonAI 桌宠" draggable={false} />
            </div>
          )}
        </div>
      </div>

      {/* 右键立绘轻卡片弹层（小巧手风琴风：默认收起不遮脸，点开原地试动作/换装扮） */}
      {activePopover === 'context' && (
        <div className="pet-context-card" data-pet-ui="1" data-pet-popover="1" role="dialog" aria-label="桌宠快捷面板">
          <div className="pet-quick-tiles">
            <button
              type="button"
              className={'pet-quick-tile' + (chatOpen ? ' is-active' : '')}
              onClick={() => {
                setActivePopover('none');
                setChatOpen(v => !v);
              }}
            >
              {chatOpen ? '收起对话' : '展开对话'}
            </button>
            <button
              type="button"
              className="pet-quick-tile"
              onClick={() => {
                setActivePopover('none');
                host?.openWorkbench?.(activeSessionRef.current || undefined);
              }}
            >
              工作台
            </button>
            <button
              type="button"
              className={'pet-quick-tile' + (passthroughMode ? ' is-active' : '')}
              onClick={() => {
                setActivePopover('none');
                host?.setPassthrough?.(!passthroughMode);
              }}
            >
              {passthroughMode ? '穿透中' : '穿透'}
            </button>
          </div>

          <div className="pet-popover-sep" />

          <button
            type="button"
            className="pet-drawer-trigger"
            onClick={() => setContextDrawer(cur => (cur === 'actions' ? 'none' : 'actions'))}
          >
            <span>互动动作</span>
            <span className="pet-drawer-caret">{contextDrawer === 'actions' ? '▾' : '▸'}</span>
          </button>
          {contextDrawer === 'actions' && (
            <div className="pet-chip-grid is-drawer-body">
              {PET_ACTION_CHIPS.map(item => (
                <button
                  key={item.label}
                  type="button"
                  className="pet-chip"
                  onClick={() => {
                    stageRef.current?.applyCommand(item.cmd);
                  }}
                >
                  {item.label}
                </button>
              ))}
            </div>
          )}

          {availableToggles.length > 0 && (
            <>
              <button
                type="button"
                className="pet-drawer-trigger"
                onClick={() => setContextDrawer(cur => (cur === 'outfits' ? 'none' : 'outfits'))}
              >
                <span>装扮配件</span>
                <span className="pet-drawer-meta">{availableToggles.length}</span>
                <span className="pet-drawer-caret">{contextDrawer === 'outfits' ? '▾' : '▸'}</span>
              </button>
              {contextDrawer === 'outfits' && (
                <div className="pet-drawer-stack">
                  <div className="pet-chip-grid">
                    {availableToggles.slice(0, 12).map((expr) => {
                      const active = activeToggles.includes(expr);
                      return (
                        <button
                          key={expr}
                          type="button"
                          className={'pet-chip' + (active ? ' is-active' : '')}
                          onClick={() => triggerOutfitToggle(expr)}
                        >
                          {active ? `${expr} ✓` : expr}
                        </button>
                      );
                    })}
                  </div>
                  <button type="button" className="pet-popover-link" onClick={resetOutfits}>
                    恢复默认装扮
                  </button>
                </div>
              )}
            </>
          )}

          <button
            type="button"
            className="pet-drawer-trigger"
            onClick={() => setContextDrawer(cur => (cur === 'prefs' ? 'none' : 'prefs'))}
          >
            <span>显示与偏好</span>
            <span className="pet-drawer-meta">{Math.round(scale * 100)}%</span>
            <span className="pet-drawer-caret">{contextDrawer === 'prefs' ? '▾' : '▸'}</span>
          </button>
          {contextDrawer === 'prefs' && (
            <div className="pet-drawer-stack">
              <div className="pet-chip-grid is-two-col">
                <button
                  type="button"
                  className={'pet-chip' + (halfBodyDock ? ' is-active' : '')}
                  onClick={() => {
                    const next = !halfBodyDock;
                    setHalfBodyDock(next);
                    void clientRef.current?.dispatchControl({ half_body_dock: next });
                  }}
                >
                  半身贴底
                </button>
                <button
                  type="button"
                  className={'pet-chip' + (fullscreenHide ? ' is-active' : '')}
                  onClick={() => {
                    const next = !fullscreenHide;
                    setFullscreenHide(next);
                    host?.setFullscreenHide?.(next);
                  }}
                >
                  全屏隐藏
                </button>
              </div>
              <div className="pet-scale-row">
                {PET_SCALE_PRESETS.map((preset) => {
                  const active = Math.abs(scale - preset) < 0.04;
                  return (
                    <button
                      key={preset}
                      type="button"
                      className={'pet-scale-chip' + (active ? ' is-active' : '')}
                      onClick={() => applyScalePreset(preset)}
                    >
                      {Math.round(preset * 100)}%
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="pet-popover-sep" />
          <div className="pet-card-foot-row">
            <button
              type="button"
              className="pet-card-row is-centered"
              onClick={() => {
                setActivePopover('none');
                host?.openSettings?.('appearance');
              }}
            >
              桌宠形象
            </button>
            <button
              type="button"
              className="pet-card-row is-centered"
              onClick={() => {
                setActivePopover('none');
                host?.openSettings?.('general');
              }}
            >
              设置…
            </button>
          </div>
          <div className="pet-card-foot-row">
            <button
              type="button"
              className="pet-card-row is-centered"
              onClick={() => {
                setActivePopover('none');
                host?.hidePet?.();
              }}
            >
              隐藏桌宠
            </button>
            <button
              type="button"
              className="pet-card-row is-centered is-danger"
              onClick={() => {
                setActivePopover('none');
                host?.quitApp?.();
              }}
            >
              退出
            </button>
          </div>
        </div>
      )}

      {/* 3. 页脚：二次元对话框 / Galgame 铭牌风（点铭牌直接切模型 + 圆形微钮 + 一体化对话底板） */}
      {chatOpen && (
        <div className="pet-footer" data-pet-ui="1">
          <div className="pet-vn-header">
            <div className="pet-nameplate-wrap" data-pet-popover="1">
              <button
                type="button"
                className={'pet-nameplate' + (working ? ' is-working' : '') + (activePopover === 'model' ? ' is-open' : '')}
                title={statusTooltip}
                onClick={() => {
                  const next: ActivePopover = activePopover === 'model' ? 'none' : 'model';
                  setActivePopover(next);
                  if (next === 'model') void refreshChatModels();
                }}
              >
                <span className="pet-nameplate-dot" aria-hidden="true" />
                <span className="pet-nameplate-name">{assistantName}</span>
                <span className="pet-nameplate-sep" aria-hidden="true">·</span>
                <span className="pet-nameplate-state">{shortStatus}</span>
                <span className="pet-nameplate-caret" aria-hidden="true">▾</span>
              </button>

              {activePopover === 'model' && (
                <div className="pet-popover-card is-left" role="menu" aria-label="切换默认模型">
                  <div className="pet-popover-section">切换模型</div>
                  {renderInlineModels()}
                  <div className="pet-popover-sep" />
                  <button
                    type="button"
                    className="pet-card-row"
                    onClick={() => {
                      setActivePopover('none');
                      host?.openSettings?.('models');
                    }}
                  >
                    模型设置…
                  </button>
                </div>
              )}
            </div>
            <span className="pet-status-spacer" />
            <div className="pet-vn-actions">
              {lastFailedText && (
                <button
                  type="button"
                  className="pet-pill-btn is-retry"
                  onClick={() => void submitMessage(lastFailedText)}
                >
                  重试
                </button>
              )}
              <button
                type="button"
                className={'pet-icon-btn' + (showAllHistory ? ' is-active' : '')}
                title={showAllHistory ? '仅显示最近消息' : '展开较早的消息，之后可在消息区滚动查看'}
                aria-label={showAllHistory ? '仅显示最近消息' : '展开历史消息'}
                onClick={() => setShowAllHistory(v => !v)}
              >
                {showAllHistory ? '↓' : '↑'}
              </button>
              <div className="pet-more-wrap" data-pet-popover="1">
                <button
                  type="button"
                  className={'pet-icon-btn' + (activePopover === 'more' ? ' is-active' : '')}
                  title="切换模型、工作台续聊与设置"
                  aria-label="更多操作"
                  onClick={() => {
                    const next: ActivePopover = activePopover === 'more' ? 'none' : 'more';
                    setActivePopover(next);
                    if (next === 'more') void refreshChatModels();
                  }}
                >
                  •••
                </button>
                {activePopover === 'more' && (
                  <div className="pet-popover-card is-right" role="menu" aria-label="对话更多操作">
                    <div className="pet-popover-section">切换模型</div>
                    {renderInlineModels()}
                    <div className="pet-popover-sep" />
                    <button
                      type="button"
                      className="pet-card-row"
                      onClick={() => {
                        setActivePopover('none');
                        host?.openWorkbench?.(activeSessionRef.current || undefined);
                      }}
                    >
                      在工作台继续对话
                    </button>
                    <button
                      type="button"
                      className="pet-card-row is-danger"
                      disabled={messages.length === 0 || working}
                      onClick={() => {
                        setActivePopover('none');
                        setMessages([]);
                        setActiveSessionId(null);
                      }}
                    >
                      清空当前对话
                    </button>
                    <div className="pet-popover-sep" />
                    <button
                      type="button"
                      className="pet-card-row"
                      onClick={() => {
                        setActivePopover('none');
                        host?.openSettings?.('general');
                      }}
                    >
                      设置…
                    </button>
                  </div>
                )}
              </div>
              <button
                type="button"
                className="pet-icon-btn"
                title="收起聊天框，回到全身立绘（双击立绘可再打开）"
                aria-label="收起对话"
                onClick={() => setChatOpen(false)}
              >
                ×
              </button>
            </div>
          </div>

          <div className="pet-dialog-box">
            {pendingAttachments.length > 0 && (
              <div className="pet-attachment-row">
                {pendingAttachments.map(att => (
                  <span key={att.id} className="pet-attachment-pill" title={att.name}>
                    {att.previewUrl && <img src={att.previewUrl} alt={att.name} className="pet-attachment-thumb" />}
                    <span className="pet-attachment-name">{att.name}</span>
                    <button
                      type="button"
                      className="pet-attachment-remove"
                      aria-label={`移除 ${att.name}`}
                      onClick={() => setPendingAttachments(prev => prev.filter(item => item.id !== att.id))}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}

            <form
              className="pet-input-bar"
              onSubmit={(e) => {
                e.preventDefault();
                void submitMessage(draft);
              }}
            >
              <textarea
                ref={inputRef}
                rows={1}
                value={draft}
                onFocus={() => setInputFocused(true)}
                onBlur={() => setInputFocused(false)}
                onChange={e => setDraft(e.target.value)}
                onPaste={(e) => {
                  const items = Array.from(e.clipboardData?.items || []);
                  const imageFiles = items
                    .filter(item => item.kind === 'file' && item.type.startsWith('image/'))
                    .map(item => item.getAsFile())
                    .filter((f): f is File => Boolean(f));
                  if (imageFiles.length > 0) {
                    e.preventDefault();
                    void ingestDroppedOrPastedFiles(imageFiles);
                  }
                }}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === 'Escape') {
                    e.preventDefault();
                    setChatOpen(false);
                    return;
                  }
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void submitMessage(draft);
                  }
                }}
                placeholder="和你的 AI 搭档说点什么…"
                disabled={sending}
              />
              <button
                type="button"
                className="pet-mic-btn"
                title="语音输入请先在设置中配置语音"
                onClick={() => host?.openSettings?.('speech')}
                aria-label="语音输入设置"
              >
                🎙
              </button>
              <button
                type="submit"
                className="pet-arrow-send"
                title="发送（Enter）"
                disabled={sending || (!draft.trim() && pendingAttachments.length === 0)}
                aria-label="发送"
              >
                ↑
              </button>
            </form>
          </div>

          <div
            className="pet-resize-handle"
            title="上下拖动调整对话区高度"
            onMouseDown={(e) => {
              if (e.button !== 0) return;
              resizeDragRef.current = { active: true, startY: e.clientY, startH: chatHeight };
              setIgnoreMouse(false);
            }}
          >
            <span />
          </div>
        </div>
      )}
    </div>
  );
}
