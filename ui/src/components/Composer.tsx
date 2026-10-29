import type { AgentSessionCard, FilePolicy } from '../types';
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
  controlBusy: string | null;
  pendingControlCount: number;
  continueDraft: string;
  onContinueDraft: (value: string) => void;
  onContinue: () => void;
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
  const submit = () => { if (!busy && canSend) send(); };
  return <footer className="composer">
    {props.filePolicy && <div className="session-file-policy">
      <span className="session-workspace-root" title={`相对路径和工作区写入使用此目录：${props.filePolicy.root}；读取其他目录可直接发送路径。`}>工作区 · {props.filePolicy.root}</span>
      {props.onFilePreset && <select aria-label="本会话文件权限" disabled={props.bridgeReady === false || props.policyBusy} value={props.filePolicy.preset || 'custom'}
        onChange={event => props.onFilePreset?.(event.target.value)}>
        <option value="custom" disabled>自定义（只可切换）</option>
        <option value="read-only">只读</option><option value="workspace-write">工作区可写</option>
        {(props.filePolicy.fullAccessAvailable || props.filePolicy.mode === 'danger-full-access') && <option value="danger-full-access" disabled={!props.filePolicy.fullAccessAvailable}>完全访问（管理员已启用）</option>}
      </select>}
      <details className="file-policy-details"><summary>权限说明</summary><small>{props.filePolicy.limitation} 可直接发送本地路径来读取其他目录。普通权限下敏感文件仍受过滤；完全访问会绕过通用路径过滤，具体工具仍有自身限制。只读禁止写入；工作区可写只允许在本会话目录保存。更换写入工作区时请新建会话。</small></details>
    </div>}
    {props.policyError && <p className="composer-error" role="alert">{props.policyError}</p>}
    {props.policyLoading && <div className="composer-hint" role="status">正在读取会话文件权限…</div>}
    {!props.filePolicy && !props.policyLoading && !props.policyError && card.kind === 'chat' && <div className="composer-hint warning">此旧会话没有固定工作区，文件工具已关闭。请选择工作区并新建会话。</div>}
    {live && <div className="composer-tools">
      <button className="tool-chip" type="button" onClick={onTogglePause} disabled={busy}>
        {controlBusy === 'pause' || controlBusy === 'resume' ? '请求中…' : paused ? '继续执行' : '暂停'}
      </button>
      {pendingControlCount > 0 && <span className="pending-chip">已收到 {pendingControlCount} 条指令，等待处理</span>}
    </div>}
    {live && <div className="composer-hint" role="status">
      {card.status === 'paused' ? '已暂停。可以先补充要求，点击继续后处理。'
        : card.status === 'pausing' ? '准备暂停：等待当前模型请求或工具操作结束，已执行的操作会保留。'
        : card.kind === 'chat' ? '可以继续发送消息，当前回复结束后接着处理。'
        : '可以继续补充要求，当前步骤结束后处理。'}
    </div>}
    {mode === 'archived' && <div className="composer-hint continuation-note">将带上原要求和已有结果创建后续任务，原记录保留；需要确认计划的任务仍先确认。</div>}
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    <ImageChips images={images} onRemove={id => props.onRemoveImage?.(id)} disabled={busy} />
    <form className="composer-form" onSubmit={event => { event.preventDefault(); submit(); }}>
      <textarea value={value} onChange={event => change(event.target.value)} disabled={busy}
        aria-label={card.kind === 'chat' ? '消息' : live ? '补充任务要求' : '继续补充要求'}
        placeholder={mode === 'archived' ? '基于这份记录，接下来需要做什么？' : paused ? '先补充要求，继续执行后处理…' : '继续补充要求，或粘贴图片…'}
        onPaste={event => { if (props.onPasteImage?.(event)) event.preventDefault(); }}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing && event.keyCode !== 229 && !event.shiftKey) {
            event.preventDefault(); submit();
          }
        }} />
      <button className="toolbar-btn primary send-btn" type="submit" disabled={busy || !canSend}>{busy ? '处理中…' : mode === 'archived' ? '继续处理' : '发送'}</button>
    </form>
    <div className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 可直接粘贴图片</div>
  </footer>;
}
