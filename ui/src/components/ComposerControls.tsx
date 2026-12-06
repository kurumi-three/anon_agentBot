import { useEffect, useMemo, useRef, useState } from 'react';
import type { FilePolicy, WorkspaceItem } from '../types';

function normPath(path: string): string {
  return path.replace(/[\\/]+/g, '/').replace(/\/$/, '').toLowerCase();
}

/** 同名工作空间自动补充最短可区分父目录后缀（对照 DSH）。 */
export function disambiguateWorkspaces(items: WorkspaceItem[]): Array<WorkspaceItem & { disambiguator: string }> {
  const counts = new Map<string, number>();
  for (const item of items) {
    const key = item.name.trim().toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return items.map(item => {
    const key = item.name.trim().toLowerCase();
    if ((counts.get(key) || 0) <= 1) return { ...item, disambiguator: '' };
    const segments = item.path.replace(/[\\/]+/g, '/').split('/').filter(Boolean);
    const parent = segments.length >= 2 ? segments[segments.length - 2] : '';
    return { ...item, disambiguator: parent };
  });
}

function FolderIcon() {
  return <svg className="pill-icon" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.8l1.4 1.5h4.8A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5v-7Z" />
  </svg>;
}

function ShieldIcon() {
  return <svg className="pill-icon" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M8 1.8 13 3.8v3.7c0 3.1-2.1 5.6-5 6.7-2.9-1.1-5-3.6-5-6.7V3.8L8 1.8Z" />
    <path d="m5.8 8 1.5 1.5 3-3" />
  </svg>;
}

function ChevronIcon({ open }: { open: boolean }) {
  return <svg className={'pill-chevron' + (open ? ' open' : '')} viewBox="0 0 12 12" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M3 7.5 6 4.5l3 3" />
  </svg>;
}

function CheckIcon() {
  return <svg className="popover-check" viewBox="0 0 14 14" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="m2.8 7.3 2.8 2.8 5.6-6" />
  </svg>;
}

function useDismissiblePopover(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (ref.current && !ref.current.contains(event.target as Node)) onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open, onClose]);
  return ref;
}

export function WorkspacePopover(props: {
  workspace: { name: string; root: string; readScope?: string };
  workspaces?: WorkspaceItem[];
  defaultParent?: string;
  readOnlyMode?: boolean;
  disabled?: boolean;
  onSelectWorkspace?: (path: string) => Promise<void> | void;
  onWorkspaceInstructions?: (workspaceId?: string) => void;
  onChooseWorkspace: () => Promise<unknown> | void;
  onCreateWorkspace?: (name: string, parentDir?: string) => Promise<{ ok: boolean; error?: string } | void>;
  onPickParent?: () => Promise<string | undefined>;
  onUseReadOnlyChat?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [query, setQuery] = useState('');
  const [newName, setNewName] = useState('');
  const [parentDir, setParentDir] = useState(props.defaultParent || '');
  const [submitting, setSubmitting] = useState(false);
  const [createError, setCreateError] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);

  const close = () => {
    setOpen(false);
    setCreating(false);
    setQuery('');
    setCreateError('');
  };
  const anchorRef = useDismissiblePopover(open, close);

  useEffect(() => {
    if (props.defaultParent && !parentDir) setParentDir(props.defaultParent);
  }, [props.defaultParent, parentDir]);

  useEffect(() => {
    if (!open) return;
    const frame = window.requestAnimationFrame(() => {
      if (creating) nameRef.current?.focus();
      else searchRef.current?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [open, creating]);

  const mergedItems = useMemo(() => {
    const list: WorkspaceItem[] = [];
    const seen = new Set<string>();
    const push = (item: WorkspaceItem) => {
      const key = normPath(item.path);
      if (!key || seen.has(key)) return;
      seen.add(key);
      list.push(item);
    };
    for (const item of props.workspaces || []) push(item);
    if (props.workspace.root) {
      push({ id: 'current', name: props.workspace.name, path: props.workspace.root, exists: true, isActive: true });
    }
    return disambiguateWorkspaces(list);
  }, [props.workspaces, props.workspace.name, props.workspace.root]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return mergedItems;
    return mergedItems.filter(item =>
      item.name.toLowerCase().includes(needle) || item.path.toLowerCase().includes(needle),
    );
  }, [mergedItems, query]);

  const activeKey = normPath(props.workspace.root);

  const handleCreate = async () => {
    if (!props.onCreateWorkspace || submitting) return;
    const clean = newName.trim();
    if (!clean) {
      setCreateError('请输入工作空间名称');
      return;
    }
    setSubmitting(true);
    setCreateError('');
    try {
      const result = await props.onCreateWorkspace(clean, parentDir || undefined);
      if (result && !result.ok) {
        setCreateError(result.error || '创建工作空间失败');
        return;
      }
      setNewName('');
      close();
    } catch (error) {
      setCreateError(error instanceof Error ? error.message : '创建工作空间失败');
    } finally {
      setSubmitting(false);
    }
  };

  return <div className="composer-popover-anchor" ref={anchorRef}>
    <button
      type="button"
      className={'composer-pill composer-workspace' + (open ? ' open' : '')}
      disabled={props.disabled}
      aria-haspopup="dialog"
      aria-expanded={open}
      onClick={() => {
        if (props.disabled) return;
        setOpen(prev => !prev);
        setCreating(false);
        setCreateError('');
      }}
      title={`普通文件读取限于所选工作区并过滤凭据。工作区：${props.workspace.root}；点击切换或新建工作空间`}
    >
      <FolderIcon />
      <span className="composer-workspace-name">{props.workspace.name}</span>
      <ChevronIcon open={open} />
    </button>

    {open && <div className="composer-popover workspace-popover" role="dialog" aria-label="选择工作空间">
      {!creating ? <>
        <div className="workspace-popover-search">
          <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3 3" strokeLinecap="round" />
          </svg>
          <input
            ref={searchRef}
            type="text"
            value={query}
            onChange={event => setQuery(event.target.value)}
            placeholder="搜索工作空间"
            aria-label="搜索工作空间"
          />
        </div>
        <div className="workspace-popover-list" role="listbox" aria-label="已登记工作空间">
          {filtered.map(item => {
            const selected = normPath(item.path) === activeKey && !props.readOnlyMode;
            const missing = item.exists === false;
            return <button
              key={item.id + ':' + item.path}
              type="button"
              role="option"
              aria-selected={selected}
              disabled={missing || props.disabled}
              className={'workspace-popover-item' + (selected ? ' active' : '')}
              title={item.path}
              onClick={() => {
                close();
                void props.onSelectWorkspace?.(item.path);
              }}
            >
              <FolderIcon />
              <span className="workspace-popover-item-copy">
                <span className="workspace-popover-item-name">{item.name}</span>
                {item.disambiguator && <small>{item.disambiguator}</small>}
                {missing && <small className="warn">目录不存在</small>}
              </span>
              {selected && <CheckIcon />}
            </button>;
          })}
          {!filtered.length && <p className="workspace-popover-empty">没有匹配的工作空间</p>}
        </div>
        <div className="popover-divider" />
        <div className="workspace-popover-actions">
          {props.onCreateWorkspace && <button
            type="button"
            className="workspace-popover-action"
            onClick={() => { setCreating(true); setCreateError(''); setNewName(''); }}
          >
            <span className="action-glyph" aria-hidden="true">＋</span>
            <span>新建工作空间</span>
          </button>}
          <button
            type="button"
            className="workspace-popover-action"
            onClick={() => { close(); void props.onChooseWorkspace(); }}
          >
            <FolderIcon />
            <span>打开本地文件夹</span>
          </button>
          {props.onWorkspaceInstructions && <button type="button" className="workspace-popover-action"
            onClick={() => { close(); props.onWorkspaceInstructions?.(props.workspaces?.find(ws => normPath(ws.path) === normPath(props.workspace.root))?.id); }}>
            查看工作区指令
          </button>}
          {props.onUseReadOnlyChat && <button
            type="button"
            className={'workspace-popover-action' + (props.readOnlyMode ? ' active' : '')}
            onClick={() => { close(); props.onUseReadOnlyChat?.(); }}
          >
            <span className="action-glyph" aria-hidden="true">○</span>
            <span>仅纯聊天（不写入文件）</span>
            {props.readOnlyMode && <CheckIcon />}
          </button>}
        </div>
      </> : <div className="workspace-create-form">
        <div className="workspace-create-head">
          <button type="button" className="workspace-create-back" onClick={() => { setCreating(false); setCreateError(''); }}>
            ← 返回
          </button>
          <strong>新建工作空间</strong>
        </div>
        <label className="workspace-create-field">
          <span>工作空间名称</span>
          <input
            ref={nameRef}
            type="text"
            value={newName}
            disabled={submitting}
            maxLength={80}
            placeholder="例如：周报整理、文档写作"
            onChange={event => { setNewName(event.target.value); setCreateError(''); }}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void handleCreate();
              }
            }}
          />
        </label>
        <div className="workspace-create-parent">
          <span title={parentDir || props.defaultParent || ''}>
            存放于：{parentDir || props.defaultParent || '默认工作空间目录'}
          </span>
          {props.onPickParent && <button
            type="button"
            className="workspace-parent-btn"
            disabled={submitting}
            onClick={async () => {
              const picked = await props.onPickParent?.();
              if (picked) setParentDir(picked);
            }}
          >更改位置</button>}
        </div>
        {createError && <p className="workspace-create-error" role="alert">{createError}</p>}
        <div className="workspace-create-actions">
          <button type="button" disabled={submitting} onClick={() => { setCreating(false); setCreateError(''); }}>取消</button>
          <button type="button" className="primary" disabled={submitting || !newName.trim()} onClick={() => void handleCreate()}>
            {submitting ? '创建中…' : '创建并切换'}
          </button>
        </div>
      </div>}
    </div>}
  </div>;
}

export function PermissionPopover(props: {
  policy: FilePolicy | null | undefined;
  disabled?: boolean;
  onChangePreset: (preset: 'read-only' | 'workspace-write' | 'danger-full-access') => void;
  defaultPreset?: FilePolicy['mode'];
  onSaveAsDefault?: (preset: FilePolicy['mode']) => Promise<void> | void;
}) {
  const [open, setOpen] = useState(false);
  const [savingDefault, setSavingDefault] = useState(false);
  const close = () => setOpen(false);
  const anchorRef = useDismissiblePopover(open, close);

  const mode = props.policy?.mode || 'workspace-write';
  const isFull = mode === 'danger-full-access';
  const isReadOnly = mode === 'read-only';
  const canFullAccess = Boolean(props.policy?.fullAccessAvailable);
  const label = isFull ? '完全访问' : isReadOnly ? '仅只读' : '默认权限';
  const isDefault = props.defaultPreset ? props.defaultPreset === mode : false;

  const summary = isFull
    ? '当前已开启完全访问：允许跨目录读写与命令免确认自动执行（仍保护敏感凭据与 PersonAI 数据），联网工具正常可用。'
    : isReadOnly
      ? '当前为仅只读模式：禁止直接写入文件，执行命令或写入需经你确认。'
      : '当前为默认权限：工作区内可读可写并可直接运行命令；跨目录操作会请求你的确认。';

  return <div className="composer-popover-anchor" ref={anchorRef}>
    <button
      type="button"
      className={'composer-pill composer-permission-pill' + (isFull ? ' danger' : isReadOnly ? ' readonly' : '') + (open ? ' open' : '')}
      disabled={props.disabled}
      aria-label="会话文件权限"
      aria-haspopup="dialog"
      aria-expanded={open}
      onClick={() => { if (!props.disabled) setOpen(prev => !prev); }}
    >
      <ShieldIcon />
      <span>{label}</span>
      <ChevronIcon open={open} />
    </button>

    {open && <div className="composer-popover permission-popover" role="dialog" aria-label="会话权限设置">
      <p className="permission-popover-desc">{summary}</p>
      <div className="popover-divider" />
      <label className={'permission-popover-row' + (!canFullAccess && !isFull ? ' disabled' : '')}>
        <span className="permission-popover-label">
          <strong>允许完全访问</strong>
          {!canFullAccess && !isFull && <small>可在管理后台「通用设置 → 权限」中开启</small>}
        </span>
        <input
          type="checkbox"
          role="switch"
          className="popover-switch"
          aria-label="允许完全访问"
          checked={isFull}
          disabled={props.disabled || (!canFullAccess && !isFull)}
          onChange={event => props.onChangePreset(event.target.checked ? 'danger-full-access' : 'workspace-write')}
        />
      </label>
      <label className="permission-popover-row secondary">
        <span className="permission-popover-label">
          <span>仅只读模式</span>
          <small>禁止写入或修改工作区文件</small>
        </span>
        <input
          type="checkbox"
          role="switch"
          className="popover-switch"
          aria-label="仅只读模式"
          checked={isReadOnly}
          disabled={props.disabled}
          onChange={event => props.onChangePreset(event.target.checked ? 'read-only' : 'workspace-write')}
        />
      </label>
      {props.onSaveAsDefault && <div className="permission-popover-footer">
        {isDefault
          ? <span className="permission-default-tag">已设为新对话默认</span>
          : <button
              type="button"
              className="permission-default-btn"
              disabled={props.disabled || savingDefault}
              onClick={async () => {
                setSavingDefault(true);
                try { await props.onSaveAsDefault?.(mode); }
                finally { setSavingDefault(false); }
              }}
            >{savingDefault ? '保存中…' : '设为新对话默认权限'}</button>}
      </div>}
      {props.policy?.networkTools === 'blocked' && <p className="permission-popover-note">
        联网工具已在本会话永久关闭，需要联网时请新建会话。
      </p>}
    </div>}
  </div>;
}
