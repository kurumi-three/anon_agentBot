import { useEffect, useRef } from 'react';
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
  images?: PendingImage[];
  imageError?: string;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onRemoveImage?: (attachmentId: string) => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const { bridgeReady, busy, focusKey } = props;
  useEffect(() => {
    if (focusKey > 0 && bridgeReady && !busy) input.current?.focus();
  }, [focusKey, bridgeReady, busy]);
  const disabled = !bridgeReady || busy;
  const policy = props.permission;
  const showWarning = policy?.mode === 'danger-full-access' || policy?.mode === 'workspace-write';
  const send = () => {
    if (disabled) return;
    if (!props.draft.trim() && !props.images?.length) return;
    props.onSend();
  };
  return <footer className="composer new-chat-composer" aria-label="新对话输入区">
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    <ImageChips images={props.images || []} onRemove={id => props.onRemoveImage?.(id)} disabled={disabled} />
    <form className="composer-form" onSubmit={event => { event.preventDefault(); send(); }}>
      <textarea ref={input} aria-label="新对话内容" placeholder="输入消息，或粘贴图片…"
        value={props.draft} onChange={event => props.onDraft(event.target.value)} disabled={disabled}
        onPaste={event => { if (props.onPasteImage?.(event)) event.preventDefault(); }}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault(); send();
          }
        }} />
      <button className="toolbar-btn primary send-btn" type="submit"
        disabled={disabled || (!props.draft.trim() && !props.images?.length)}>
        {busy ? '发送中…' : '发送'}
      </button>
    </form>
    <div className="new-chat-toolbar">
      <div className="new-chat-actions">
        {props.workspace && <button type="button" className="composer-workspace" disabled={disabled}
          onClick={props.onChooseWorkspace}
          title={props.workspace.readScope === 'anywhere'
            ? `可直接发送本地路径读取；只读和工作区可写模式仍过滤敏感文件。相对路径与写入工作区：${props.workspace.root}；是否允许写入取决于会话权限。点击更换工作区`
            : `工具工作区：${props.workspace.root}。点击更换工作区`}>
          <span>工作区</span><span className="composer-workspace-name">{props.workspace.name}</span>
          {props.workspace.readScope === 'anywhere' && <span>· 可读其他目录</span>}
        </button>}
        <label className="new-chat-permission">文件权限
          <select aria-label="本次会话文件权限" disabled={disabled} value={props.permission?.preset || 'read-only'}
            onChange={event => props.onPreset(event.target.value)}>
            <option value="read-only">只读</option>
            <option value="workspace-write">工作区可写</option>
            {props.permission?.fullAccessAvailable && <option value="danger-full-access">完全访问（管理员已启用）</option>}
          </select>
        </label>
        <button type="button" className="new-chat-task" disabled={disabled} onClick={props.onCreateTask}>创建任务计划</button>
      </div>
      <span className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 可直接粘贴图片</span>
    </div>
    {showWarning && <div className="file-policy-warning" role="note">{policy?.limitation} {policy?.mode === 'danger-full-access' ? '完全访问会影响任意本地文件；只有管理员预先启用后才可选。' : '此预设允许向会话工作区写入文件。'}</div>}
  </footer>;
}
