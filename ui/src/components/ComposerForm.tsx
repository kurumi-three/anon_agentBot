import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { SlashCommandsReply, TaskBridgeClient } from '../bridge/types';

export type SlashCommandLookup = TaskBridgeClient['slashCommands'];
type Catalog = Extract<SlashCommandsReply, { kind: 'catalog' }>;
type Feedback = { kind: 'status' } | { kind: 'note' | 'error'; text: string };
type Invocation = { name: string; args: string };
type PaletteMode = 'closed' | 'button' | 'typing';

type CommandItem = {
  name: string;
  group: 'builtin' | 'template';
  description: string;
  badge: string;
};

function invocation(value: string): Invocation | null {
  if (/[\r\n]/.test(value)) return null;
  const match = /^\/([a-z][a-z0-9-]{0,47})(?:[ \t]+(.*))?$/.exec(value);
  return match ? { name: match[1], args: (match[2] || '').trim() } : null;
}

function slashPrefix(value: string): string | null {
  if (/[\r\n]/.test(value)) return null;
  const match = /^\/([a-zA-Z0-9-]{0,47})$/.exec(value);
  return match ? match[1].toLowerCase() : null;
}

function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    return navigator.clipboard.writeText(text).then(() => true).catch(() => fallbackCopy(text));
  }
  return Promise.resolve(fallbackCopy(text));
}

function fallbackCopy(text: string): boolean {
  try {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

const BUILTIN_COMMANDS: CommandItem[] = [
  { name: 'status', group: 'builtin', description: '查看当前会话状态', badge: '即时' },
  { name: 'help', group: 'builtin', description: '刷新并显示全部斜杠命令', badge: '内置' },
];
const COMPACT_COMMAND: CommandItem = {
  name: 'compact',
  group: 'builtin',
  description: '压缩本会话较早对话以释放上下文（可附保留重点）',
  badge: '即时',
};

export type CompactAction = (focus: string) => Promise<{ ok: boolean; message?: string; error?: string }>;

export function ComposerForm({
  value, onChange, onSend, disabled, hasImages, sendLabel, inputLabel, placeholder,
  focusKey = 0, onPasteImage, stopButton, slashCommands, status, onCompact,
}: {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  disabled: boolean;
  hasImages: boolean;
  sendLabel: string;
  inputLabel: string;
  placeholder: string;
  focusKey?: number;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  stopButton?: ReactNode;
  slashCommands?: SlashCommandLookup;
  status: string;
  onCompact?: CompactAction;
}) {
  const anchor = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const lookup = useRef(false);
  const catalogReq = useRef(0);
  const expanded = useRef<string | null>(null);
  const latestSend = useRef(onSend);
  const [reading, setReading] = useState(false);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [paletteMode, setPaletteMode] = useState<PaletteMode>('closed');
  const [activeIndex, setActiveIndex] = useState(0);
  const [copiedDir, setCopiedDir] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const canSend = Boolean(value.trim()) || hasImages;

  useEffect(() => {
    if (focusKey > 0 && !disabled) input.current?.focus();
  }, [focusKey, disabled]);
  useEffect(() => { latestSend.current = onSend; }, [onSend]);
  useEffect(() => { if (expanded.current !== value) expanded.current = null; }, [value]);
  useEffect(() => {
    const el = input.current;
    if (!el) return;
    el.style.height = '';
    if (value && el.scrollHeight > el.clientHeight) {
      el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
    }
  }, [value]);

  const filter = paletteMode === 'typing' ? (slashPrefix(value) ?? '') : '';
  const paletteOpen = Boolean(slashCommands) && !disabled && paletteMode !== 'closed'
    && (paletteMode === 'button' || slashPrefix(value) !== null);

  const items = useMemo<CommandItem[]>(() => {
    const builtins = onCompact ? [...BUILTIN_COMMANDS, COMPACT_COMMAND] : BUILTIN_COMMANDS;
    const templates: CommandItem[] = (catalog?.names || []).map(name => ({
      name,
      group: 'template',
      description: name === 'review' ? '展开审查模板，例如 /review 权限' : '展开自定义模板（支持 $ARGUMENTS）',
      badge: '模板',
    }));
    const all = [...builtins, ...templates];
    if (!filter) return all;
    const matched = all.filter(item =>
      item.name.toLowerCase().includes(filter) || item.description.toLowerCase().includes(filter));
    return matched.sort((a, b) => {
      const aStarts = a.name.startsWith(filter) ? 0 : 1;
      const bStarts = b.name.startsWith(filter) ? 0 : 1;
      return aStarts - bStarts;
    });
  }, [catalog, filter, onCompact]);

  const safeIndex = items.length ? Math.min(activeIndex, items.length - 1) : 0;

  useEffect(() => {
    setActiveIndex(0);
  }, [filter, paletteMode]);

  useEffect(() => {
    if (!paletteOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (anchor.current && !anchor.current.contains(event.target as Node)) {
        setPaletteMode('closed');
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [paletteOpen]);

  async function loadCatalog(force = false) {
    if (!slashCommands || (!force && catalog)) return;
    const seq = ++catalogReq.current;
    setCatalogLoading(true);
    try {
      const reply = await slashCommands('');
      if (catalogReq.current !== seq || !input.current) return;
      if (reply.kind === 'catalog') {
        setCatalog(reply);
      } else if (reply.kind === 'error') {
        setFeedback({ kind: 'error', text: reply.error });
        setPaletteMode('closed');
      }
    } catch {
      if (catalogReq.current === seq && input.current) {
        setFeedback({ kind: 'error', text: '命令列表读取失败，请重试。' });
      }
    } finally {
      if (catalogReq.current === seq && input.current) setCatalogLoading(false);
    }
  }

  function send() {
    setPaletteMode('closed');
    setFeedback(null);
    latestSend.current();
  }

  async function executeCompact(focus: string, clearDraft: boolean) {
    if (disabled || lookup.current) return;
    setPaletteMode('closed');
    if (!onCompact) {
      setFeedback({ kind: 'error', text: '当前还没有可压缩的对话记录，请在已有会话中使用 /compact。' });
      return;
    }
    if (clearDraft) onChange('');
    lookup.current = true;
    setReading(true);
    setFeedback({ kind: 'note', text: '正在压缩当前会话较早对话…' });
    try {
      const reply = await onCompact(focus);
      if (!input.current) return;
      if (reply.ok) {
        setFeedback({ kind: 'note', text: reply.message || '上下文压缩已完成。' });
      } else {
        setFeedback({ kind: 'error', text: reply.error || '上下文压缩失败，请稍后重试。' });
      }
    } catch {
      if (input.current) setFeedback({ kind: 'error', text: '上下文压缩请求失败，请重试。' });
    } finally {
      lookup.current = false;
      if (input.current) setReading(false);
    }
  }

  function selectCommand(item: CommandItem) {
    if (item.name === 'status') {
      setPaletteMode('closed');
      setFeedback({ kind: 'status' });
      if (value.startsWith('/')) onChange('');
      input.current?.focus();
      return;
    }
    if (item.name === 'compact') {
      void executeCompact('', value.startsWith('/'));
      input.current?.focus();
      return;
    }
    if (item.name === 'help') {
      if (value.startsWith('/')) onChange('');
      setFeedback(null);
      setPaletteMode('button');
      void loadCatalog(true);
      input.current?.focus();
      return;
    }
    const next = `/${item.name} `;
    setPaletteMode('closed');
    setFeedback(null);
    onChange(next);
    window.requestAnimationFrame(() => {
      const editor = input.current;
      if (!editor) return;
      editor.focus();
      editor.setSelectionRange(next.length, next.length);
    });
  }

  async function run({ name, args }: Invocation, fromDraft: boolean) {
    if (disabled || !slashCommands || lookup.current) return;
    if ((name === 'help' || name === 'status') && args) {
      setPaletteMode('closed');
      setFeedback({ kind: 'error', text: `/${name} 不接收参数。` });
      return;
    }
    if (name === 'status') {
      setPaletteMode('closed');
      setFeedback({ kind: 'status' });
      onChange('');
      return;
    }
    if (name === 'compact') {
      await executeCompact(args, fromDraft);
      return;
    }
    if (name === 'help') {
      setFeedback(null);
      if (fromDraft) onChange('');
      setPaletteMode('button');
      void loadCatalog(true);
      return;
    }
    lookup.current = true;
    setReading(true);
    try {
      const reply = await slashCommands(name);
      const editor = input.current;
      // The user may edit the draft or switch sessions during the lookup.
      if (!editor || (fromDraft && editor.value !== value)) return;
      if (reply.kind === 'catalog') {
        setCatalog(reply);
        setPaletteMode('button');
        if (fromDraft) onChange('');
      } else if (reply.kind === 'template') {
        const parts = reply.body.split('$ARGUMENTS');
        const length = parts.reduce((sum, part) => sum + part.length, (parts.length - 1) * args.length);
        if (length > 32_768) {
          setFeedback({ kind: 'error', text: '展开后的文字太长，请缩短模板或参数。' });
          return;
        }
        const draft = parts.join(args);
        if (!draft.trim()) {
          setFeedback({ kind: 'error', text: '这个模板需要参数。' });
          return;
        }
        expanded.current = draft;
        setPaletteMode('closed');
        onChange(draft);
        setFeedback({ kind: 'note', text: `已展开 /${name}，检查后再发送。` });
        editor.focus();
      } else if (reply.kind === 'unknown') {
        send();
      } else {
        setFeedback({ kind: 'error', text: reply.error });
      }
    } catch {
      if (input.current) setFeedback({ kind: 'error', text: '命令模板读取失败，请重试。' });
    } finally {
      lookup.current = false;
      if (input.current) setReading(false);
    }
  }

  const submit = () => {
    if (disabled || lookup.current || !canSend) return;
    const command = slashCommands && expanded.current !== value ? invocation(value) : null;
    if (command) void run(command, true);
    else send();
  };

  const builtinItems = items.filter(item => item.group === 'builtin');
  const templateItems = items.filter(item => item.group === 'template');
  const ordered = [...builtinItems, ...templateItems];

  const handleInputChange = (next: string) => {
    onChange(next);
    if (!slashCommands) return;
    const prefix = slashPrefix(next);
    if (prefix !== null) {
      setPaletteMode('typing');
      void loadCatalog(false);
    } else if (paletteMode === 'typing') {
      setPaletteMode('closed');
    }
  };

  const handleTogglePalette = () => {
    if (paletteOpen) {
      setPaletteMode('closed');
      return;
    }
    setFeedback(null);
    setPaletteMode('button');
    void loadCatalog(true);
    input.current?.focus();
  };

  const renderItem = (item: CommandItem) => {
    const idx = ordered.indexOf(item);
    const active = idx === safeIndex;
    return <button key={item.name} type="button" role="option" aria-selected={active}
      className={'slash-palette-item' + (active ? ' active' : '')}
      onMouseEnter={() => setActiveIndex(idx)}
      onMouseDown={event => event.preventDefault()}
      onClick={() => selectCommand(item)}>
      <code className="slash-palette-name">/{item.name}</code>
      <span className="slash-palette-desc">{item.description}</span>
      <span className={'slash-palette-badge ' + item.group}>{item.badge}</span>
    </button>;
  };

  return <div ref={anchor} className="composer-slash-anchor">
    {paletteOpen && <section className="slash-palette" role="listbox" aria-label="斜杠命令菜单">
      <div className="slash-palette-head">
        <span className="slash-palette-title">
          斜杠命令{filter ? <small> · 匹配 “/{filter}”</small> : ''}
        </span>
        <button type="button" className="slash-palette-close" aria-label="关闭命令菜单"
          onClick={() => setPaletteMode('closed')}>Esc</button>
      </div>
      <div className="slash-palette-body">
        {ordered.length === 0
          ? <div className="slash-palette-empty">
            {catalogLoading ? '正在加载自定义模板…' : `未找到匹配 /${filter} 的命令，直接按 Enter 将按普通消息发送。`}
          </div>
          : <>
            {builtinItems.length > 0 && <div className="slash-palette-group">
              <div className="slash-palette-group-label">内置命令</div>
              {builtinItems.map(renderItem)}
            </div>}
            {templateItems.length > 0 && <div className="slash-palette-group">
              <div className="slash-palette-group-label">提示词模板</div>
              {templateItems.map(renderItem)}
            </div>}
            {catalogLoading && templateItems.length === 0 && <div className="slash-palette-loading">正在读取模板…</div>}
          </>}
      </div>
      <div className="slash-palette-foot">
        <span className="slash-palette-keys">↑↓ 选择 · Tab/Enter 填入 · Esc 关闭</span>
        {catalog?.directory && <button type="button" className="slash-dir-btn"
          title={`模板目录：${catalog.directory}（新建 name.md，使用 $ARGUMENTS 接收参数）`}
          onClick={() => {
            void copyText(catalog.directory).then(ok => {
              if (!ok) return;
              setCopiedDir(true);
              window.setTimeout(() => setCopiedDir(false), 1800);
            });
          }}>
          {copiedDir ? '已复制模板目录' : '复制模板目录'}
        </button>}
      </div>
    </section>}
    {feedback && <section className="slash-feedback" aria-label="命令反馈">
      <div className={feedback.kind === 'error' ? 'composer-error' : 'slash-feedback-text'}
        role={feedback.kind === 'error' ? 'alert' : 'status'}>
        {feedback.kind === 'status' ? status : feedback.text}
      </div>
      <button type="button" className="tool-chip slash-close" aria-label="关闭命令反馈"
        onClick={() => setFeedback(null)}>关闭</button>
    </section>}
    <form className="composer-form" aria-busy={reading || undefined} onSubmit={event => { event.preventDefault(); submit(); }}>
      <textarea ref={input} value={value} aria-label={inputLabel} placeholder={placeholder} disabled={disabled}
        onChange={event => handleInputChange(event.target.value)}
        onPaste={event => { if (onPasteImage?.(event)) event.preventDefault(); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (paletteOpen) {
            if (event.key === 'Escape') {
              event.preventDefault();
              setPaletteMode('closed');
              return;
            }
            if (ordered.length > 0) {
              if (event.key === 'ArrowDown') {
                event.preventDefault();
                setActiveIndex(prev => (prev + 1) % ordered.length);
                return;
              }
              if (event.key === 'ArrowUp') {
                event.preventDefault();
                setActiveIndex(prev => (prev - 1 + ordered.length) % ordered.length);
                return;
              }
              if (event.key === 'Tab') {
                event.preventDefault();
                selectCommand(ordered[safeIndex]);
                return;
              }
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                const current = ordered[safeIndex];
                if (paletteMode === 'typing' && value === `/${current.name}`) submit();
                else selectCommand(current);
                return;
              }
            }
          }
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            submit();
          }
        }} />
      <div className="composer-form-actions">
        {slashCommands && <button type="button" className={'tool-chip slash-help' + (paletteOpen ? ' active' : '')}
          aria-label="查看斜杠命令" aria-expanded={paletteOpen}
          title="输入 / 或点击打开命令菜单"
          onClick={handleTogglePalette} disabled={disabled || reading}>/ 命令</button>}
        {stopButton || <button className="toolbar-btn primary send-btn" type="submit" disabled={disabled || reading || !canSend}>
          {reading ? '读取中…' : sendLabel}
        </button>}
      </div>
    </form>
  </div>;
}
