import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { AgentSessionCard, Helper } from '../types';
import type { ChatItem } from '../lib/chat';
import {
  acceptanceLabel,
  acceptanceState,
  acceptanceTone,
  clockTime,
  compact,
  sessionKindLabel,
  sessionStatusLabel,
  sessionTone,
} from '../lib/derive';
import { stageActivityLabel, type StageSync } from '../lib/stage';
import { BubbleAvatar } from './PetAvatar';

// 中栏：用户委托、能力帮手过程和主桌宠统一交付。
export function ChatView(props: {
  executionPanel?: ReactNode;
  card: AgentSessionCard | null;
  items: ChatItem[];
  stage: StageSync;
  helpers: Helper[];
  detailLoading: boolean;
  pinned: boolean;
  followLatest: boolean;
  onToggleFollow: () => void;
  hasRunningElsewhere: boolean;
  onBackToLive: () => void;
  onStop: () => void;
  stopBusy: boolean;
  cancellable: boolean;
  onRetryAsTask: () => void;
  retryBusy: boolean;
  onOpenComposer: () => void;
  bridgeReady: boolean;
  unreadCount: number;
  readThroughVersion: number;
  onMarkSeen: (version: number) => void;
}) {
  const {
    card,
    items,
    stage,
    helpers,
    detailLoading,
    pinned,
    followLatest,
    onToggleFollow,
    hasRunningElsewhere,
    onBackToLive,
    onStop,
    stopBusy,
    cancellable,
    onRetryAsTask,
    retryBusy,
    onOpenComposer,
    bridgeReady,
    unreadCount,
    readThroughVersion,
    onMarkSeen,
  } = props;

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickBottomRef = useRef(true);
  const previousCardIdRef = useRef<string | null>(null);
  const [atBottom, setAtBottom] = useState(true);

  // 贴底跟随:用户在底部附近才自动滚,翻历史时不打扰
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (previousCardIdRef.current !== (card?.id || null)) {
      previousCardIdRef.current = card?.id || null;
      stickBottomRef.current = true;
      setAtBottom(true);
    }
    if (stickBottomRef.current) {
      el.scrollTop = el.scrollHeight;
      setAtBottom(true);
      onMarkSeen(readThroughVersion);
    }
  }, [items, card?.id, onMarkSeen, readThroughVersion]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
    stickBottomRef.current = bottom;
    setAtBottom(bottom);
    if (bottom) onMarkSeen(readThroughVersion);
  };

  const scrollToLatest = () => {
    const el = scrollRef.current;
    if (!el) return;
    stickBottomRef.current = true;
    setAtBottom(true);
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    onMarkSeen(readThroughVersion);
  };

  if (!card) {
    return (
      <main className="chat-pane">
        <div className="welcome">
          <div className="welcome-emoji">🌸</div>
          <div className="welcome-title">欢迎来到桌宠空间</div>
          <div className="welcome-copy">
            告诉桌宠你想做什么，它会使用可用工具处理委托；
            <br />
            在这里查看执行进度、交付结果和验收记录。
          </div>
          <div className="welcome-actions">
            <button className="toolbar-btn primary" onClick={onOpenComposer} disabled={!bridgeReady}>
              ＋ 发起委托
            </button>
          </div>
        </div>
      </main>
    );
  }

  const helperById = new Map(helpers.map((h) => [h.id, h]));
  const singleAgentSession = ['agent', 'task'].includes(card.kind);
  const activityLabel = stageActivityLabel(card.kind, stage);

  return (
    <main className="chat-pane">
      <header className="chat-head">
        <div className="chat-head-main">
          <div className="chat-title">{compact(card.title || card.topic || '未命名讨论', 24)}</div>
          <div className="chat-meta">
            {singleAgentSession
              ? `${sessionKindLabel(card.kind)} · ${activityLabel}`
              : `${card.participantCount} 个能力帮手 · 第 ${stage.round} 轮 · ${activityLabel}`}
            {detailLoading ? ' · 同步中…' : ''}
          </div>
        </div>
        <span className={`state-pill ${sessionTone(card.status)}`}>
          {sessionStatusLabel(card.status, card.kind)}
        </span>
        {acceptanceState(card) && (
          <span className={`state-pill ${acceptanceTone(acceptanceState(card))}`} title="验收状态">
            {acceptanceLabel(acceptanceState(card))}
          </span>
        )}
        <button
          className={`toolbar-btn tiny follow-toggle ${followLatest ? 'active' : ''}`.trim()}
          onClick={onToggleFollow}
          aria-pressed={followLatest}
        >
          {followLatest ? '跟随最新' : '已固定'}
        </button>
        {pinned && hasRunningElsewhere && (
          <button className="toolbar-btn tiny" onClick={onBackToLive}>
            回到进行中
          </button>
        )}
        {cancellable && (
          <button className="toolbar-btn tiny danger" onClick={onStop} disabled={stopBusy}>
            {stopBusy
              ? '停止中…'
              : singleAgentSession
                ? '停止执行'
                : '停止协作'}
          </button>
        )}
      </header>

      {props.executionPanel && <div className="execution-panels">{props.executionPanel}</div>}

      <div className="chat-scroll" ref={scrollRef} onScroll={onScroll}>
        {!atBottom && unreadCount > 0 && (
          <button className="new-message-jump" onClick={scrollToLatest}>
            {unreadCount > 99 ? '99+' : unreadCount} 条新消息
          </button>
        )}
        <div className="chat-stream">
          {items.map((item) => {
            if (item.type === 'time') {
              return (
                <div key={item.id} className="time-divider">
                  <span>{item.label}</span>
                </div>
              );
            }
            if (item.type === 'system') {
              return (
                <div key={item.id} className="system-notice">
                  <span>📣 {item.text || '主桌宠调度'}</span>
                </div>
              );
            }
            if (item.type === 'activity') {
              const icons = {
                subtask: '▣',
                handoff: '⇢',
                command: '⌁',
                resource: '▤',
              };
              return (
                <div
                  key={item.id}
                  className={`activity-event ${item.activityKind} ${item.tone}`.trim()}
                  title={item.uri || undefined}
                >
                  <span className="activity-icon">{icons[item.activityKind]}</span>
                  <span className="activity-main">
                    <span className="activity-title">{item.title}</span>
                    <span className="activity-detail">{item.detail}</span>
                  </span>
                  <span className={`state-pill ${item.tone}`}>{item.statusLabel}</span>
                  <span className="msg-time">{clockTime(item.time)}</span>
                </div>
              );
            }
            if (item.type === 'mine') {
              return (
                <div key={item.id} className="msg-row mine">
                  <div className="msg-col">
                    <div className="bubble mine">{item.text}</div>
                    <div className="msg-time right">{clockTime(item.time)}</div>
                  </div>
                </div>
              );
            }
            if (item.type === 'summary') {
              return (
                <div key={item.id} className="msg-row center">
                  <div className="summary-msg">
                    <div className="summary-msg-head">✨ 主桌宠交付</div>
                    {item.sections.map((s, i) => (
                      <div key={`${s.label}-${i}`} className="summary-msg-section">
                        <span className="summary-msg-label">{s.label}</span>
                        <span className="summary-msg-body">{s.body}</span>
                      </div>
                    ))}
                  </div>
                </div>
              );
            }
            if (item.type === 'error') {
              return (
                <div key={item.id} className="msg-row center">
                  <div className="error-msg">
                    <div className="error-msg-head">⚠️ 任务中断</div>
                    <div className="error-msg-body">{item.text}</div>
                    <button
                      className="toolbar-btn tiny"
                      onClick={onRetryAsTask}
                      disabled={retryBusy || !bridgeReady}
                    >
                      {retryBusy ? '放回中…' : '重新放回委托箱'}
                    </button>
                  </div>
                </div>
              );
            }
            // member bubble
            const helper = helperById.get(item.agentId);
            return (
              <div key={item.id} className={`msg-row ${item.failed ? 'failed' : ''}`.trim()}>
                <BubbleAvatar
                  id={item.agentId}
                  emoji={item.agentId === 'pet' ? '🎀' : undefined}
                  tint={item.tint}
                  avatarUrl={helper?.avatarUrl}
                />
                <div className="msg-col">
                  <div className="msg-name">{item.name}</div>
                  <div className={`bubble ${item.streaming ? 'streaming' : ''} ${item.failed ? 'failed' : ''}`.trim()}>
                    {item.toolText && !item.text ? (
                      <span className="tool-call" aria-label="正在调用工具">
                        🔧 {item.toolText}
                      </span>
                    ) : item.thinking && !item.text ? (
                      <span className="typing-dots" aria-label="正在输入">
                        <i /><i /><i />
                      </span>
                    ) : (
                      <>
                        {item.text}
                        {item.streaming && <span className="caret">▌</span>}
                      </>
                    )}
                  </div>
                  {!item.streaming && item.time && (
                    <div className="msg-time">{clockTime(item.time)}</div>
                  )}
                </div>
              </div>
            );
          })}
          {!items.length && (
            <div className="empty-copy chat-empty">
              {detailLoading ? '正在读取这场会话…' : '还没有消息。开始执行后会在这里更新。'}
            </div>
          )}
        </div>
      </div>
    </main>
  );
}
