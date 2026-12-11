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
  type PetThemeSnapshot,
} from './types';

const DRAG_THRESHOLD_PX = 6;
const HALF_BODY_DOCK_CROP = 0.42;
const SCALE_WHEEL_STEP = 0.08;
const MIN_SCALE = 0.65;
const MAX_SCALE = 1.60;
const SPRITE_BASE_W = 220;
const SPRITE_BASE_FULL_H = 320;
const BUBBLE_FADE_MS = 10_000;
const CHAT_DEFAULT_H = 170;
const CHAT_MIN_H = 110;
const CHAT_MAX_H = 380;

type QuickChatMsg = {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  createdAt: number;
};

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
  const brandLine = theme?.brandLine || (dark ? '#2e4772' : '#bfd6fb');
  root.style.setProperty('--pet-bg', dark ? '#181b22' : '#ffffff');
  root.style.setProperty('--pet-bg-soft', dark ? '#20242e' : '#f4f6fa');
  root.style.setProperty('--pet-hover', dark ? '#252a36' : '#f1f4f9');
  root.style.setProperty('--pet-border', dark ? '#2e3442' : '#d8dee8');
  root.style.setProperty('--pet-ink', dark ? '#eceef4' : '#181b22');
  root.style.setProperty('--pet-muted', dark ? '#868e9f' : '#727a8a');
  root.style.setProperty('--pet-brand', brand);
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
  const [live2dReady, setLive2dReady] = useState(false);
  const [halfBodyDock, setHalfBodyDock] = useState(false);
  const [scale, setScale] = useState(1.0);
  const [working, setWorking] = useState(false);
  const [lastFailedText, setLastFailedText] = useState<string | null>(null);
  const [hoverSprite, setHoverSprite] = useState(false);
  const [badgeToast, setBadgeToast] = useState<string | null>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [chatHeight, setChatHeight] = useState(CHAT_DEFAULT_H);
  const [showAllHistory, setShowAllHistory] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<QuickChatMsg[]>([]);
  const [streamingReply, setStreamingReply] = useState('');
  const [nowTick, setNowTick] = useState(() => Date.now());
  const [notice, setNotice] = useState<PetBubble | null>(null);

  const activeSessionRef = useRef<string | null>(null);
  activeSessionRef.current = activeSessionId;
  const chatOpenRef = useRef(false);
  chatOpenRef.current = chatOpen;
  const streamTextRef = useRef('');
  const noticeTimerRef = useRef<number | null>(null);
  const badgeTimerRef = useRef<number | null>(null);
  const clickTimerRef = useRef<number | null>(null);
  const noticeSeqRef = useRef(0);
  const msgSeqRef = useRef(0);
  const ignoreMouseRef = useRef(true);
  const draggingRef = useRef(false);
  const pointerDownRef = useRef<{ x: number; y: number; active: boolean }>({ x: 0, y: 0, active: false });
  const dragMovedRef = useRef(false);
  const resizeDragRef = useRef<{ active: boolean; startY: number; startH: number }>({
    active: false,
    startY: 0,
    startH: CHAT_DEFAULT_H,
  });
  const modelKeyRef = useRef<string>('');

  const effectiveCrop = useMemo(
    () => resolveEffectiveBottomCrop(chatOpen, model?.bottomCrop ?? 0, model?.chatBottomCrop ?? null, halfBodyDock),
    [chatOpen, halfBodyDock, model?.bottomCrop, model?.chatBottomCrop],
  );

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

  const pushNotice = useCallback((next: Omit<PetBubble, 'id'>, durationMs = 7000) => {
    const id = ++noticeSeqRef.current;
    setNotice({ ...next, id });
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    if (!next.sticky && durationMs > 0) {
      noticeTimerRef.current = window.setTimeout(() => {
        setNotice(current => (current && current.id === id ? null : current));
      }, durationMs);
    }
  }, []);

  const setIgnoreMouse = useCallback((next: boolean) => {
    const effective = draggingRef.current || resizeDragRef.current.active ? false : next;
    if (ignoreMouseRef.current === effective) return;
    ignoreMouseRef.current = effective;
    host?.setIgnoreMouse?.(effective);
  }, [host]);

  const reloadActiveModel = useCallback(async (force = false) => {
    const client = clientRef.current;
    const stage = stageRef.current;
    if (!client || !stage) return;

    const [desc, chatModel] = await Promise.all([
      client.fetchActiveModel(),
      client.fetchCurrentChatModelLabel(),
    ]);
    if (chatModel) setModelLabel(chatModel);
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

  // Refresh bubble fade timer while recent messages exist (matches CHAT_BUBBLE_TIMEOUT_MS = 10s).
  useEffect(() => {
    if (!chatOpen || showAllHistory || messages.length === 0) return;
    const timer = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [chatOpen, showAllHistory, messages.length]);

  const visibleMessages = useMemo(() => {
    if (showAllHistory) return messages;
    return messages.filter(m => nowTick - m.createdAt < BUBBLE_FADE_MS);
  }, [messages, nowTick, showAllHistory]);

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
      setMoreMenuOpen(false);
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
      onLoaded: (desc, activeToggles) => {
        setLive2dReady(true);
        void client.reportCapabilities({
          available: true,
          live2d: true,
          model_name: desc.name,
          emotions: desc.profile?.emotions || [],
          expressions: desc.profile?.expressions || [],
          toggles: desc.profile?.toggles || [],
          active_toggles: activeToggles,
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
            setNowTick(Date.now());
            setMessages(prev => [
              ...prev.slice(-19),
              { id: ++msgSeqRef.current, role: 'assistant', text: finalReply, createdAt: Date.now() },
            ]);
            if (!chatOpenRef.current) {
              showBadgeToast(trimNotice(finalReply, 42), 3600);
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

    client.startEvents();
    void reloadActiveModel(true);

    return () => {
      window.clearInterval(maskTimer);
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
      if (badgeTimerRef.current !== null) window.clearTimeout(badgeTimerRef.current);
      if (clickTimerRef.current !== null) window.clearTimeout(clickTimerRef.current);
      unsubWs();
      unsubHostStatus?.();
      unsubToggleChat?.();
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
        return;
      }

      const hitPlaceholder = Boolean(topEl && topEl.closest('[data-pet-placeholder="1"]'));
      setHoverSprite(hitPlaceholder);
      setIgnoreMouse(!hitPlaceholder);
    };

    const onMouseUp = () => {
      if (resizeDragRef.current.active) {
        resizeDragRef.current.active = false;
      }
      if (!pointerDownRef.current.active) return;
      pointerDownRef.current.active = false;
      if (draggingRef.current) {
        draggingRef.current = false;
        host?.dragEnd?.();
      }
    };

    const onMouseLeave = () => {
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
      host?.showContextMenu?.();
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && chatOpenRef.current) {
        setChatOpen(false);
      }
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
    window.addEventListener('mouseleave', onMouseLeave);
    window.addEventListener('wheel', onWheel, { passive: false });
    window.addEventListener('contextmenu', onContextMenu);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousemove', onMouseMove);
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
  };

  // Exact gesture split from pet_window.py: single-click = pat/react, double-click = toggle chat.
  const handleCharacterClick = () => {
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
    if (clickTimerRef.current !== null) {
      window.clearTimeout(clickTimerRef.current);
      clickTimerRef.current = null;
    }
    setChatOpen(open => !open);
  };

  const submitMessage = async (rawText: string) => {
    const text = rawText.trim();
    if (!text || sending || !clientRef.current) return;
    setSending(true);
    setDraft('');
    setLastFailedText(null);
    setWorking(true);
    stageRef.current?.setWorking(true);
    setNowTick(Date.now());
    setMessages(prev => [...prev.slice(-19), { id: ++msgSeqRef.current, role: 'user', text, createdAt: Date.now() }]);

    const res = await clientRef.current.sendQuickMessage(text, activeSessionRef.current);
    setSending(false);
    if (!res.ok) {
      setWorking(false);
      stageRef.current?.setWorking(false);
      setLastFailedText(text);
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

  const statusText = working
    ? '思考中…'
    : modelLabel
      ? `就绪 · ${modelLabel}`
      : '就绪';

  const showTopBadge = !chatOpen && (Boolean(badgeToast) || hoverSprite);

  return (
    <div className={'pet-shell' + (chatOpen ? ' is-chat-open' : '')}>
      {/* 1. 消息滚动区（完全透明无框，沉底贴在立绘头顶上方，对齐 chat_panel.py） */}
      <div className="pet-top-area" style={chatOpen ? { height: `${chatHeight}px` } : undefined}>
        {notice && (
          <div className={`pet-notice tone-${notice.tone}`} data-pet-ui="1">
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
          <div className="pet-msg-stream" data-pet-ui="1" aria-label="桌宠对话消息">
            <div className="pet-msg-spacer" />
            {visibleMessages.map(msg => (
              <div key={msg.id} className={`pet-msg-row role-${msg.role}`}>
                <div className="pet-msg-bubble">{msg.text}</div>
              </div>
            ))}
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
          className="pet-stage-wrap"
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

      {/* 3. 页脚（完全 1:1 复刻 chat_panel.py：状态胶囊行 + 圆润胶囊输入条 + 拖拽手柄） */}
      {chatOpen && (
        <div className="pet-footer" data-pet-ui="1">
          <div className="pet-status-row">
            <span className="pet-status-pill" title={statusText}>{statusText}</span>
            <span className="pet-status-spacer" />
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
              className="pet-pill-btn"
              title="显示较早的消息，之后可以在消息区滚动查看"
              onClick={() => setShowAllHistory(v => !v)}
            >
              {showAllHistory ? '↓ 仅最近' : '↑ 展开'}
            </button>
            <div className="pet-more-wrap">
              <button
                type="button"
                className="pet-pill-btn"
                title="工作台续聊、清空与设置"
                onClick={() => setMoreMenuOpen(v => !v)}
              >
                •••
              </button>
              {moreMenuOpen && (
                <div className="pet-more-menu" role="menu">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMoreMenuOpen(false);
                      host?.openWorkbench?.(activeSessionRef.current || undefined);
                    }}
                  >
                    在工作台继续对话
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    disabled={messages.length === 0 || working}
                    onClick={() => {
                      setMoreMenuOpen(false);
                      setMessages([]);
                      setActiveSessionId(null);
                    }}
                  >
                    清空当前对话
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMoreMenuOpen(false);
                      const next = !halfBodyDock;
                      setHalfBodyDock(next);
                      void clientRef.current?.dispatchControl({ half_body_dock: next });
                    }}
                  >
                    {halfBodyDock ? '✓ 半身贴底' : '半身贴底'}
                  </button>
                  <div className="pet-more-sep" />
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMoreMenuOpen(false);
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
              className="pet-pill-btn"
              title="收起聊天框，回到全身立绘（双击立绘可再打开）"
              onClick={() => setChatOpen(false)}
            >
              收起
            </button>
          </div>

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
              onChange={e => setDraft(e.target.value)}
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
              disabled={sending || !draft.trim()}
              aria-label="发送"
            >
              ↑
            </button>
          </form>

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
