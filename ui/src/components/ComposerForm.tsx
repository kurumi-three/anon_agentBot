import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { SlashCommandsReply, TaskBridgeClient } from '../bridge/types';

export type SlashCommandLookup = TaskBridgeClient['slashCommands'];
type Catalog = Extract<SlashCommandsReply, { kind: 'catalog' }>;
type Feedback = Catalog | { kind: 'status' } | { kind: 'note' | 'error'; text: string };
type Invocation = { name: string; args: string };

function invocation(value: string): Invocation | null {
  if (/[\r\n]/.test(value)) return null;
  const match = /^\/([a-z][a-z0-9-]{0,47})(?:[ \t]+(.*))?$/.exec(value);
  return match ? { name: match[1], args: (match[2] || '').trim() } : null;
}

export function ComposerForm({
  value, onChange, onSend, disabled, hasImages, sendLabel, inputLabel, placeholder,
  focusKey = 0, onPasteImage, stopButton, slashCommands, status,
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
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  const lookup = useRef(false);
  const expanded = useRef<string | null>(null);
  const latestSend = useRef(onSend);
  const [reading, setReading] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const canSend = Boolean(value.trim()) || hasImages;

  useEffect(() => {
    if (focusKey > 0 && !disabled) input.current?.focus();
  }, [focusKey, disabled]);
  useEffect(() => { latestSend.current = onSend; }, [onSend]);
  useEffect(() => { if (expanded.current !== value) expanded.current = null; }, [value]);

  function send() {
    setFeedback(null);
    latestSend.current();
  }

  async function run({ name, args }: Invocation, fromDraft: boolean) {
    if (disabled || !slashCommands || lookup.current) return;
    if ((name === 'help' || name === 'status') && args) {
      setFeedback({ kind: 'error', text: `/${name} 不接收参数。` });
      return;
    }
    if (name === 'status') {
      setFeedback({ kind: 'status' });
      onChange('');
      return;
    }
    lookup.current = true;
    setReading(true);
    try {
      const reply = await slashCommands(name === 'help' ? '' : name);
      const editor = input.current;
      // The user may edit the draft or switch sessions during the lookup.
      if (!editor || (fromDraft && editor.value !== value)) return;
      if (reply.kind === 'catalog') {
        setFeedback(reply);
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

  return <>
    {feedback && <section className="slash-feedback" aria-label="命令反馈">
      <button type="button" className="tool-chip slash-close" aria-label="关闭命令反馈"
        onClick={() => setFeedback(null)}>关闭</button>
      {feedback.kind === 'catalog' ? <>
        <div className="slash-feedback-title">斜杠命令</div>
        <ul>
          <li><code>/help</code> 显示命令列表</li>
          <li><code>/status</code> 查看当前会话状态</li>
          {feedback.names.map(name => <li key={name}><code>/{name}</code>
            {name === 'review' ? ' 展开审查模板，例如 /review 权限' : ' 展开自定义模板'}</li>)}
        </ul>
        {feedback.directory && <div className="slash-template-location">
          模板目录：<code>{feedback.directory}</code><br />
          可在这里新建 <code>name.md</code>；<code>$ARGUMENTS</code> 代表命令后的文字。
        </div>}
      </> : <div className={feedback.kind === 'error' ? 'composer-error' : undefined}
        role={feedback.kind === 'error' ? 'alert' : 'status'}>
        {feedback.kind === 'status' ? status : feedback.text}
      </div>}
    </section>}
    <form className="composer-form" aria-busy={reading || undefined} onSubmit={event => { event.preventDefault(); submit(); }}>
      <textarea ref={input} value={value} aria-label={inputLabel} placeholder={placeholder} disabled={disabled}
        onChange={event => onChange(event.target.value)}
        onPaste={event => { if (onPasteImage?.(event)) event.preventDefault(); }}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
            event.preventDefault(); submit();
          }
        }} />
      {slashCommands && <button type="button" className="tool-chip slash-help" aria-label="查看斜杠命令"
        onClick={() => void run({ name: 'help', args: '' }, false)} disabled={disabled || reading}>命令</button>}
      {stopButton || <button className="toolbar-btn primary send-btn" type="submit" disabled={disabled || reading || !canSend}>
        {reading ? '读取中…' : sendLabel}
      </button>}
    </form>
  </>;
}
