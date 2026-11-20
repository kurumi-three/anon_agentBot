import type { AgentPendingInteraction, AgentSessionCard, FilePolicy } from '../types';
import { sessionStatusLabel } from '../lib/derive';
import { ComposerForm, type SlashCommandLookup } from './ComposerForm';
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
  return <footer className="composer">
    {props.filePolicy && <div className="session-file-policy">
      <span className="session-workspace-root" title={`普通文件读取与工作区写入使用此目录：${props.filePolicy.root}`}>工作区 · {props.filePolicy.root}</span>
      {props.onFilePreset && <select aria-label="本会话文件权限" disabled={props.bridgeReady === false || props.policyBusy} value={props.filePolicy.preset || 'custom'}
        onChange={event => props.onFilePreset?.(event.target.value)}>
        <option value="custom" disabled>自定义（只可切换）</option>
        <option value="read-only">工作区只读</option><option value="workspace-write">工作区可写</option>
        {(props.filePolicy.fullAccessAvailable || props.filePolicy.mode === 'danger-full-access') && <option value="danger-full-access" disabled={!props.filePolicy.fullAccessAvailable}>完全文件访问（关闭联网）</option>}
      </select>}
      <span className="composer-hint">读取：{props.filePolicy.readScope === 'anywhere' ? '本机文件（过滤凭据）' : '工作区'} · 联网工具：{props.filePolicy.networkTools === 'blocked' ? '已关闭（新会话可恢复）' : '按联网设置'}</span>
      <details className="file-policy-details"><summary>权限说明</summary><small>{props.filePolicy.limitation} 只读禁止工作区文件写入；记忆和学习记录由各自能力控制。完全文件访问仍拒绝凭据文件，并永久关闭本会话联网工具。未隔离的插件进程不可执行。更换工作区或恢复联网请新建会话。</small></details>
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
      stopButton={stopMode && <button className="toolbar-btn danger send-btn stop-btn" type="button" aria-label="停止本次回复" title="停止本次回复"
        onClick={() => props.onStop?.()} disabled={props.bridgeReady === false || Boolean(props.stopBusy)}>
        {props.stopBusy ? '停止中…' : '■'}</button>} />
    <div className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 可直接粘贴图片</div>
  </footer>;
}
