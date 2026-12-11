import { Fragment, memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { AgentPendingInteraction, AgentSessionCard, InteractionDecision } from '../types';
import { InteractionCard } from './InteractionCard';
import { QuestionCard } from './QuestionCard';
import { TurnAttemptCard } from './TurnAttemptCard';
import type { RecoveryActionKind } from '../lib/review-cards';
import { groupConversationItems, turnSlots, type ChatItem, type ChatMemberItem, type ProcessRecord } from '../lib/chat';
import type { TurnRecords } from './ToolExecutionPanel';
import { clockTime, sessionStatusLabel, sessionTone } from '../lib/derive';
import { stageActivityLabel, type StageSync } from '../lib/stage';
import { MessageContent } from './MessageContent';
import { MessageImages } from './MessageImages';
import { TurnFileChanges } from './TurnFileChanges';
import { TurnDeliverables } from './ArtifactPanel';
import type { LoadMessageImage, TaskBridgeClient } from '../bridge/types';
import type { Artifact, ArtifactPage, DurationEstimate } from '../types';

function elapsedSince(iso: string | undefined, now: number): string {
  const start = iso ? new Date(iso).getTime() : NaN;
  if (Number.isNaN(start)) return '';
  const seconds = Math.max(0, Math.floor((now - start) / 1000));
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`;
}

function remainingDuration(estimate: DurationEstimate | undefined, startedAt: string | undefined, now: number): string {
  const start = startedAt ? Date.parse(startedAt) : NaN;
  if (!estimate || !Number.isFinite(start) || estimate.sampleCount < 5 ||
      !Number.isFinite(estimate.lowerMs) || !Number.isFinite(estimate.upperMs) ||
      estimate.lowerMs <= 0 || estimate.upperMs < estimate.lowerMs) return '';
  const elapsed = Math.max(0, now - start);
  if (elapsed >= estimate.upperMs) return '本次比以往更久';
  const remaining = estimate.upperMs - elapsed;
  const unit = remaining >= 60000 ? 60000 : 1000;
  const suffix = unit === 60000 ? '分钟' : '秒';
  const lower = Math.max(0, Math.ceil((estimate.lowerMs - elapsed) / unit));
  const upper = Math.ceil(remaining / unit);
  return lower > 0 && lower < upper ? `预计还需 ${lower}～${upper} ${suffix}`
    : `预计还需 ${upper} ${suffix}内`;
}

// A live reply says right away that it is working, and for how long:
// "已处理 3s · 思考中", "已处理 12s · 正在运行命令…", "已处理 9s · 等待你确认".
export function LiveProgress({ startedAt, activity, durationEstimate, now }: {
  startedAt?: string; activity?: string; durationEstimate?: DurationEstimate; now?: number;
}) {
  const [tick, setTick] = useState(() => Date.now());
  useEffect(() => {
    if (now !== undefined) return;
    const timer = setInterval(() => setTick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [now]);
  const clock = now ?? tick;
  const elapsed = elapsedSince(startedAt, clock);
  const remaining = remainingDuration(durationEstimate, startedAt, clock);
  return <div className="live-progress" role="status">
    <span>{elapsed ? `已处理 ${elapsed}` : '已收到'}</span>
    {activity && <span className="live-activity">{activity}</span>}
    {remaining && <span className="live-estimate" title={`按同任务近 ${durationEstimate?.sampleCount} 次成功运行估算`}>{remaining}</span>}
  </div>;
}

const WELCOME_PROMPTS = [
  {
    badge: '交互卡片',
    label: '生成可视化状态简报',
    hint: '直接用内联交互卡片展示图表、清单或对比表',
    prompt: '请帮我用交互式 HTML 卡片（show_widget）做一个今日工作看板示例，包含待办进度、耗时分布和可勾选清单。',
  },
  {
    badge: '项目代码',
    label: '梳理当前工作区结构',
    hint: '扫描目录并给出核心模块职责与入口说明',
    prompt: '帮我快速梳理当前工作区的目录结构与核心模块职责。',
  },
  {
    badge: '文件交付',
    label: '整理资料并生成文档',
    hint: '支持写入审批、交付物核验与一键撤销改动',
    prompt: '请先列出当前工作区的文件，帮我整理一份简明项目说明并保存为 deliverables/overview.md。',
  },
  {
    badge: '问题排查',
    label: '粘贴报错定位根因',
    hint: '分析堆栈原因，给出最小可验证修复方案',
    prompt: '帮我分析并定位这个报错的原因，并给出最小修复方案：\n',
  },
];

function MessageCopyBtn({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    if (!text) return;
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(text).then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      }).catch(() => {});
    }
  };
  return (
    <button type="button" className={`msg-action-btn${copied ? ' copied' : ''}`} onClick={copy} title="复制全文">
      {copied ? '已复制' : '复制'}
    </button>
  );
}

const AssistantMessage = memo(function AssistantMessage(item: ChatMemberItem & { assistantName: string; showProgress: boolean }) {
  // 当 TurnProcess 已接管本轮实时进度且正文尚未出字时，不渲染悬空的空名字头。
  if (item.streaming && !item.text && !item.showProgress && !item.toolText) return null;
  return <div className={`msg-row assistant-message${item.failed ? ' failed' : ''}`}>
    <div className="msg-col">
      <div className="msg-name"><span className="assistant-dot" aria-hidden="true" />{item.agentId === 'pet' ? item.assistantName : item.name || item.assistantName}</div>
      {item.streaming && item.showProgress && <LiveProgress startedAt={item.startedAt} activity={item.activity} durationEstimate={item.durationEstimate} />}
      <div className={`bubble${item.streaming ? ' streaming' : ''}${item.failed ? ' failed' : ''}`}>
        {item.streaming && !item.text ? null
          : item.toolText && !item.text ? <span className="tool-call" aria-label="正在调用工具">{item.toolText}</span>
          : item.thinking && !item.text ? <span className="typing-dots" aria-label="正在处理"><i /><i /><i /></span>
          : <><MessageContent text={item.text} />{item.streaming && <span className="caret">▌</span>}</>}
      </div>
      {!item.streaming && (item.time || item.text) && (
        <div className="msg-foot">
          {item.time && <div className="msg-time">{clockTime(item.time)}</div>}
          {item.text && <div className="msg-actions"><MessageCopyBtn text={item.text} /></div>}
        </div>
      )}
    </div>
  </div>;
});

function ExecutionTrace({ records }: { records: ProcessRecord[] }) {
  const failed = records.some(item => item.type === 'member' ? item.failed : item.type === 'activity' && item.status === 'failed');
  const running = records.some(item => item.type === 'member' ? item.streaming : item.type === 'activity' && ['running', 'processing', 'pending'].includes(item.status));
  return <details className={`execution-trace${failed ? ' has-error' : ''}`}>
    <summary><span>执行过程</span><span className="trace-count">{records.length} 条记录</span>
      {failed ? <span className="trace-status error">部分步骤失败</span> : running ? <span className="trace-status">处理中</span> : null}
    </summary>
    <div className="trace-records">{records.map(item => <article className="trace-record" key={item.id}>
      <div className="trace-record-head">
        <strong>{item.type === 'member' ? item.name : item.type === 'activity' ? item.title : '运行记录'}</strong>
        <span>{item.type === 'activity' ? item.statusLabel : item.type === 'member' && item.failed ? '失败' : ''}</span>
        {item.time && <time>{clockTime(item.time)}</time>}
      </div>
      <div className="trace-record-content">{item.type === 'activity' ? item.detail : item.type === 'member' ? item.text || item.toolText || '正在处理…' : item.text}</div>
      {item.type === 'activity' && item.uri && <div className="trace-record-uri">{item.uri}</div>}
    </article>)}</div>
  </details>;
}

export const ChatView = memo(function ChatView(props: {
  loadImage?: LoadMessageImage;
  bridge?: TaskBridgeClient | null;
  artifacts?: ArtifactPage;
  fileChangeCounts?: Record<string, number>;
  // Each turn's steps, placed right under the message that started it.
  turnRecords?: TurnRecords;
  deliveryPanel?: ReactNode | ((anchoredTurnIds: ReadonlySet<string>) => ReactNode);
  compactionSummary?: string;
  card: AgentSessionCard | null;
  items: ChatItem[];
  // The confirmation this session is waiting for, shown at the end of the chat.
  waitingInteraction?: AgentPendingInteraction | null;
  interactionBusy?: InteractionDecision | null;
  onRespondInteraction?: (decision: InteractionDecision, content: string) => void;
  stage: StageSync;
  assistantName: string;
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
  onRetryTurn: (turnId: string) => void;
  retryBusy: boolean;
  onOpenComposer: () => void;
  onPickPrompt?: (prompt: string) => void;
  onEditPrompt?: (prompt: string) => void;
  onQuickFix?: (kind: RecoveryActionKind) => void;
  hideHeader?: boolean;
  bridgeReady: boolean;
  unreadCount: number;
  readThroughVersion: number;
  onMarkSeen: (version: number) => void;
}) {
  const { card, items, stage, assistantName, detailLoading, pinned, followLatest, onToggleFollow,
    hasRunningElsewhere, onBackToLive, onStop, stopBusy, cancellable, onRetryAsTask, onRetryTurn, retryBusy,
    onOpenComposer, bridgeReady, unreadCount, readThroughVersion, onMarkSeen } = props;
  const latestErrorId = [...items].reverse().find(item => item.type === 'error')?.id;
  const conversation = useMemo(() => groupConversationItems(items), [items]);
  // 每条消息那一轮的处理过程跟在这条消息后面、回复前面，规则见 turnSlots。
  const slots = useMemo(() => turnSlots(conversation), [conversation]);
  const mountedProcessTurns = useMemo(() => new Set(slots.values()), [slots]);
  const widgetAnchorByTurn = useMemo(() => {
    const anchors = new Map<string, number>();
    conversation.forEach((item, index) => {
      if (item.type === 'member' && item.turnId) anchors.set(item.turnId, index);
    });
    return anchors;
  }, [conversation]);
  const artifactsByTurn = useMemo(() => {
    const map = new Map<string, Artifact[]>();
    for (const item of props.artifacts?.items || []) {
      const tid = item.turn_id || '';
      if (!tid) continue;
      const list = map.get(tid);
      if (list) list.push(item);
      else map.set(tid, [item]);
    }
    return map;
  }, [props.artifacts?.items]);
  const anchoredTurnIds = useMemo(() => {
    const ids = new Set<string>(widgetAnchorByTurn.keys());
    for (const tid of slots.values()) {
      if (tid) ids.add(tid);
    }
    return ids;
  }, [slots, widgetAnchorByTurn]);
  const changeAnchors = useMemo(() => {
    const anchors = new Map<string, number>();
    conversation.forEach((item, index) => {
      if ('turnId' in item && item.turnId && props.fileChangeCounts?.[item.turnId]) anchors.set(item.turnId, index);
    });
    return anchors;
  }, [conversation, props.fileChangeCounts]);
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
  }, [items, card?.id, onMarkSeen, readThroughVersion, props.waitingInteraction?.interactionId]);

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

  if (!card) return <main className="chat-pane"><div className="welcome">
    <div className="welcome-head">
      <span className="welcome-badge" aria-hidden="true">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-1 1v-9a9 9 0 0 1 18 0Z" />
          <path d="M8 10h8M8 14h5" />
        </svg>
      </span>
      <div className="welcome-title">与 {assistantName} 开始新对话</div>
    </div>
    {props.onPickPrompt && (
      <div className="welcome-starters welcome-starter-grid" role="group" aria-label="快速开始示例">
        {WELCOME_PROMPTS.map(item => (
          <button
            key={item.label}
            type="button"
            className="welcome-starter welcome-starter-card"
            title={`${item.badge}：${item.hint}`}
            onClick={() => props.onPickPrompt?.(item.prompt)}
          >
            <strong>{item.label}</strong>
          </button>
        ))}
      </div>
    )}
  </div></main>;
  const changes = (turnId: string) => {
    const count = props.fileChangeCounts?.[turnId];
    return count && props.bridge?.turnFileChanges ? <TurnFileChanges key={turnId}
      bridge={props.bridge} sessionId={card.id} turnId={turnId} count={count} /> : null;
  };
  const renderItem = (item: (typeof conversation)[number], index: number) => {
    if (item.type === 'time') return <Fragment key={item.id}><div className="time-divider"><span>{item.label}</span></div></Fragment>;
    if (item.type === 'process') return <Fragment key={item.id}><ExecutionTrace records={item.records} /></Fragment>;
    if (item.type === 'mine') {
      const turnId = slots.get(index);
      return <Fragment key={item.id}><div className="msg-row mine"><div className="msg-col">{Boolean(item.attachments?.length) && <MessageImages sessionId={item.sessionId || card.id} messageId={item.id} attachments={item.attachments || []} loadImage={props.loadImage} />}{item.text && <div className="bubble mine">{item.text}</div>}<div className="msg-foot right">{item.text && <div className="msg-actions"><MessageCopyBtn text={item.text} />{props.onEditPrompt && <button type="button" className="msg-action-btn" onClick={() => props.onEditPrompt?.(item.text)} title="放回输入框编辑重发">编辑重发</button>}</div>}<div className="msg-time right">{clockTime(item.time)}</div></div></div></div>
        {turnId && props.turnRecords?.render(turnId)}
        {turnId && !widgetAnchorByTurn.has(turnId) && props.turnRecords?.renderWidgets?.(turnId)}
        {turnId && !widgetAnchorByTurn.has(turnId) && artifactsByTurn.has(turnId) && <TurnDeliverables items={artifactsByTurn.get(turnId)!} bridge={props.bridge || null} />}</Fragment>;
    }
    if (item.type === 'summary') return <Fragment key={item.id}><div className="msg-row assistant-message"><div className="msg-col"><div className="msg-name"><span className="assistant-dot" aria-hidden="true" />{assistantName}</div><div className="bubble"><MessageContent text={item.raw} /></div><div className="msg-time">{clockTime(item.time)}</div></div></div></Fragment>;
    if (item.type === 'error') {
      const current = item.turnId && card.latestTurnId ? item.turnId === card.latestTurnId : item.id === latestErrorId;
      const terminal = ['failed', 'interrupted', 'cancelled'].includes(card.status);
      const retryHere = Boolean(card.agent_target_id) && ['agent', 'task', 'chat'].includes(card.kind);
      return (
        <Fragment key={item.id}>
          <TurnAttemptCard
            text={item.text}
            raw={item.raw}
            budget={item.budget}
            archived={!current || !terminal}
            retryHere={retryHere}
            retryBusy={retryBusy}
            bridgeReady={bridgeReady}
            onRetry={() => retryHere ? onRetryTurn(item.turnId || '') : onRetryAsTask()}
            onQuickFix={props.onQuickFix}
          />
        </Fragment>
      );
    }
    if (item.type === 'member') {
      const showWidgets = Boolean(item.turnId && widgetAnchorByTurn.get(item.turnId) === index);
      // 这一轮已经有 TurnProcess 步骤行在报进度时，收起气泡自己的读秒，
      // 否则同一个等待会被上下两条计时同时显示。只在还没调工具的纯思考阶段兜底。
      const processOwnsProgress = Boolean(
        item.turnId && mountedProcessTurns.has(item.turnId) && props.turnRecords?.hasSteps?.(item.turnId),
      );
      return <Fragment key={item.id}>
        <AssistantMessage {...item} assistantName={assistantName} showProgress={!processOwnsProgress} />
        {showWidgets && item.turnId && props.turnRecords?.renderWidgets?.(item.turnId)}
        {showWidgets && item.turnId && artifactsByTurn.has(item.turnId) && <TurnDeliverables items={artifactsByTurn.get(item.turnId)!} bridge={props.bridge || null} />}
      </Fragment>;
    }
    return null;
  };
  return <main className="chat-pane">
    {!props.hideHeader && <header className="chat-head">
      <div className="chat-head-main">
        <div className="chat-title" title={card.title || card.topic}>{card.title || card.topic || '未命名任务'}</div>
        <div className="chat-meta">{card.errorReason === 'tool_budget' ? '等待继续' : stageActivityLabel(card.kind, stage)}{detailLoading ? ' · 同步中…' : ''}</div>
      </div>
      <span className={`state-pill ${(card.errorReason === 'tool_budget' ? 'pending' : sessionTone(card.status))}`}>{(card.errorReason === 'tool_budget' ? '等待继续' : sessionStatusLabel(card.status, card.kind))}</span>
      <button className={`toolbar-btn tiny follow-toggle${followLatest ? ' active' : ''}`} onClick={onToggleFollow} aria-pressed={followLatest} title="是否自动切换到最新运行的任务">{followLatest ? '跟随最新' : '已固定'}</button>
      {pinned && hasRunningElsewhere && <button className="toolbar-btn tiny" onClick={onBackToLive}>回到进行中</button>}
      {cancellable && <button className="toolbar-btn tiny danger" onClick={onStop} disabled={stopBusy}>{stopBusy ? '停止中…' : '停止执行'}</button>}
    </header>}
    <div className="chat-scroll" ref={scrollRef} onScroll={onScroll}>
      <div className="chat-stream">{props.turnRecords?.header}{conversation.map((item, index) => {
        const node = renderItem(item, index);
        const id = 'turnId' in item ? item.turnId : undefined;
        return id && changeAnchors.get(id) === index
          ? <Fragment key={item.id}>{node}{changes(id)}</Fragment> : node;
      })}
        {props.waitingInteraction && props.onRespondInteraction && (props.waitingInteraction.type === 'question'
          ? <QuestionCard key={props.waitingInteraction.interactionId} interaction={props.waitingInteraction}
              busy={Boolean(props.interactionBusy)} bridgeReady={bridgeReady}
              onAnswer={answer => props.onRespondInteraction?.('answer', answer)} />
          : <InteractionCard interaction={props.waitingInteraction} busy={props.interactionBusy || null}
              bridgeReady={bridgeReady} onRespond={props.onRespondInteraction} />)}
        {!items.length && <div className="empty-copy chat-empty">{detailLoading ? '正在读取任务记录…' : '还没有消息，执行进度会在这里更新。'}</div>}
        {Object.keys(props.fileChangeCounts || {}).filter(id => !changeAnchors.has(id)).map(changes)}
        {props.compactionSummary && <details key={card.id} className="chat-compaction-summary">
          <summary>查看最近一次上下文压缩摘要</summary>
          <p>{props.compactionSummary}</p>
        </details>}
        {typeof props.deliveryPanel === 'function' ? props.deliveryPanel(anchoredTurnIds) : props.deliveryPanel}
      </div>
    </div>
    {!atBottom && (
      <button
        type="button"
        className={`scroll-bottom-fab${unreadCount > 0 ? ' has-unread new-message-jump' : ''}`}
        aria-label={unreadCount > 0 ? `查看 ${unreadCount} 条新消息` : '回到底部'}
        title={unreadCount > 0 ? `${unreadCount} 条新消息` : '回到底部'}
        onClick={scrollToLatest}
      >
        <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M8 3.2v9.3M4.4 9 8 12.6 11.6 9" />
        </svg>
        {unreadCount > 0 && <span>{unreadCount > 99 ? '99+' : unreadCount} 条新消息</span>}
      </button>
    )}
  </main>;
});
