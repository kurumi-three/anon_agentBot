import type { ReactNode } from 'react';
import { ComposerForm, type PlanAction, type SlashCommandLookup, type WorkspaceFileLookup } from './ComposerForm';
import { PermissionPopover, WorkspacePopover } from './ComposerControls';
import type { FilePolicy, WorkspaceItem } from '../types';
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
  workspaces?: WorkspaceItem[];
  defaultWorkspaceParent?: string;
  permission: FilePolicy | null;
  defaultPreset?: FilePolicy['mode'];
  onPreset: (preset: string) => void;
  onSaveDefaultPreset?: (preset: FilePolicy['mode']) => Promise<void> | void;
  onSelectWorkspace?: (path: string) => Promise<void> | void;
  onWorkspaceInstructions?: (workspaceId?: string) => void;
  onChooseWorkspace: () => void;
  onCreateWorkspace?: (name: string, parentDir?: string) => Promise<{ ok: boolean; error?: string } | void>;
  onPickWorkspaceParent?: () => Promise<string | undefined>;
  onPlan: PlanAction;
  slashCommands?: SlashCommandLookup;
  workspaceFiles?: WorkspaceFileLookup;
  images?: PendingImage[];
  imageError?: string;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onDropFiles?: (files: File[]) => string[];
  onRemoveImage?: (attachmentId: string) => void;
  modelSwitcher?: ReactNode;
}) {
  const disabled = !props.bridgeReady || props.busy;
  const policy = props.permission;
  const showFullAccessWarning = policy?.mode === 'danger-full-access';
  const leadingTools = (
    <>
      {props.workspace && <WorkspacePopover
        workspace={props.workspace}
        workspaces={props.workspaces}
        defaultParent={props.defaultWorkspaceParent}
        readOnlyMode={policy?.mode === 'read-only'}
        disabled={disabled}
        onSelectWorkspace={props.onSelectWorkspace}
        onChooseWorkspace={props.onChooseWorkspace}
        onWorkspaceInstructions={props.onWorkspaceInstructions}
        onCreateWorkspace={props.onCreateWorkspace}
        onPickParent={props.onPickWorkspaceParent}
        onUseReadOnlyChat={() => props.onPreset('read-only')}
      />}
      <PermissionPopover
        policy={policy}
        disabled={disabled}
        defaultPreset={props.defaultPreset}
        onSaveAsDefault={props.onSaveDefaultPreset}
        onChangePreset={preset => props.onPreset(preset)}
      />
    </>
  );
  return <footer className="composer new-chat-composer" aria-label="新对话输入区">
    {props.error && <p className="composer-error" role="alert">{props.error}</p>}
    {props.imageError && <p className="composer-error" role="alert">{props.imageError}</p>}
    <ComposerForm value={props.draft} onChange={props.onDraft} onSend={props.onSend} disabled={disabled}
      inputLabel="新对话内容" placeholder="今天想做点什么？@ 引用工作区文件，/ 调用命令，支持拖拽或粘贴图片…" focusKey={props.focusKey}
      sendLabel={props.busy ? '发送中…' : '发送'} hasImages={Boolean(props.images?.length)}
      headerSlot={<ImageChips images={props.images || []} onRemove={id => props.onRemoveImage?.(id)} disabled={disabled} />}
      leadingTools={leadingTools}
      trailingTools={props.modelSwitcher}
      onPasteImage={props.onPasteImage} onDropFiles={props.onDropFiles}
      slashCommands={props.slashCommands} workspaceFiles={props.workspaceFiles} canStartGoal onPlan={props.onPlan} status="当前还没有会话。" />
    {showFullAccessWarning && <div className="file-policy-warning" role="note">
      {policy?.limitation}
    </div>}
    <div className="composer-caption-bar">
      <span className="composer-shortcut">Enter 发送 · Shift + Enter 换行 · 内容由 AI 生成，请核实重要信息</span>
    </div>
  </footer>;
}
