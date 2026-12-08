import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { ReasoningEffort, ReasoningPreference } from '../lib/reasoning';

type Props = {
  bridge: TaskBridgeClient | null; sessionId: string; modelRevision: string;
  draft: ReasoningEffort; onDraft: (value: ReasoningEffort) => void;
  disabled?: boolean; onMessage: (message: string) => void;
};

export function ReasoningSelector({ bridge, sessionId, modelRevision, draft, onDraft, disabled, onMessage }: Props) {
  const [preference, setPreference] = useState<ReasoningPreference | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const writing = useRef(false);
  const draftRef = useRef(draft);
  draftRef.current = draft;
  useEffect(() => {
    const epoch = ++generation.current;
    setPreference(null); setBusy(false); setError(''); writing.current = false;
    void bridge?.sessionReasoning?.(sessionId).then(reply => {
      if (epoch !== generation.current) return;
      setPreference(reply.preference || null);
      setError(reply.ok ? '' : reply.error || '读取思考设置失败');
      if (!sessionId && reply.preference && !reply.preference.options.some(option => option.value === draftRef.current)) onDraft('default');
    }).catch(() => { if (epoch === generation.current) setError('读取思考设置失败'); });
    return () => { ++generation.current; };
  }, [bridge, sessionId, modelRevision, onDraft]);

  const refresh = async () => {
    if (!bridge || writing.current) return;
    const epoch = ++generation.current;
    try {
      const reply = await bridge.sessionReasoning(sessionId);
      if (epoch !== generation.current) return;
      setPreference(reply.preference || null); setError(reply.ok ? '' : reply.error || '读取思考设置失败');
      if (!sessionId && reply.preference && !reply.preference.options.some(option => option.value === draftRef.current)) onDraft('default');
    } catch { if (epoch === generation.current) setError('读取思考设置失败'); }
  };
  const select = async (effort: ReasoningEffort) => {
    if (!bridge || !preference || writing.current) return;
    if (!sessionId) { onDraft(effort); return; }
    writing.current = true; setBusy(true); setError('');
    const epoch = ++generation.current;
    try {
      const reply = await bridge.setSessionReasoning(sessionId, effort, preference.revision);
      if (epoch !== generation.current) return;
      if (reply.preference) setPreference(reply.preference);
      setError(reply.ok ? '' : reply.error || '保存思考设置失败');
      onMessage(reply.ok ? '本会话思考强度已保存，从下一条消息生效。' : reply.error || '保存思考设置失败');
    } catch { if (epoch === generation.current) setError('保存结果未确认，请重新读取后确认'); }
    finally { if (epoch === generation.current) { writing.current = false; setBusy(false); } }
  };
  if (error) return <button type="button" className="toolbar-btn tiny" title={error} onClick={() => void refresh()}>重新读取思考设置</button>;
  if (!preference?.editable) return null;
  const value = sessionId ? preference.effort : draft;
  if (preference.options.length <= 1 && value === 'default') return null;
  const known = preference.options.some(option => option.value === value);
  return <label className="reasoning-selector" title={preference.notice || '仅作用于本会话，从下一条消息生效。模型默认沿用该模型的配置。'}>
    <span>{busy ? '保存中…' : '思考'}</span>
    <select aria-label="本会话思考强度" value={value} disabled={disabled || busy} onFocus={() => void refresh()}
      onChange={event => void select(event.target.value as ReasoningEffort)}>
      {!known && <option value={value}>原档位不适用 · 使用默认</option>}
      {preference.options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select>
  </label>;
}
