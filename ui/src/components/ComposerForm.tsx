import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { SlashCommandsReply, TaskBridgeClient, WorkspaceFileItem, WorkspaceFilesReply } from '../bridge/types';

export type SlashCommandLookup = TaskBridgeClient['slashCommands'];
export type WorkspaceFileLookup = (query: string) => Promise<WorkspaceFilesReply>;
type MentionMatch = { start: number; end: number; query: string };

export function detectAtMention(value: string, caret: number): MentionMatch | null {
  const safeCaret = Math.max(0, Math.min(caret, value.length));
  const before = value.slice(0, safeCaret);
  const match = /(?:^|[\s\n])@([^\s@]{0,80})$/.exec(before);
  if (!match) return null;
  const query = match[1] || '';
  const atPos = safeCaret - query.length - 1;
  return { start: atPos, end: safeCaret, query };
}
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

const GOAL_COMMAND: CommandItem = {
  name: 'goal',
  group: 'builtin',
  description: '开始一个可以自动续跑的任务',
  badge: '内置',
};

const PLAN_COMMAND: CommandItem = { name: 'plan', group: 'builtin', description: '先出方案，批准后执行', badge: '计划' };

export type PlanAction = (instruction: string, runtimeKind?: string) => Promise<boolean>;
export type CompactAction = (focus: string) => Promise<{ ok: boolean; message?: string; error?: string }>;

export function ComposerForm({
  value, onChange, onSend, onAlternateSend, alternateSendOption, disabled, hasImages, sendLabel, sendTitle, inputLabel, placeholder,
  focusKey = 0, onPasteImage, onDropFiles, stopButton, slashCommands, workspaceFiles, status, onCompact, onPlan, canStartGoal = false,
  headerSlot, leadingTools, trailingTools,
}: {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onAlternateSend?: () => void;
  /** 忙时另一种发送方式；给了就在主按钮旁挂一个箭头菜单，鼠标和触屏也能切换。 */
  alternateSendOption?: { label: string; hint: string };
  disabled: boolean;
  hasImages: boolean;
  sendLabel: string;
  sendTitle?: string;
  inputLabel: string;
  placeholder: string;
  focusKey?: number;
  onPasteImage?: (event: { clipboardData: DataTransfer | null }) => boolean;
  onDropFiles?: (files: File[]) => string[];
  stopButton?: ReactNode;
  slashCommands?: SlashCommandLookup;
  workspaceFiles?: WorkspaceFileLookup;
  status: string;
  onCompact?: CompactAction;
  onPlan?: PlanAction;
  canStartGoal?: boolean;
  /** 紧贴输入框上方的附属区（例如待发送图片缩略卡）。 */
  headerSlot?: ReactNode;
  /** 输入卡底栏左侧的紧凑控件（工作区、权限等）。 */
  leadingTools?: ReactNode;
  /** 输入卡底栏右侧发送键之前的紧凑控件（模型切换、上下文环形指示器等）。 */
  trailingTools?: ReactNode;
}) {
  const anchor = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const lookup = useRef(false);
  const catalogReq = useRef(0);
  const expanded = useRef<string | null>(null);
  const latestSend = useRef(onSend);
  const [reading, setReading] = useState(false);
  const [planRunner, setPlanRunner] = useState<'chat_api' | 'codex_cli'>('chat_api');
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [paletteMode, setPaletteMode] = useState<PaletteMode>('closed');
  const [activeIndex, setActiveIndex] = useState(0);
  const [copiedDir, setCopiedDir] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [splitOpen, setSplitOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [mention, setMention] = useState<MentionMatch | null>(null);
  const [mentionFiles, setMentionFiles] = useState<WorkspaceFileItem[]>([]);
  const [mentionLoading, setMentionLoading] = useState(false);
  const [mentionIndex, setMentionIndex] = useState(0);
  const mentionReq = useRef(0);
  const splitRef = useRef<HTMLDivElement>(null);
  const caretRef = useRef<HTMLButtonElement>(null);
  const splitMenuItemRef = useRef<HTMLButtonElement>(null);
  const planDraft = /^\/plan\s([\s\S]*)$/.exec(value)?.[1];
  const planning = Boolean(onPlan) && planDraft !== undefined;
  const canSend = planning ? !!planDraft?.trim() : Boolean(value.trim()) || hasImages;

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
  const mentionOpen = Boolean(workspaceFiles) && !disabled && !paletteOpen && !planning && mention !== null;
  const safeMentionIndex = mentionFiles.length ? Math.min(mentionIndex, mentionFiles.length - 1) : 0;

  useEffect(() => {
    if (!mentionOpen || !workspaceFiles || !mention) return;
    const seq = ++mentionReq.current;
    setMentionLoading(true);
    const timer = window.setTimeout(() => {
      void workspaceFiles(mention.query).then(reply => {
        if (mentionReq.current !== seq) return;
        setMentionFiles(reply.ok ? reply.files : []);
        setMentionIndex(0);
      }).catch(() => {
        if (mentionReq.current === seq) setMentionFiles([]);
      }).finally(() => {
        if (mentionReq.current === seq) setMentionLoading(false);
      });
    }, 80);
    return () => window.clearTimeout(timer);
  }, [mentionOpen, mention?.query, workspaceFiles]);

  useEffect(() => {
    if (!mentionOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (anchor.current && !anchor.current.contains(event.target as Node)) setMention(null);
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [mentionOpen]);

  const insertMention = (file: WorkspaceFileItem) => {
    if (!mention) return;
    const inserted = `@${file.path} `;
    const next = value.slice(0, mention.start) + inserted + value.slice(mention.end);
    const nextCaret = mention.start + inserted.length;
    setMention(null);
    onChange(next);
    window.setTimeout(() => {
      const el = input.current;
      if (el) {
        el.focus();
        el.setSelectionRange(nextCaret, nextCaret);
      }
    }, 0);
  };

  const items = useMemo<CommandItem[]>(() => {
    const builtins = [
      ...BUILTIN_COMMANDS,
      ...(onCompact ? [COMPACT_COMMAND] : []),
      ...(onPlan ? [PLAN_COMMAND] : []),
      ...(canStartGoal ? [GOAL_COMMAND] : []),
    ];
    const names = (catalog?.names || []).filter(name => name !== 'plan' && (!canStartGoal || name !== GOAL_COMMAND.name));
    const templates: CommandItem[] = names.map(name => ({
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
  }, [catalog, filter, onCompact, onPlan, canStartGoal]);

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

  const hasSplit = Boolean(alternateSendOption && onAlternateSend && !planning);

  useEffect(() => {
    if (!hasSplit || disabled || reading || !canSend) setSplitOpen(false);
  }, [hasSplit, disabled, reading, canSend]);

  useEffect(() => {
    if (!splitOpen) return;
    splitMenuItemRef.current?.focus();
    const onPointerDown = (event: PointerEvent) => {
      if (splitRef.current && !splitRef.current.contains(event.target as Node)) setSplitOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        setSplitOpen(false);
        caretRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [splitOpen]);

  function send() {
    setPaletteMode('closed');
    setSplitOpen(false);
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
    if (item.name === 'plan') {
      onChange('/plan ' + (planning ? planDraft : slashPrefix(value) !== null ? '' : value));
      setPaletteMode('closed');
      setFeedback(null);
      input.current?.focus();
      return;
    }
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
    if (/^\/plan(?:\s|$)/.test(value)) {
      setPaletteMode('closed');
      if (!onPlan) {
        setFeedback({ kind: 'error', text: '请在新对话或空闲的桌宠聊天中发起计划。' });
        return;
      }
      const instruction = (planDraft || '').trim();
      if (instruction === 'off' || instruction === '/plan off') { onChange(''); setFeedback(null); return; }
      if (!instruction) { selectCommand(PLAN_COMMAND); return; }
      if (hasImages) {
        setFeedback({ kind: 'error', text: '当前委托计划只接收文字。请移除附件后生成方案，或退出计划模式发送图片。' });
        return;
      }
      lookup.current = true;
      setReading(true);
      setFeedback(null);
      const editor = input.current;
      const planPromise = planRunner === 'codex_cli' ? onPlan(instruction, 'codex_cli') : onPlan(instruction);
      void planPromise.then(created => {
        if (created && editor && input.current === editor && editor.value === planDraft) onChange('');
      }).catch(error => {
        if (input.current === editor) setFeedback({ kind: 'error', text: error instanceof Error ? error.message : '未能提交计划。' });
      }).finally(() => {
        lookup.current = false;
        if (input.current) setReading(false);
      });
      return;
    }
    const command = slashCommands && expanded.current !== value ? invocation(value) : null;
    if (command && !(canStartGoal && command.name === GOAL_COMMAND.name)) void run(command, true);
    else send();
  };

  const builtinItems = items.filter(item => item.group === 'builtin');
  const templateItems = items.filter(item => item.group === 'template');
  const ordered = [...builtinItems, ...templateItems];

  const handleInputChange = (next: string, caret?: number) => {
    onChange(next);
    if (workspaceFiles && !planning) {
      const match = detectAtMention(next, caret ?? next.length);
      setMention(match);
    } else if (mention) {
      setMention(null);
    }
    if (!slashCommands) return;
    const prefix = slashPrefix(next);
    if (prefix !== null) {
      setPaletteMode('typing');
      setMention(null);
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
    {mentionOpen && mention && <section className="slash-palette mention-palette" role="listbox" aria-label="引用工作区文件">
      <div className="slash-palette-head">
        <span className="slash-palette-title">
          引用工作区文件{mention.query ? <small> · 匹配 “@{mention.query}”</small> : ''}
        </span>
        <button type="button" className="slash-palette-close" aria-label="关闭文件菜单"
          onClick={() => setMention(null)}>Esc</button>
      </div>
      <div className="slash-palette-body">
        {mentionFiles.length === 0 ? (
          <div className="slash-palette-empty">
            {mentionLoading ? '正在索引工作区文件…' : '当前工作区没有匹配的文件。'}
          </div>
        ) : (
          mentionFiles.map((file, idx) => {
            const active = idx === safeMentionIndex;
            return (
              <button
                key={file.path}
                type="button"
                role="option"
                aria-selected={active}
                className={'slash-palette-item mention-item' + (active ? ' active' : '')}
                onMouseEnter={() => setMentionIndex(idx)}
                onMouseDown={event => event.preventDefault()}
                onClick={() => insertMention(file)}
              >
                <code className="slash-palette-name">{file.name}</code>
                <span className="slash-palette-desc">{file.path}</span>
              </button>
            );
          })
        )}
      </div>
      <div className="slash-palette-foot">
        <span className="slash-palette-keys">↑↓ 选择 · Tab/Enter 插入引用 · Esc 关闭</span>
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
    <form
      className={'composer-form' + (planning ? ' is-planning' : '') + (dragging ? ' is-dragging' : '')}
      aria-busy={reading || undefined}
      onSubmit={event => { event.preventDefault(); submit(); }}
      onDragOver={event => {
        if (disabled) return;
        if (Array.from(event.dataTransfer?.types || []).includes('Files')) {
          event.preventDefault();
          if (!dragging) setDragging(true);
        }
      }}
      onDragLeave={event => {
        if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
        setDragging(false);
      }}
      onDrop={event => {
        const files = Array.from(event.dataTransfer?.files || []);
        if (!files.length) return;
        event.preventDefault();
        setDragging(false);
        if (disabled) return;
        const others = onDropFiles ? onDropFiles(files) : files.map(f => f.name).filter(Boolean);
        if (others.length > 0) {
          const refs = others.map(name => `@${name}`).join(' ');
          const sep = value && !/\s$/.test(value) ? ' ' : '';
          onChange(`${value}${sep}${refs} `);
          input.current?.focus();
        }
      }}
    >
      {dragging && <div className="composer-drop-banner" aria-hidden="true">松开以添加图片或引用文件</div>}
      {headerSlot}
      <textarea ref={input} value={planning ? planDraft : value} aria-label={inputLabel}
        placeholder={planning ? '描述任务目标，先生成方案供你审阅…' : placeholder} disabled={disabled || (planning && reading)}
        onChange={event => handleInputChange(planning ? '/plan ' + event.target.value : event.target.value, event.target.selectionStart ?? undefined)}
        onPaste={event => { if (onPasteImage?.(event)) event.preventDefault(); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (mentionOpen) {
            if (event.key === 'Escape') {
              event.preventDefault();
              setMention(null);
              return;
            }
            if (mentionFiles.length > 0) {
              if (event.key === 'ArrowDown') {
                event.preventDefault();
                setMentionIndex(prev => (prev + 1) % mentionFiles.length);
                return;
              }
              if (event.key === 'ArrowUp') {
                event.preventDefault();
                setMentionIndex(prev => (prev - 1 + mentionFiles.length) % mentionFiles.length);
                return;
              }
              if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
                event.preventDefault();
                insertMention(mentionFiles[safeMentionIndex]);
                return;
              }
            }
          }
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
            if ((event.ctrlKey || event.metaKey) && onAlternateSend && !/^\/plan(?:\s|$)/.test(value)) {
              onAlternateSend();
            } else {
              submit();
            }
          }
        }} />
      <div className="composer-form-bar">
        <div className="composer-form-tools">
          {slashCommands && <button type="button" className={'composer-icon-btn slash-help' + (paletteOpen ? ' active' : '')}
            aria-label="查看斜杠命令" aria-expanded={paletteOpen}
            title="输入 / 或点击打开命令菜单"
            onClick={handleTogglePalette} disabled={disabled || reading}>
            <svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true">
              <path d="M8 3.2v9.6M3.2 8h9.6" />
            </svg>
          </button>}
          {leadingTools}
          {!planning && onPlan && <button type="button" className="composer-mode-pill plan-toggle" aria-label="开启计划模式"
            title="先生成方案，你批准后再执行 (/plan)"
            disabled={disabled || reading} onClick={() => { onChange(value ? `/plan ${value}` : '/plan '); setFeedback(null); input.current?.focus(); }}>
            <svg viewBox="0 0 16 16" width="13.5" height="13.5" fill="none" stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="2.5" y="2.2" width="11" height="11.6" rx="2.2" />
              <path d="M5.3 5.8h5.4M5.3 8.5h5.4M5.3 11.2h3.2" />
            </svg>
            <span>计划</span>
          </button>}
          {planning && <>
            <button type="button" className="composer-mode-pill plan-toggle active" aria-label="退出计划模式"
              title="点击退出计划模式"
              disabled={reading} onClick={() => { onChange(planDraft || ''); setFeedback(null); input.current?.focus(); }}>
              <svg viewBox="0 0 16 16" width="13.5" height="13.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <rect x="2.5" y="2.2" width="11" height="11.6" rx="2.2" />
                <path d="M5.3 5.8h5.4M5.3 8.5h5.4M5.3 11.2h3.2" />
              </svg>
              <span>计划模式</span>
              <span className="composer-mode-close" aria-hidden="true">×</span>
            </button>
            <div className="plan-runner-segmented" role="group" aria-label="计划执行器">
              <button
                type="button"
                className={'plan-runner-tab' + (planRunner === 'chat_api' ? ' active' : '')}
                aria-pressed={planRunner === 'chat_api'}
                disabled={reading}
                title="使用内置 Harness 执行批准后的方案"
                onClick={() => setPlanRunner('chat_api')}
              >内置</button>
              <button
                type="button"
                className={'plan-runner-tab' + (planRunner === 'codex_cli' ? ' active' : '')}
                aria-pressed={planRunner === 'codex_cli'}
                disabled={reading}
                title="交给外部 Codex CLI 执行批准后的方案"
                onClick={() => setPlanRunner('codex_cli')}
              >Codex</button>
            </div>
          </>}
        </div>
        <div className="composer-form-actions">
          {trailingTools}
          {stopButton || (() => {
            const labelText = reading ? (planning ? '提交中…' : '读取中…') : planning ? '生成方案' : sendLabel;
            const iconOnly = !reading && !planning && !hasSplit && labelText === '发送';
            return <div className={'send-split' + (hasSplit ? ' has-split' : '')} ref={splitRef}>
              <button
                className={'toolbar-btn primary send-btn' + (iconOnly ? ' is-icon-only' : '')}
                title={sendTitle || labelText}
                aria-label={labelText}
                type="submit"
                disabled={disabled || reading || !canSend}
              >
                <svg className="send-btn-icon" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M8 12.6V3.6M4.3 7.3 8 3.5l3.7 3.8" />
                </svg>
                <span className="send-btn-label">{labelText}</span>
              </button>
              {hasSplit && alternateSendOption && onAlternateSend && <button
                ref={caretRef}
                type="button" className="toolbar-btn primary send-btn-caret"
                aria-label={`改用${alternateSendOption.label}`}
                aria-haspopup="menu" aria-expanded={splitOpen}
                title={`改用${alternateSendOption.label}`}
                disabled={disabled || reading || !canSend}
                onClick={() => setSplitOpen(open => !open)}>
                <svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="m4 6 4 4 4-4" />
                </svg>
              </button>}
              {splitOpen && hasSplit && alternateSendOption && onAlternateSend && <div className="send-split-menu" role="menu">
                <button ref={splitMenuItemRef} type="button" role="menuitem" className="send-split-item"
                  onClick={() => { setSplitOpen(false); onAlternateSend(); }}>
                  <strong>{alternateSendOption.label}</strong>
                  <small>{alternateSendOption.hint}</small>
                </button>
              </div>}
            </div>;
          })()}
        </div>
      </div>
    </form>
  </div>;
}
