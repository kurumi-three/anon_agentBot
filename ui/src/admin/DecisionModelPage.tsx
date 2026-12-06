import { useEffect, useId, useRef, useState } from 'react';
import { ApiError, type AdminClient } from './api';
import { Notice, ResourceStatus, useResource } from './common';
import './DecisionModelPage.css';

export type DecisionMode = 'off' | 'local' | 'remote';
export type DecisionProtocol = 'decisions' | 'openai' | 'openai-responses' | 'anthropic';
export type LocalDecisionVariant = 'multilingual' | 'typed-decisions' | 'english';

export interface DecisionModelSnapshot {
  revision: string;
  mode: DecisionMode;
  baseUrl: string;
  model: string;
  protocol?: DecisionProtocol;
  hasCredential: boolean;
  localModel: LocalDecisionVariant;
  status?: string;
  configurationHost?: string;
  localDecision?: { available: boolean; loaded: boolean; error: string };
}

type DecisionDraft = Pick<DecisionModelSnapshot, 'revision' | 'mode' | 'baseUrl' | 'model' | 'localModel'> & {
  protocol: DecisionProtocol;
  credential: string;
  clearCredential: boolean;
};
type Feedback = { ok: boolean; message: string };

const MODES: Array<{ id: DecisionMode; label: string }> = [
  { id: 'off', label: '默认模型' },
  { id: 'remote', label: '独立 API' },
  { id: 'local', label: '服务端 Laya' },
];
const PROTOCOL_LABELS: Record<DecisionProtocol, string> = {
  decisions: '原生决策接口',
  openai: 'OpenAI Chat Completions',
  'openai-responses': 'OpenAI Responses',
  anthropic: 'Anthropic Messages',
};

function draftFrom(snapshot: DecisionModelSnapshot): DecisionDraft {
  return {
    revision: snapshot.revision,
    mode: snapshot.mode,
    baseUrl: snapshot.baseUrl || '',
    model: snapshot.model || '',
    protocol: snapshot.protocol || 'decisions',
    localModel: snapshot.localModel || 'multilingual',
    credential: '',
    clearCredential: false,
  };
}

export function DecisionModelPage({ client }: { client: AdminClient }) {
  const resource = useResource<DecisionModelSnapshot>(client, '/decision-model');
  const data = resource.data;
  const id = useId();
  const [baseline, setBaseline] = useState<DecisionModelSnapshot>();
  const [draft, setDraft] = useState<DecisionDraft>();
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [probeResult, setProbeResult] = useState<Feedback | null>(null);
  const probe = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  const values = draft && {
    ...draft, baseUrl: draft.baseUrl.trim(), model: draft.model.trim(), credential: draft.credential.trim(),
  };
  const dirty = Boolean(values && baseline && JSON.stringify(values) !== JSON.stringify(draftFrom(baseline)));
  const conflict = Boolean(dirty && data && baseline && data.revision !== baseline.revision);
  const busy = saving || probing || resource.loading;

  useEffect(() => {
    if (data && data !== baseline && !dirty) {
      setBaseline(data);
      setDraft(draftFrom(data));
      setProbeResult(null);
    }
  }, [data, baseline, dirty]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      probe.current?.abort();
      probe.current = null;
    };
  }, []);

  const edit = (patch: Partial<DecisionDraft>) => {
    setDraft(current => current && { ...current, ...patch });
    setProbeResult(null);
    setFeedback(null);
  };

  const save = async () => {
    if (!values || busy || !dirty || conflict) return;
    if (values.mode === 'remote' && (!values.baseUrl || !values.model)) {
      setFeedback({ ok: false, message: '请填写接口地址和模型 ID。' });
      return;
    }
    setSaving(true);
    setFeedback(null);
    try {
      const saved = await client.request<DecisionModelSnapshot>('/decision-model', 'PUT', {
        ...values, credential: values.credential || null,
      });
      resource.setData(saved);
      if (!mounted.current) return;
      setBaseline(saved);
      setDraft(draftFrom(saved));
      if (saved.baseUrl !== values.baseUrl || saved.protocol !== values.protocol || saved.model !== values.model) {
        setProbeResult(null);
      }
      setFeedback({ ok: true, message: '配置已保存。' });
    } catch (error) {
      if (!mounted.current) return;
      setFeedback({ ok: false, message: error instanceof Error ? error.message : '保存失败，请重试。' });
      resource.reload();
    } finally {
      if (mounted.current) setSaving(false);
    }
  };

  const testConnection = async () => {
    if (!values || busy || values.mode === 'off') return;
    const controller = new AbortController();
    probe.current = controller;
    setProbing(true);
    setProbeResult(null);
    setFeedback(null);
    try {
      const reply = await client.request<Feedback>('/decision-model/probe', 'POST', {
        mode: values.mode,
        baseUrl: values.baseUrl,
        model: values.model,
        protocol: values.protocol,
        credential: values.credential || null,
        clearCredential: values.clearCredential,
        localModel: values.localModel,
      }, 30_000, controller.signal);
      if (probe.current === controller) setProbeResult(reply);
    } catch (error) {
      if (probe.current === controller) {
        const message = error instanceof ApiError && error.status === 408
          ? '测试等待超时，请检查服务状态后重试。'
          : error instanceof Error ? error.message : '连接测试失败，请重试。';
        setProbeResult({ ok: false, message });
      }
    } finally {
      if (probe.current === controller) {
        probe.current = null;
        setProbing(false);
      }
    }
  };

  const cancelTest = () => {
    const controller = probe.current;
    probe.current = null;
    controller?.abort();
    setProbing(false);
    setProbeResult(null);
    setFeedback({ ok: true, message: '已取消等待测试结果。' });
  };

  return (
    <div className="decision-model-page">
      <div className="panel-heading">
        <div>
          <h1>决策模型</h1>
          <p>用于 QQ 群聊插话判断和技能内容审查。</p>
        </div>
      </div>
      {data && <p className="decision-host">配置位置 · {data.configurationHost || '当前 PersonAI 服务'}</p>}
      <ResourceStatus {...resource} />
      {draft && data && baseline && (
        <form className="panel decision-form" onSubmit={event => { event.preventDefault(); void save(); }}>
          <fieldset className="decision-modes" disabled={busy}>
            <legend>使用方式</legend>
            <div className="decision-mode-options">
              {MODES.map(mode => (
                <label key={mode.id}>
                  <input type="radio" name={`${id}-mode`} value={mode.id} checked={draft.mode === mode.id}
                    onChange={() => edit({ mode: mode.id })} />
                  <span>{mode.label}</span>
                </label>
              ))}
            </div>
          </fieldset>

          {draft.mode === 'off' && <p className="decision-help">按功能沿用已有的语言模型配置，触发判断时自动调用。</p>}

          {draft.mode === 'remote' && (
            <>
              <div className="decision-fields">
                <label htmlFor={`${id}-url`}>接口地址
                  <input id={`${id}-url`} type="text" value={draft.baseUrl} placeholder="https://api.example.com/v1"
                    autoComplete="off" spellCheck={false} disabled={busy}
                    onChange={event => edit({ baseUrl: event.target.value })} />
                </label>
                <label htmlFor={`${id}-model`}>模型 ID
                  <input id={`${id}-model`} type="text" value={draft.model} placeholder="填写服务提供的模型 ID"
                    autoComplete="off" spellCheck={false} disabled={busy}
                    onChange={event => edit({ model: event.target.value })} />
                </label>
                <label htmlFor={`${id}-key`}>API Key
                  <input id={`${id}-key`} type="password" value={draft.credential} autoComplete="new-password"
                    placeholder={draft.clearCredential ? '保存后清除密钥' : baseline.hasCredential ? '已保存，输入新值可替换' : '服务无需鉴权时可留空'}
                    disabled={busy} onChange={event => edit({ credential: event.target.value, clearCredential: false })} />
                </label>
              </div>
              <details className="decision-advanced">
                <summary>高级设置 <span>{PROTOCOL_LABELS[draft.protocol]}</span></summary>
                <div className="decision-fields">
                  <label htmlFor={`${id}-protocol`}>接口协议
                    <select id={`${id}-protocol`} value={draft.protocol} disabled={busy}
                      onChange={event => edit({ protocol: event.target.value as DecisionProtocol })}>
                      <option value="decisions">原生决策接口 · /decisions</option>
                      <option value="openai">OpenAI Chat Completions · /chat/completions</option>
                      <option value="openai-responses">OpenAI Responses · /responses</option>
                      <option value="anthropic">Anthropic Messages · /messages</option>
                    </select>
                  </label>
                  {baseline.hasCredential && (
                    <label className="decision-clear-key">
                      <input type="checkbox" checked={draft.clearCredential} disabled={busy}
                        onChange={event => edit({ clearCredential: event.target.checked, credential: '' })} />
                      保存时清除已存密钥
                    </label>
                  )}
                </div>
              </details>
            </>
          )}

          {draft.mode === 'local' && (
            <>
              <div className="decision-local">
                <p>Laya 在运行 PersonAI 服务的设备上执行。</p>
                <p className="decision-help">
                  {data.localDecision?.available
                    ? data.localDecision.loaded ? '模型已加载。' : '依赖已就绪，首次判断时加载模型。'
                    : '服务端尚未安装 laya / PyTorch，当前会回退语言模型。'}
                </p>
                {data.localDecision?.error && <Notice error>{data.localDecision.error}</Notice>}
              </div>
              {draft.localModel !== baseline.localModel && (
                <p className="decision-help">模型规格已修改，请先保存，再测试服务端 Laya。</p>
              )}
              <details className="decision-advanced">
                <summary>模型规格 <span>{draft.localModel}</span></summary>
                <div className="decision-fields">
                  <label htmlFor={`${id}-variant`}>检查点
                    <select id={`${id}-variant`} value={draft.localModel} disabled={busy}
                      onChange={event => edit({ localModel: event.target.value as LocalDecisionVariant })}>
                      <option value="multilingual">多语言 · multilingual</option>
                      <option value="typed-decisions">分类决策 · typed-decisions</option>
                      <option value="english">英文 · english</option>
                    </select>
                  </label>
                </div>
              </details>
            </>
          )}

          {conflict && (
            <Notice error>
              配置已在其他窗口更新，当前输入已保留。
              <button type="button" disabled={busy} onClick={() => {
                setBaseline(data);
                setDraft(draftFrom(data));
                setProbeResult(null);
                setFeedback(null);
              }}>放弃修改并载入最新配置</button>
            </Notice>
          )}
          {feedback && <Notice error={!feedback.ok}>{feedback.message}</Notice>}
          <div className="decision-actions">
            <span className={'save-state' + (dirty ? ' is-dirty' : '')} role="status">
              {dirty ? '有未保存的修改' : '已保存'}
            </span>
            <div>
              {probing ? <button type="button" onClick={cancelTest}>取消测试</button> : draft.mode !== 'off' && (
                <button type="button" onClick={() => void testConnection()} disabled={busy ||
                  (draft.mode === 'remote' && (!draft.baseUrl.trim() || !draft.model.trim())) ||
                  (draft.mode === 'local' && (!data.localDecision?.available || draft.localModel !== baseline.localModel))}>测试连接</button>
              )}
              <button type="submit" className="primary" disabled={busy || !dirty || conflict}>
                {saving ? '保存中…' : '保存设置'}
              </button>
            </div>
          </div>
          {draft.mode !== 'off' && (
            <div className="decision-test-result" aria-live="polite">
              {probeResult ? <Notice error={!probeResult.ok}>{probeResult.message}</Notice> : (
                <p className="decision-help">{probing ? '正在测试当前参数…' : '尚未测试。测试会发送一段模拟群聊。'}</p>
              )}
            </div>
          )}
        </form>
      )}
    </div>
  );
}
