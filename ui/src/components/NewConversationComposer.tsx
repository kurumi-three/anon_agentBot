import { ComposerForm, type SlashCommandLookup } from './ComposerForm';
import type { FilePolicy } from '../types';
import type { PendingImage } from '../lib/image-paste';
import { ImageChips } from './ImageChips';

export function NewConversationComposer(props: {
  draft: string;
  onDraft: (value: string) => void;
  onSend: () => void;
  busy: boolean;
  error: string;
  bridgeReady: boolean;
  focusKey: number;
  workspace?: { name: string; root: string; readScope?: string } | null;
  permission: FilePolicy | null;
  onPreset: (preset: string) => void;
  onChooseWorkspace: () => void;
  onCreateTask: () => void;
  slashCommands?: SlashCommandLookup;
  images?: PendingImage[];
  imageError?: string;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onRemoveImage?: (attachmentId: string) => void;
}) {
  const disabled = !props.bridgeReady || props.busy;
  const policy = props.permission;
  const showWarning = policy?.mode === 'danger-full-access' || policy?.mode === 'workspace-write';
  return <footer className="composer new-chat-composer" aria-label="新对话输入区">
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    <ImageChips images={props.images || []} onRemove={id => props.onRemoveImage?.(id)} disabled={disabled} />
    <ComposerForm value={props.draft} onChange={props.onDraft} onSend={props.onSend} disabled={disabled}
      inputLabel="新对话内容" placeholder="输入消息，或粘贴图片…" focusKey={props.focusKey}
      sendLabel={props.busy ? '发送中…' : '发送'} hasImages={Boolean(props.images?.length)}
      onPasteImage={props.onPasteImage} slashCommands={props.slashCommands} status="当前还没有会话。" />
    <div className="new-chat-toolbar">
      <div className="new-chat-actions">
        {props.workspace && <button type="button" className="composer-workspace" disabled={disabled}
          onClick={props.onChooseWorkspace}
          title={`普通文件读取限于所选工作区并过滤凭据。工作区：${props.workspace.root}；是否允许写入取决于会话权限。点击更换工作区`}>
          <span>工作区</span><span className="composer-workspace-name">{props.workspace.name}</span>
        </button>}
        <label className="new-chat-permission">文件权限
          <select aria-label="本次会话文件权限" disabled={disabled} value={props.permission?.preset || 'read-only'}
            onChange={event => props.onPreset(event.target.value)}>
            <option value="read-only">工作区只读</option>
            <option value="workspace-write">工作区可写</option>
            {props.permission?.fullAccessAvailable && <option value="danger-full-access">完全文件访问（关闭联网）</option>}
          </select>
        </label>
        <button type="button" className="new-chat-task" disabled={disabled} onClick={props.onCreateTask}>创建任务计划</button>
      </div>
      <span className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 可直接粘贴图片</span>
    </div>
    {showWarning && <div className="file-policy-warning" role="note">{policy?.limitation} {policy?.mode === 'danger-full-access' ? '完全文件访问仍过滤凭据，并永久关闭本会话联网工具；需要联网时请新建会话。' : '此预设允许向会话工作区写入文件。'}</div>}
  </footer>;
}
