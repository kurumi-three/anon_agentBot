import type { AgentPendingInteraction, AgentSessionCard, FilePolicy, WorkspaceItem } from '../types';
import { sessionStatusLabel } from '../lib/derive';
import { ComposerForm, type CompactAction, type SlashCommandLookup } from './ComposerForm';
import { PermissionPopover, WorkspacePopover } from './ComposerControls';
import type { PendingImage } from '../lib/image-paste';
import { ImageChips } from './ImageChips';

export type ComposerMode = 'discussion' | 'agent-live' | 'continue' | 'archived' | 'blocked' | 'none';

export function Composer(props: {
  mode: ComposerMode;
  card: AgentSessionCard | null;
  discussionDraft: string;
  onDiscussionDraft: (value: string) => void;
  onSendInstruction: () => void;
  onTogglePause: () => void;
  // Chat while a reply runs: the send button becomes ■ and stops it.
  onStop?: () => void;
  stopBusy?: boolean;
  controlBusy: string | null;
  pendingControlCount: number;
  continueDraft: string;
  onContinueDraft: (value: string) => void;
  onContinue: () => void;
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
  onChooseWorkspace?: () => Promise<unknown> | void;
  onCreateWorkspace?: (name: string, parentDir?: string) => Promise<{ ok: boolean; error?: string } | void>;
  onPickWorkspaceParent?: () => Promise<string | undefined>;
  onCompact?: CompactAction;
  images?: PendingImage[];
  imageError?: string;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onRemoveImage?: (attachmentId: string) => void;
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
  const send = live ? onSendInstruction : onContinue;
  const images = props.images || [];
  const canSend = Boolean(value.trim()) || images.length > 0;
  const sessionStatus = sessionStatusLabel(card.status, card.kind);
  const waiting = props.waitingFor === 'question' ? '等待回答' : props.waitingFor === 'confirmation' ? '等待审批' : '';
  const status = `当前会话：${waiting ? (paused ? `${sessionStatus}，${waiting}` : waiting) : sessionStatus}。`;
  // A running chat reply: with nothing typed, the send button is ■ and stops
  // the reply (like the pet chat). Typed text still sends as an added request.
  // Tasks and multi-helper sessions keep the separate pause control instead.
  const chatReply = live && card.kind === 'chat';
  const stopMode = chatReply && !canSend && Boolean(props.onStop) && !['pausing', 'paused'].includes(card.status);
  const workspaceName = props.filePolicy?.root
    ? (props.filePolicy.root.split(/[\\/]/).filter(Boolean).pop() || props.filePolicy.root)
    : '';
  const canSwitchWorkspace = Boolean(props.onChooseWorkspace || props.onSelectWorkspace);
  return <footer className="composer">
    {props.filePolicy && <div className="session-file-policy">
      {canSwitchWorkspace ? <WorkspacePopover
        workspace={{ name: workspaceName, root: props.filePolicy.root, readScope: props.filePolicy.readScope }}
        workspaces={props.workspaces}
        defaultParent={props.defaultWorkspaceParent}
        readOnlyMode={props.filePolicy.mode === 'read-only'}
        disabled={props.bridgeReady === false || Boolean(props.policyBusy) || live}
        onSelectWorkspace={props.onSelectWorkspace}
        onChooseWorkspace={() => props.onChooseWorkspace?.()}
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
      {props.filePolicy.networkTools === 'blocked' && <span className="session-policy-badge" title="完全访问已关闭本会话联网工具，新会话可恢复">联网已关</span>}
    </div>}
    {props.policyError && <p className="composer-error" role="alert">{props.policyError}</p>}
    {props.policyLoading && <div className="composer-hint" role="status">正在读取会话文件权限…</div>}
    {!props.filePolicy && !props.policyLoading && !props.policyError && card.kind === 'chat' && <div className="composer-hint warning">此旧会话没有固定工作区，文件工具已关闭。请选择工作区并新建会话。</div>}
    {live && (!chatReply || paused || pendingControlCount > 0) && <div className="composer-tools">
      {(!chatReply || paused) && <button className="tool-chip" type="button" onClick={onTogglePause} disabled={busy}>
        {controlBusy === 'pause' || controlBusy === 'resume' ? '请求中…' : paused ? '继续执行' : '暂停'}
      </button>}
      {pendingControlCount > 0 && <span className="pending-chip">已收到 {pendingControlCount} 条指令，等待处理</span>}
    </div>}
    {live && <div className="composer-hint" role="status">
      {card.status === 'paused' ? '已暂停。可以先补充要求，点击继续后处理。'
        : card.status === 'pausing' ? '准备暂停：等待当前模型请求或工具操作结束，已执行的操作会保留。'
        : chatReply ? '回复中。点 ■ 停止；也可以继续输入，当前回复结束后接着处理。'
        : '可以继续补充要求，当前步骤结束后处理。'}
    </div>}
    {mode === 'archived' && <div className="composer-hint continuation-note">将带上原要求和已有结果创建后续任务，原记录保留；需要确认计划的任务仍先确认。</div>}
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    <ImageChips images={images} onRemove={id => props.onRemoveImage?.(id)} disabled={busy} />
    <ComposerForm key={`${card.id}:${mode}`} value={value} onChange={change} onSend={send} disabled={busy}
      inputLabel={card.kind === 'chat' ? '消息' : live ? '补充任务要求' : '继续补充要求'}
      placeholder={mode === 'archived' ? '基于这份记录，接下来需要做什么？' : paused ? '先补充要求，继续执行后处理…' : '继续补充要求，或粘贴图片…'}
      sendLabel={busy ? '处理中…' : mode === 'archived' ? '继续处理' : '发送'} hasImages={images.length > 0}
      onPasteImage={props.onPasteImage} slashCommands={props.slashCommands} status={status}
      onCompact={card.kind === 'chat' && !live ? props.onCompact : undefined}
      stopButton={stopMode && <button className="toolbar-btn danger send-btn stop-btn" type="button" aria-label="停止本次回复" title="停止本次回复"
        onClick={() => props.onStop?.()} disabled={props.bridgeReady === false || Boolean(props.stopBusy)}>
        {props.stopBusy ? '停止中…' : '■'}</button>} />
    <div className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 输入 / 调用命令 · 可直接粘贴图片</div>
  </footer>;
}
