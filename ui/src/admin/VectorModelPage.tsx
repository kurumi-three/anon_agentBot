import { useEffect, useState } from 'react';
import { PopoverSelect } from '../components/PopoverSelect';
import { ActionStatus, useAdminAction } from './actions';
import type { AdminClient } from './api';
import { Notice, ResourceStatus, useResource, useToast } from './common';
import { Icon } from './icons';
import { MemoryHealth, type MemoryHealthData } from './MemoryHealth';

export type VectorMode = 'off' | 'local' | 'remote';

export interface VectorModelSnapshot {
  revision: string;
  mode: VectorMode;
  baseUrl: string;
  model: string;
  hasCredential: boolean;
  vectorBackend: 'auto' | 'exact';
  similarityThreshold: number;
  status?: string;
  memory?: MemoryHealthData;
  localEmbedding?: {
    ready: boolean;
    model: string;
    dimensions: number;
    sizeMb: number;
  };
}

interface ProbeReply {
  ok: boolean;
  dimensions: number;
  related: number;
  unrelated: number;
  signal: boolean;
  message: string;
}

const REMOTE_PRESETS: Array<{ label: string; baseUrl: string; model: string }> = [
  {
    label: '硅基流动 · BAAI/bge-m3',
    baseUrl: 'https://api.siliconflow.cn/v1',
    model: 'BAAI/bge-m3',
  },
  {
    label: 'OpenAI · text-embedding-3-small',
    baseUrl: 'https://api.openai.com/v1',
    model: 'text-embedding-3-small',
  },
  {
    label: '火山方舟 · Doubao',
    baseUrl: 'https://ark.cn-beijing.volces.com/api/v3',
    model: '',
  },
  {
    label: '本地 Ollama · bge-m3',
    baseUrl: 'http://127.0.0.1:11434/v1',
    model: 'bge-m3',
  },
];

const MODE_CARDS: Array<{ id: VectorMode; title: string; badge: string; desc: string }> = [
  {
    id: 'off',
    title: '仅关键词检索',
    badge: '零额外内存',
    desc: '仅使用本地 SQLite FTS5 全文匹配，极省资源，推荐 2核2G 等小内存服务器。',
  },
  {
    id: 'local',
    title: '内置本地向量',
    badge: '离线免配置',
    desc: '使用内置 BGE-small 中文向量模型（约 33 MB），免填接口与密钥，数据不出本机。',
  },
  {
    id: 'remote',
    title: '远程 Embedding API',
    badge: '省本机内存',
    desc: '直接填写支持 /embeddings 的接口地址、密钥与模型 ID，无需起名，不混入语言模型。',
  },
];

export function VectorModelPage({ client }: { client: AdminClient }) {
  const resource = useResource<VectorModelSnapshot>(client, '/vector-model');
  const data = resource.data;
  const { toast, show } = useToast();
  const operation = useAdminAction(client, 'vector-model', resource.reload);

  const [mode, setMode] = useState<VectorMode>('off');
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [credential, setCredential] = useState('');
  const [clearCredential, setClearCredential] = useState(false);
  const [vectorBackend, setVectorBackend] = useState<'auto' | 'exact'>('auto');
  const [thresholdText, setThresholdText] = useState('0.55');
  const [syncedRevision, setSyncedRevision] = useState('');

  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<{ ok: boolean; message: string } | null>(null);

  useEffect(() => {
    if (!data || data.revision === syncedRevision) return;
    setMode(data.mode);
    setBaseUrl(data.baseUrl || '');
    setModel(data.model || '');
    setCredential('');
    setClearCredential(false);
    setVectorBackend(data.vectorBackend || 'auto');
    setThresholdText(String(data.similarityThreshold ?? 0.55));
    setSyncedRevision(data.revision);
  }, [data, syncedRevision]);

  const parsedThreshold = Number(thresholdText.trim());
  const thresholdValid =
    thresholdText.trim() !== '' &&
    Number.isFinite(parsedThreshold) &&
    parsedThreshold >= 0 &&
    parsedThreshold <= 1;

  const dirty = Boolean(
    data &&
      (mode !== data.mode ||
        baseUrl.trim() !== (data.baseUrl || '').trim() ||
        model.trim() !== (data.model || '').trim() ||
        credential.trim() !== '' ||
        clearCredential ||
        vectorBackend !== data.vectorBackend ||
        Number(thresholdText) !== data.similarityThreshold),
  );

  const busy = saving || probing || operation.busy || resource.loading;

  const handleSave = async () => {
    if (!data || busy || !dirty) return;
    if (!thresholdValid) {
      setFailed(true);
      show('语义相似度门槛须为 0 到 1 之间的数字（推荐 0.55）。');
      return;
    }
    if (mode === 'remote' && (!baseUrl.trim() || !model.trim())) {
      setFailed(true);
      show('请填写向量 API 地址与向量模型 ID。');
      return;
    }
    setSaving(true);
    setFailed(false);
    setProbeResult(null);
    try {
      const saved = await client.request<VectorModelSnapshot>('/vector-model', 'PUT', {
        revision: data.revision,
        mode,
        baseUrl: baseUrl.trim(),
        model: model.trim(),
        credential: credential.trim() ? credential.trim() : null,
        clearCredential,
        vectorBackend,
        similarityThreshold: parsedThreshold,
      });
      setSyncedRevision('');
      resource.setData(saved);
      show(
        mode === 'off'
          ? '已切换为仅关键词检索。'
          : '向量模型配置已保存，切换模型后建议点击下方「建立向量索引」。',
      );
    } catch (err) {
      setFailed(true);
      show(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const handleProbe = async () => {
    if (busy || mode === 'off') return;
    setProbing(true);
    setProbeResult(null);
    try {
      const reply = await client.request<ProbeReply>('/vector-model/probe', 'POST', {
        mode,
        baseUrl: baseUrl.trim(),
        model: model.trim(),
        credential: credential.trim() ? credential.trim() : null,
      });
      setProbeResult({ ok: Boolean(reply.ok), message: reply.message });
    } catch (err) {
      setProbeResult({
        ok: false,
        message: err instanceof Error ? err.message : '探测向量接口失败',
      });
    } finally {
      setProbing(false);
    }
  };

  return (
    <div className="vector-model-page">
      <div className="panel-heading">
        <div>
          <h1>向量模型</h1>
          <p className="muted">
            独立配置过往记忆语义检索使用的 Embedding 模型，无需起名，不会混入语言模型列表。
          </p>
        </div>
        <div className="row-actions">
          {data && <span className="save-state" role="status">{dirty ? '有未保存的修改' : '已同步'}</span>}
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              setSyncedRevision('');
              setProbeResult(null);
              resource.reload();
            }}
          >
            <Icon name="refresh" size={14} />刷新
          </button>
          <button
            type="button"
            className="primary"
            disabled={!data || busy || !dirty}
            onClick={() => void handleSave()}
          >
            <Icon name="check" size={15} />
            {saving ? '保存中…' : '保存设置'}
          </button>
        </div>
      </div>

      {(resource.loading || resource.error || toast || operation.busy || operation.message) && (
        <div className="settings-feedback">
          <ResourceStatus {...resource} />
          <ActionStatus action={operation} />
          {!resource.loading && !resource.error && toast && <Notice error={failed}>{toast}</Notice>}
        </div>
      )}

      {data && (
        <form
          className="vector-form-stack"
          onSubmit={e => {
            e.preventDefault();
            void handleSave();
          }}
        >
          <section className="vector-mode-grid" role="radiogroup" aria-label="记忆检索模式">
            {MODE_CARDS.map(card => {
              const active = mode === card.id;
              return (
                <button
                  key={card.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  disabled={busy}
                  className={'vector-mode-card' + (active ? ' active' : '')}
                  onClick={() => {
                    setMode(card.id);
                    setProbeResult(null);
                  }}
                >
                  <div className="vector-mode-head">
                    <strong>{card.title}</strong>
                    <span className="provider-tag">{card.badge}</span>
                  </div>
                  <p>{card.desc}</p>
                </button>
              );
            })}
          </section>

          {mode === 'local' && data.localEmbedding && (
            <section className="panel vector-detail-card" aria-label="内置本地向量状态">
              <div className="local-model-row" style={{ padding: '4px 0' }}>
                <div className="local-model-copy">
                  <strong>{data.localEmbedding.model}</strong>
                  <small>
                    {data.localEmbedding.dimensions} 维中文稠密向量 · 分块池化推理 · 对话隐私完全留在本机
                  </small>
                </div>
                {data.localEmbedding.ready ? (
                  <span className="local-model-ready">
                    <Icon name="check" size={14} />模型已就绪
                  </span>
                ) : (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void operation.run({ action: 'recall.download_local' }, '安装本地向量模型')
                    }
                  >
                    下载本地模型（约 {data.localEmbedding.sizeMb} MB）
                  </button>
                )}
              </div>
            </section>
          )}

          {mode === 'remote' && (
            <section className="panel vector-detail-card" aria-label="远程向量接口参数">
              <div className="vector-presets-bar">
                <span className="muted">常用示例一键填入：</span>
                <div className="dsh-preset-chips">
                  {REMOTE_PRESETS.map(preset => (
                    <button
                      key={preset.label}
                      type="button"
                      className={
                        'dsh-preset-chip' +
                        (baseUrl.trim() === preset.baseUrl &&
                        (!preset.model || model.trim() === preset.model)
                          ? ' active'
                          : '')
                      }
                      disabled={busy}
                      onClick={() => {
                        setBaseUrl(preset.baseUrl);
                        if (preset.model) setModel(preset.model);
                        setProbeResult(null);
                      }}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="dsh-form-grid-2">
                <label>
                  向量 API 地址（Base URL）
                  <input
                    type="text"
                    value={baseUrl}
                    placeholder="例如 https://api.siliconflow.cn/v1 或 https://api.openai.com/v1"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={busy}
                    onChange={e => {
                      setBaseUrl(e.target.value);
                      setProbeResult(null);
                    }}
                  />
                </label>
                <label>
                  向量模型 ID（Model）
                  <input
                    type="text"
                    value={model}
                    placeholder="例如 BAAI/bge-m3 或 text-embedding-3-small"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={busy}
                    onChange={e => {
                      setModel(e.target.value);
                      setProbeResult(null);
                    }}
                  />
                </label>
              </div>

              <label>
                API 密钥{data.hasCredential && !clearCredential ? '（已加密保存，留空保持不变）' : ''}
                <input
                  type="password"
                  value={credential}
                  placeholder={
                    data.hasCredential && !clearCredential
                      ? '已保存密钥 — 输入新值可替换'
                      : 'sk-...（如本地 Ollama 无需鉴权可留空）'
                  }
                  autoComplete="new-password"
                  disabled={busy}
                  onChange={e => {
                    setCredential(e.target.value);
                    if (e.target.value) setClearCredential(false);
                    setProbeResult(null);
                  }}
                />
              </label>

              {data.hasCredential && (
                <label className="dsh-cap-check">
                  <input
                    type="checkbox"
                    checked={clearCredential}
                    disabled={busy}
                    onChange={e => {
                      setClearCredential(e.target.checked);
                      if (e.target.checked) setCredential('');
                    }}
                  />
                  清除已保存的向量 API 密钥
                </label>
              )}
            </section>
          )}

          {probeResult && <Notice error={!probeResult.ok}>{probeResult.message}</Notice>}

          {mode !== 'off' && (
            <div className="vector-actions-bar">
              <button
                type="button"
                disabled={
                  busy ||
                  (mode === 'remote' && (!baseUrl.trim() || !model.trim())) ||
                  (mode === 'local' && !data.localEmbedding?.ready)
                }
                onClick={() => void handleProbe()}
              >
                {probing ? '正在测试…' : '测试向量连接'}
              </button>
              <button
                type="button"
                disabled={busy || dirty}
                title={dirty ? '请先保存设置后再建立向量索引' : undefined}
                onClick={() =>
                  void operation.run({ action: 'recall.index', confirmed: true }, '建立向量索引')
                }
              >
                建立历史向量索引
              </button>
              {data.status && <span className="muted vector-status-inline">{data.status}</span>}
            </div>
          )}

          <details className="memory-advanced">
            <summary>高级检索参数与索引统计</summary>
            <div className="config-fields">
              <div className="config-row">
                <div className="config-label">
                  <label htmlFor="vector-backend-select">向量检索加速方式</label>
                  <small>自动模式优先使用本地 FAISS HNSW 索引加速；不可用时自动回退精确扫描。</small>
                </div>
                <div className="config-control">
                  <PopoverSelect
                    id="vector-backend-select"
                    ariaLabel="向量检索加速方式"
                    searchable={false}
                    disabled={busy}
                    value={vectorBackend}
                    options={[
                      { value: 'auto', label: '自动（优先 FAISS/HNSW）' },
                      { value: 'exact', label: '精确扫描' },
                    ]}
                    onChange={next => setVectorBackend(next as 'auto' | 'exact')}
                  />
                </div>
              </div>
              <div className="config-row">
                <div className="config-label">
                  <label htmlFor="vector-threshold-input">语义相似度门槛</label>
                  <small>范围 0 ~ 1（默认 0.55），越高越严格；关键词全文检索始终同步参与合并。</small>
                </div>
                <div className="config-control">
                  <input
                    id="vector-threshold-input"
                    type="number"
                    min={0}
                    max={1}
                    step={0.05}
                    disabled={busy}
                    value={thresholdText}
                    onChange={e => setThresholdText(e.target.value)}
                  />
                </div>
              </div>
            </div>
            {data.memory && <MemoryHealth data={data.memory} />}
          </details>
        </form>
      )}
    </div>
  );
}
