import type { ReactNode } from 'react';
import type { AgentPendingInteraction, AgentSessionCard, AgentSessionCommand, BusySendMode, FilePolicy, QueueAction, WorkspaceItem } from '../types';
import { sessionStatusLabel } from '../lib/derive';
import { ComposerForm, type CompactAction, type PlanAction, type SlashCommandLookup, type WorkspaceFileLookup } from './ComposerForm';
import type { ContextMeterState } from '../lib/context-meter';
import { PermissionPopover, WorkspacePopover } from './ComposerControls';
import { QueueDock } from './QueueDock';
import type { PendingImage } from '../lib/image-paste';
import { ImageChips } from './ImageChips';

export type ComposerMode = 'discussion' | 'agent-live' | 'continue' | 'archived' | 'blocked' | 'none';

const RING_RADIUS = 6.8;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

function ContextRingMeter({
  meter,
  canCompact,
  disabled,
  onCompact,
}: {
  meter: ContextMeterState;
  canCompact: boolean;
  disabled: boolean;
  onCompact?: () => void;
}) {
  const pct = meter.percent !== undefined ? Math.min(100, Math.max(4, meter.percent)) : 14;
  const dashOffset = RING_CIRCUMFERENCE * (1 - pct / 100);
  const title = canCompact
    ? `${meter.label} · 点击执行 /compact 压缩较早对话`
    : meter.label;
  const ring = (
    <>
      <svg className="context-ring-svg" viewBox="0 0 18 18" width="18" height="18" aria-hidden="true">
        <circle className="context-ring-track" cx="9" cy="9" r={RING_RADIUS} fill="none" strokeWidth="2.1" />
        <circle
          className="context-ring-fill"
          cx="9"
          cy="9"
          r={RING_RADIUS}
          fill="none"
          strokeWidth="2.1"
          strokeLinecap="round"
          strokeDasharray={RING_CIRCUMFERENCE}
          strokeDashoffset={dashOffset}
          transform="rotate(-90 9 9)"
        />
      </svg>
      {meter.tone !== 'ok' && meter.percent !== undefined && (
        <span className="context-ring-pct">{meter.percent}%</span>
      )}
      <span className="context-ring-sr">{meter.label}</span>
    </>
  );
  if (canCompact && onCompact) {
    return (
      <button
        type="button"
        className={`context-ring-btn tone-${meter.tone}`}
        disabled={disabled}
        title={title}
        aria-label={title}
        onClick={onCompact}
      >
        {ring}
      </button>
    );
  }
  return (
    <span className={`context-ring-btn tone-${meter.tone}`} title={title} aria-label={title}>
      {ring}
    </span>
  );
}

export function Composer(props: {
  mode: ComposerMode;
  card: AgentSessionCard | null;
  discussionDraft: string;
  onDiscussionDraft: (value: string) => void;
  onSendInstruction: (delivery?: BusySendMode) => void;
  onTogglePause: () => void;
  // Chat while a reply runs: the send button becomes ■ and stops it.
  onStop?: () => void;
  stopBusy?: boolean;
  controlBusy: string | null;
  pendingControlCount: number;
  queuedCommands?: AgentSessionCommand[];
  busySendMode?: BusySendMode;
  onUpdateQueue?: (commandId: string, action: QueueAction, content?: string) => Promise<boolean>;
  continueDraft: string;
  onContinueDraft: (value: string) => void;
  onContinue: () => void;
  onContinueBudget?: () => void;
  retryBusy?: boolean;
  slashCommands?: SlashCommandLookup;
  waitingFor?: AgentPendingInteraction['type'];
  continueBusy: boolean;
  bridgeReady?: boolean;
  error?: string;
  filePolicy?: FilePolicy | null;
  policyLoading?: boolean;
  policyBusy?: boolean;
  policyError?: string;
  onFilePreset?: (preset: string) => void;
  workspaces?: WorkspaceItem[];
  defaultWorkspaceParent?: string;
  onSelectWorkspace?: (path: string) => Promise<void> | void;
  onWorkspaceInstructions?: (workspaceId?: string) => void;
  onChooseWorkspace?: () => Promise<unknown> | void;
  onCreateWorkspace?: (name: string, parentDir?: string) => Promise<{ ok: boolean; error?: string } | void>;
  onPickWorkspaceParent?: () => Promise<string | undefined>;
  onCompact?: CompactAction;
  onPlan?: PlanAction;
  images?: PendingImage[];
  imageError?: string;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onDropFiles?: (files: File[]) => string[];
  onRemoveImage?: (attachmentId: string) => void;
  workspaceFiles?: WorkspaceFileLookup;
  contextMeter?: ContextMeterState | null;
  modelSwitcher?: ReactNode;
}) {
  const { mode, card, discussionDraft, onDiscussionDraft, onSendInstruction, onTogglePause,
    controlBusy, pendingControlCount, continueDraft, onContinueDraft, onContinue, continueBusy } = props;
  if (mode === 'none' || !card) return null;
  if (mode === 'blocked') return <footer className="composer"><div className="composer-hint warning">当前任务控制暂时不可用，可查看进度或停止执行。</div></footer>;
  const live = mode === 'discussion' || mode === 'agent-live';
  const paused = ['pausing', 'paused'].includes(card.status);
  const busy = props.bridgeReady === false || (live ? Boolean(controlBusy) : continueBusy);
  const value = live ? discussionDraft : continueDraft;
  const change = live ? onDiscussionDraft : onContinueDraft;
  const images = props.images || [];
  const canSend = Boolean(value.trim()) || images.length > 0;
  const queuedCommands = props.queuedCommands || [];
  const busySendMode: BusySendMode = props.busySendMode === 'steer' ? 'steer' : 'queue';
  const altSendMode: BusySendMode = busySendMode === 'steer' ? 'queue' : 'steer';
  const isSlashDraft = /^\/[a-zA-Z0-9-]/.test(value.trim());
  const queuedOnlyCount = queuedCommands.filter(item => item.delivery !== 'steer').length;
  const send = live ? () => onSendInstruction(busySendMode) : onContinue;
  const alternateSend = live
    ? (canSend
      ? () => onSendInstruction(altSendMode)
      : (!paused && queuedOnlyCount > 0 && props.onUpdateQueue
        ? () => { void props.onUpdateQueue?.('', 'steer'); }
        : undefined))
    : undefined;
  const sessionStatus = sessionStatusLabel(card.status, card.kind);
  const waiting = props.waitingFor === 'question' ? '等待回答' : props.waitingFor === 'confirmation' ? '等待审批' : '';
  const status = `当前会话：${waiting ? (paused ? `${sessionStatus}，${waiting}` : waiting) : sessionStatus}。`;
  // A running chat reply: with nothing typed, the send button is ■ and stops
  // the reply (like the pet chat). Typed text switches the button to 排队发送 / 插话发送.
  // Tasks and multi-helper sessions keep the separate pause control instead.
  const chatReply = live && card.kind === 'chat';
  const stopMode = chatReply && !canSend && Boolean(props.onStop) && !paused;
  const workspaceName = props.filePolicy?.root
    ? (props.filePolicy.root.split(/[\\/]/).filter(Boolean).pop() || props.filePolicy.root)
    : '';
  const canSwitchWorkspace = Boolean(props.onChooseWorkspace || props.onSelectWorkspace);
  const budgetPaused = mode === 'continue'
    && card.errorReason === 'tool_budget'
    && ['failed', 'interrupted', 'cancelled'].includes(card.status)
    && Boolean(props.onContinueBudget);
  const busyActionLabel = busySendMode === 'steer' ? '立即补充' : '排队发送';
  // 分裂按钮的箭头菜单：给鼠标/触屏用户一个看得见的切换入口，
  // 不必知道 Ctrl+Enter 这个隐藏快捷键。
  const alternateSendOption = live && canSend && !isSlashDraft && alternateSend
    ? (busySendMode === 'steer'
      ? { label: '排队发送', hint: '等本轮答完再发' }
      : { label: '立即补充', hint: '在当前步骤后立刻带入' })
    : undefined;
  const sendLabel = busy
    ? '处理中…'
    : mode === 'archived'
      ? '继续处理'
      : live && canSend && !isSlashDraft
        ? busyActionLabel
        : '发送';
  const sendTitle = live && canSend && !isSlashDraft
    ? (busySendMode === 'steer'
      ? 'Enter 立即补充 · Ctrl+Enter 排队发送'
      : 'Enter 排队发送 · Ctrl+Enter 立即补充')
    : undefined;
  const placeholder = mode === 'archived'
    ? '基于这份记录，接下来需要做什么？'
    : paused
      ? '先补充要求，继续执行后处理…'
        : live && !canSend && queuedOnlyCount > 0 && Boolean(props.onUpdateQueue)
          ? 'Ctrl+Enter 立即补充全部排队消息'
        : budgetPaused
          ? '可直接点击上方「继续执行」，或补充新要求…'
            : live
              ? (busySendMode === 'steer'
                ? '输入消息立即补充，Ctrl+Enter 改为排队发送…'
                : '输入消息加入排队，Ctrl+Enter 改为立即补充…')
              : '发消息或继续补充，/ 调用命令，可直接粘贴图片…';
  // 有分裂按钮时发送方式已经写在按钮上，底部只留换行和命令提示。
  const shortcutText = alternateSendOption
    ? 'Shift + Enter 换行 · 输入 / 调用命令'
    : live && !paused
      ? (busySendMode === 'steer'
        ? 'Enter 立即补充 · Ctrl + Enter 排队发送 · Shift + Enter 换行 · 输入 / 调用命令'
        : 'Enter 排队发送 · Ctrl + Enter 立即补充 · Shift + Enter 换行 · 输入 / 调用命令')
      : 'Enter 发送 · Shift + Enter 换行 · 输入 / 调用命令 · 可直接粘贴图片';
  const showPendingFallback = pendingControlCount > 0 && queuedCommands.length === 0;
  const leadingTools = props.filePolicy ? (
    <>
      {canSwitchWorkspace ? <WorkspacePopover
        workspace={{ name: workspaceName, root: props.filePolicy.root, readScope: props.filePolicy.readScope }}
        workspaces={props.workspaces}
        defaultParent={props.defaultWorkspaceParent}
        readOnlyMode={props.filePolicy.mode === 'read-only'}
        disabled={props.bridgeReady === false || Boolean(props.policyBusy) || live}
        onSelectWorkspace={props.onSelectWorkspace}
        onChooseWorkspace={() => props.onChooseWorkspace?.()}
        onWorkspaceInstructions={props.onWorkspaceInstructions}
        onCreateWorkspace={props.onCreateWorkspace}
        onPickParent={props.onPickWorkspaceParent}
        onUseReadOnlyChat={props.onFilePreset ? () => props.onFilePreset?.('read-only') : undefined}
      /> : <span className="session-workspace-chip" title={`当前会话工作区：${props.filePolicy.root}`}>
        <svg className="pill-icon" viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.8l1.4 1.5h4.8A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5v-7Z" />
        </svg>
        <span className="session-workspace-root">{workspaceName}</span>
      </span>}
      {props.onFilePreset && <PermissionPopover
        policy={props.filePolicy}
        disabled={props.bridgeReady === false || props.policyBusy}
        onChangePreset={preset => props.onFilePreset?.(preset)}
      />}
      {props.filePolicy.networkTools === 'blocked' && <span className="session-policy-badge" title="本会话联网工具已关闭">联网已关</span>}
    </>
  ) : undefined;

  const trailingTools = (props.contextMeter || props.modelSwitcher) ? (
    <>
      {props.contextMeter && (
        <ContextRingMeter
          meter={props.contextMeter}
          canCompact={Boolean(props.onCompact && !live && card.kind === 'chat')}
          disabled={busy}
          onCompact={props.onCompact ? () => void props.onCompact?.('') : undefined}
        />
      )}
      {props.modelSwitcher}
    </>
  ) : undefined;

  return <footer className="composer">
    {props.policyError && <p className="composer-error" role="alert">{props.policyError}</p>}
    {props.policyLoading && <div className="composer-hint" role="status">正在读取会话文件权限…</div>}
    {!props.filePolicy && !props.policyLoading && !props.policyError && card.kind === 'chat' && <div className="composer-hint warning">此旧会话没有固定工作区，文件工具已关闭。请选择工作区并新建会话。</div>}
    {live && (!chatReply || paused || showPendingFallback) && <div className="composer-tools">
      {(!chatReply || paused) && <button className="tool-chip" type="button" onClick={onTogglePause} disabled={busy}>
        {controlBusy === 'pause' || controlBusy === 'resume' ? '请求中…' : paused ? '继续执行' : '暂停'}
      </button>}
      {showPendingFallback && <span className="pending-chip">已收到 {pendingControlCount} 条指令，等待处理</span>}
    </div>}
    {live && paused && <div className="composer-hint" role="status">
      {card.status === 'paused' ? '已暂停。可以先补充要求，点击继续后处理。'
        : '准备暂停：等待当前模型请求或工具操作结束，已执行的操作会保留。'}
    </div>}
    {mode === 'archived' && <div className="composer-hint continuation-note">将带上原要求和已有结果创建后续任务，原记录保留；需要确认计划的任务仍先确认。</div>}
    {budgetPaused && <div className="composer-budget-bar" role="status">
      <span>本轮已用完工具步数，已读取的内容与进度均已保留。</span>
      <button
        type="button"
        className="toolbar-btn primary tiny"
        disabled={props.bridgeReady === false || Boolean(props.retryBusy) || busy}
        onClick={() => props.onContinueBudget?.()}
      >
        {props.retryBusy ? '正在继续…' : '继续执行'}
      </button>
    </div>}
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    {live && queuedCommands.length > 0 && props.onUpdateQueue && (
      <QueueDock
        commands={queuedCommands}
        running={!paused}
        disabled={props.bridgeReady === false || Boolean(controlBusy)}
        onAction={props.onUpdateQueue}
      />
    )}
    <ComposerForm key={`${card.id}:${mode}`} value={value} onChange={change} onSend={send}
      onAlternateSend={alternateSend} alternateSendOption={alternateSendOption} disabled={busy}
      inputLabel={card.kind === 'chat' ? '消息' : live ? '补充任务要求' : '继续补充要求'}
      placeholder={placeholder}
      sendLabel={sendLabel} sendTitle={sendTitle} hasImages={images.length > 0}
      headerSlot={<ImageChips images={images} onRemove={id => props.onRemoveImage?.(id)} disabled={busy} />}
      leadingTools={leadingTools}
      trailingTools={trailingTools}
      onPasteImage={props.onPasteImage} onDropFiles={props.onDropFiles}
      slashCommands={props.slashCommands} workspaceFiles={props.workspaceFiles} status={status}
      onPlan={card.kind === 'chat' && !live ? props.onPlan : undefined}
      onCompact={card.kind === 'chat' && !live ? props.onCompact : undefined}
      stopButton={stopMode && <button className="toolbar-btn danger send-btn stop-btn" type="button" aria-label="停止本次回复" title="停止本次回复"
        onClick={() => props.onStop?.()} disabled={props.bridgeReady === false || Boolean(props.stopBusy)}>
        {props.stopBusy ? '停止中…' : '■ 停止'}</button>} />
    <div className="composer-caption-bar">
      <span className="composer-shortcut">{shortcutText}</span>
    </div>
  </footer>;
}
