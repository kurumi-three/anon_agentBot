import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { ChatModelSelection, ChatModelsReply } from '../bridge/types';
import { PopoverSelect } from '../components/PopoverSelect';
import './model-switcher.css';
import { ReasoningSelector } from './ReasoningSelector';
import type { ReasoningEffort } from '../lib/reasoning';

type Props = {
  bridge: TaskBridgeClient | null;
  onMessage: (message: string) => void;
  onSettings: () => void;
  sessionId?: string;
  reasoningDraft?: ReasoningEffort;
  onReasoningDraft?: (value: ReasoningEffort) => void;
  reasoningDisabled?: boolean;
  variant?: 'topbar' | 'composer';
};

/** One default selection shared by the workbench, pet and QQ. */
export function ModelSwitcher({
  bridge,
  onMessage,
  onSettings,
  sessionId,
  reasoningDraft,
  onReasoningDraft,
  reasoningDisabled,
  variant = 'topbar',
}: Props) {
  const [selection, setSelection] = useState<ChatModelSelection | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const version = useRef(0);
  const mounted = useRef(false);
  const connection = useRef(0);
  const switching = useRef(false);
  const apply = (reply: ChatModelsReply) => {
    if (reply.selection) setSelection(reply.selection);
    setError(reply.ok ? '' : reply.error || '读取模型失败');
  };
  useEffect(() => {
    mounted.current = true; ++connection.current;
    setSelection(null); setBusy(false); setError(''); switching.current = false;
    const request = ++version.current;
    const unsubscribe = bridge?.subscribeChatModels(reply => {
      ++version.current;
      apply(reply);
    });
    void bridge?.chatModels().then(reply => {
      if (mounted.current && version.current === request) apply(reply);
    });
    return () => { mounted.current = false; ++version.current; unsubscribe?.(); };
  }, [bridge]);

  const refresh = async () => {
    if (!bridge || switching.current) return;
    const request = ++version.current;
    const reply = await bridge.chatModels();
    if (mounted.current && request === version.current) apply(reply);
  };
  const select = async (id: string) => {
    if (!bridge || !selection || !id || switching.current) return;
    switching.current = true; setBusy(true); setError('');
    const request = ++version.current;
    const epoch = connection.current;
    const reply = await bridge.selectChatModel(id, selection.revision);
    if (!mounted.current || epoch !== connection.current) return;
    if (request === version.current) apply(reply);
    // A settings event can arrive before this acknowledgement; retain that newer state.
    if (!reply.ok) setError(reply.error || '模型切换失败，请重试');
    onMessage(reply.ok ? '默认聊天模型已切换，新一轮对话生效。' : reply.error || '模型切换失败，请重试。');
    switching.current = false; setBusy(false);
    if (!reply.ok && !reply.selection) void refresh();
  };
  const current = selection?.current;
  const hasChoices = Boolean(selection?.choices.length);
  const value = selection?.choices.some(p => p.id === selection.selectedProviderId) ? selection.selectedProviderId : '';
  const placeholderText = current
    ? `${current.name} · ${current.model}`
    : selection
      ? '请先添加聊天模型'
      : error
        ? '模型读取失败'
        : '读取模型…';
  const isComposer = variant === 'composer';
  return <div className={`model-switcher${isComposer ? ' is-composer' : ''}`}>
    <div className="model-switcher-field" title="切换默认聊天模型，桌宠与 QQ 同步生效；正在生成的回复和单独指定模型的帮手继续使用原模型。">
      {!isComposer && <span className="model-switcher-caption">{busy ? '切换中…' : '默认模型'}</span>}
      <PopoverSelect
        compact
        ariaLabel="快捷切换默认聊天模型"
        placeholder={placeholderText}
        searchPlaceholder="搜索模型…"
        value={value}
        disabled={!bridge || busy || !hasChoices}
        minMenuWidth={280}
        maxMenuWidth={420}
        onOpen={() => void refresh()}
        options={(selection?.choices || []).map(p => ({
          value: p.id,
          label: p.name || p.id,
          sublabel: p.model,
          dot: 'ready',
        }))}
        onChange={nextId => void select(nextId)}
      />
    </div>
    {onReasoningDraft && <ReasoningSelector bridge={bridge} sessionId={sessionId || ''}
      modelRevision={selection?.revision || ''} draft={reasoningDraft || 'default'} onDraft={onReasoningDraft}
      disabled={reasoningDisabled || busy} onMessage={onMessage} />}
    {error && <button type="button" className="toolbar-btn tiny" title={error} onClick={() => void refresh()} disabled={busy}>重试</button>}
    {!hasChoices && selection && <button type="button" className="toolbar-btn tiny" onClick={onSettings}>模型设置</button>}
    {error && <span className="model-switcher-error" role="alert">{error}</span>}
  </div>;
}
