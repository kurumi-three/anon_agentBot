import { useEffect, useId, useRef, useState, type ReactElement } from 'react';
import type { AdminClient } from './api';
import { Notice, ResourceStatus, useResource, useToast } from './common';
import { ActionStatus, useAdminAction } from './actions';
import { VoicePreview } from './VoicePreview';
import { QQEmojiLibrary } from './QQEmojiLibrary';
import { Live2DLibrary } from './Live2DLibrary';
import { serviceStatusText } from './serviceStatus';
import { MemoryHealth, type MemoryHealthData } from './MemoryHealth';
import { Icon } from './icons';

type Field = { key:string; label:string; default:any; kind:string; choices?: any[]; minimum?:number; maximum?:number; hint?:string; advanced?:boolean };

/**
 * 工具勾选列表：后端给出全部可选工具（含「不可选」标记），前端渲染成复选框。
 * 可选工具紧凑排成两列；不可选的一整排折进一行说明——它们勾不了，
 * 平铺十几个灰色复选框只会把表单撑长，而且什么也做不了。
 */
function ToolChoiceList({ id, disabled, field, values, onChange }: {
  id: string; disabled?: boolean; field: Field; values: string[]; onChange: (value: string[]) => void;
}) {
  const choices: { id: string; label: string; disabled?: boolean }[] = field.choices || [];
  const selected = new Set(values);
  const available = choices.filter(choice => !choice.disabled);
  const unavailable = choices.filter(choice => choice.disabled);
  const toggle = (name: string, checked: boolean) => {
    const next = new Set(selected);
    if (checked) next.add(name); else next.delete(name);
    onChange(available.filter(c => next.has(c.id)).map(c => c.id));
  };
  if (!available.length) return <p className="muted">当前没有可开放的工具。</p>;
  return <div id={id}>
    <div className="tool-choice-list" role="group" aria-label={field.label}>
      {available.map(choice => {
        const checked = selected.has(choice.id);
        return <label key={choice.id} className="check tool-choice">
          <input type="checkbox" checked={checked} disabled={disabled}
            onChange={event => toggle(choice.id, event.target.checked)} />
          <span>{choice.label}</span>
        </label>;
      })}
    </div>
    {unavailable.length > 0 && <small className="muted tool-choice-unavailable">
      另有 {unavailable.length} 个工具涉及本地文件、命令或屏幕，不对外部渠道开放。
    </small>}
  </div>;
}
type LocalModel = { key:string; label:string; sizeHint:number; purpose:'asr'|'kws'; ready:boolean; downloading:boolean; downloaded:number; total:number; error:string };
type Config = { section:string; revision:string; fields:Field[]; values:Record<string,any>; applyHint?:string; memory?:MemoryHealthData; status?:string | { state?: string; error?: string }; localModels?: Record<string, LocalModel> };

/**
 * Panels a plugin page may name (decision 0017): the core draws them, the plugin
 * only declares which. A name not listed here draws nothing.
 */
const PLUGIN_PANELS: Record<string, (props: { client: AdminClient; revision: string; dirty: boolean }) => ReactElement> = {
  'qq-emoji': ({ client, revision, dirty }) => <QQEmojiLibrary client={client} settingsRevision={revision} settingsDirty={dirty} />,
};

export function ConfigPage({ client, section, title, description = '调整配置后点击保存。', panels = [], statusText = {} }: {
  client: AdminClient; section: string; title: string; description?: string;
  /** A plugin page's core panels, by name (decision 0017). */
  panels?: string[];
  /** A plugin's own status and error codes -> text. */
  statusText?: Record<string, string>;
}) {
  const resource = useResource<Config>(client, '/config/' + section);
  const [draft, setDraft] = useState<Record<string, any>>({});
  const { toast, show } = useToast();
  const formId = useId();
  // 后台刷新（操作完成后的 reload）拿回新 values 时，只有本地没有未保存
  // 修改才覆盖草稿。旧实现无条件覆盖：用户正在编辑、恰好一个后台 job 完成
  // 触发 reload，表单值瞬间跳回服务器版本再被 dirty 判定刷成「已同步」，
  // 看起来就是输入框闪了一下。
  const draftRef = useRef<Record<string, any>>({});
  draftRef.current = draft;
  useEffect(() => {
    if (!resource.data) return;
    if (JSON.stringify(draftRef.current) === JSON.stringify(resource.data.values)
        || !draftRef.current || Object.keys(draftRef.current).length === 0) {
      setDraft(resource.data.values);
    }
  }, [resource.data]);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const dirty = !resource.data || JSON.stringify(draft) !== JSON.stringify(resource.data.values);
  const operation = useAdminAction(client, 'config-' + section, resource.reload);
  // 已有数据时的后台刷新不锁表单：锁了会把展开中的原生下拉立即收起
  // （QtWebEngine 对 disabled 的 select 会关闭弹出层）。首次加载没有
  // 表单可锁；保存/操作进行中仍要锁，防止并发编辑。
  const busy = saving || !resource.data || operation.busy;
  const anyModelDownloading = !!resource.data?.localModels && Object.values(resource.data.localModels).some(model => model.downloading);
  const renderField = (field: Field) => {
    const id = formId + '-' + field.key;
    const multiline = field.kind === 'multiline' || field.kind === 'lines';
    const controlProps = { id, disabled: busy, 'aria-describedby': field.hint ? id + '-hint' : undefined };
    const update = (value: unknown) => setDraft(previous => ({ ...previous, [field.key]: value }));
    const wide = multiline || field.kind === 'tool-choices';
    return <div key={field.key} className={'config-row' + (field.kind === 'boolean' ? ' boolean' : wide ? ' multiline' : '')}>
      <div className="config-label"><label htmlFor={id}>{field.label}</label>{field.hint && <small id={id + '-hint'}>{field.hint}</small>}</div>
      <div className="config-control">{field.kind === 'boolean'
        ? <input {...controlProps} className="toggle" type="checkbox" role="switch" checked={!!draft[field.key]} onChange={event => update(event.target.checked)} />
        : field.kind === 'tool-choices'
          ? <ToolChoiceList {...controlProps} field={field} values={(draft[field.key] || []) as string[]} onChange={update} />
          : multiline
          ? <textarea {...controlProps} rows={field.kind === 'lines' ? 4 : 7} value={field.kind === 'lines' ? (draft[field.key] || []).join('\n') : (draft[field.key] || '')} onChange={event => update(field.kind === 'lines' ? event.target.value.split('\n') : event.target.value)} />
          : field.kind === 'provider' || field.choices
            ? <select {...controlProps} value={draft[field.key] ?? ''} onChange={event => update(event.target.value)}>{(field.choices || []).map(choice => <option key={choice.id ?? choice} value={choice.id ?? choice}>{choice.label ?? choice}</option>)}</select>
            : <input {...controlProps} type={field.kind === 'password' ? 'password' : field.kind === 'number' ? 'number' : 'text'} autoComplete={field.kind === 'password' ? 'new-password' : undefined} min={field.minimum} max={field.maximum} step={field.kind === 'number' ? 'any' : undefined} value={draft[field.key] ?? ''} onChange={event => update(field.kind === 'number' ? Number(event.target.value) : event.target.value)} />
      }</div>
    </div>;
  };
  useEffect(() => {
    if (!anyModelDownloading) return;
    const timer = setInterval(() => resource.reload(), 1500);
    return () => clearInterval(timer);
  }, [anyModelDownloading, resource.reload]);
  const save = async () => {
    if (!resource.data || busy || !dirty) return;
    setSaving(true); setFailed(false);
    try {
      const values = { ...draft };
      resource.data.fields.filter(field => field.kind === 'lines').forEach(field => {
        values[field.key] = (values[field.key] || []).map((line: string) => line.trim()).filter(Boolean);
      });
      const saved = await client.request<Config>('/config/' + section, 'PUT', { revision: resource.data.revision, values });
      show('已保存。' + (saved.applyHint || '')); resource.reload();
    } catch (error) { setFailed(true); show(error instanceof Error ? error.message : '保存失败'); }
    finally { setSaving(false); }
  };
  const run = (action: string, label: string, confirmed = false) => { void operation.run({ action, confirmed }, label); };
  return <>
    <div className="panel-heading"><div><h1>{title}</h1><p className="muted">{description}</p></div><div className="row-actions">
      {resource.data && <span className="save-state" role="status">{dirty ? '有未保存的修改' : '已同步'}</span>}
      <button disabled={busy} onClick={resource.reload}><Icon name="refresh" size={15} />刷新</button>
      <button type="submit" form={formId} className="primary" disabled={!resource.data || busy || !dirty}><Icon name="check" size={15} />{saving ? '保存中…' : '保存设置'}</button>
    </div></div>
    <div className="config-feedback-slot"><ResourceStatus {...resource} /></div>
    {resource.data?.applyHint && <p className="settings-note">{resource.data.applyHint}</p>}
    <ActionStatus action={operation} />{toast && <Notice error={failed}>{toast}</Notice>}
    {resource.data && <form id={formId} className="panel config-fields" onSubmit={event => { event.preventDefault(); void save(); }}>
      {!resource.data.fields.length && <p className="muted">这一页没有需要设置的项。</p>}
      {resource.data.fields.filter(field => !field.advanced).map(renderField)}
      {resource.data.fields.some(field => field.advanced && !(section === 'recall' && field.key.startsWith('summary'))) && <details className="memory-advanced">
        <summary>高级设置与诊断</summary>
        {resource.data.fields.filter(field => field.advanced && !(section === 'recall' && field.key.startsWith('summary'))).map(renderField)}
        {section === 'recall' && <div className="form-actions"><button type="button" disabled={busy || dirty} onClick={() => run('recall.import', '导入对话', true)}>导入已有对话</button><button type="button" disabled={busy || dirty} onClick={() => run('recall.index', '建立向量索引', true)}>建立向量索引</button><button type="button" disabled={busy || dirty} onClick={() => run('recall.probe', '探测向量接口')}>探测向量接口</button></div>}
        {section === 'recall' && resource.data.memory && <MemoryHealth data={resource.data.memory} />}
      </details>}
      {section === 'speech' && resource.data?.localModels && <section className="local-models" aria-label="本地语音模型">
        <div className="settings-section-heading"><div><h2>本地语音模型</h2><small>首次使用本地语音输入会自动下载；也可提前下载，之后离线可用。</small></div></div>
        {Object.values(resource.data.localModels).map(model => {
          const pct = model.total ? Math.min(100, Math.round(model.downloaded * 100 / model.total)) : 0;
          const downloading = model.downloading;
          const failed = !model.ready && !downloading && !!model.error;
          return <div key={model.key} className="local-model-row">
            <div className="local-model-copy"><strong>{model.label}</strong><small>{model.ready ? '已就绪，本地识别可用。' : downloading ? `正在下载 ${pct}%` : failed ? `下载失败：${model.error}` : `未下载 · 约 ${Math.round(model.sizeHint / 1048576)} MB`}</small></div>
            {model.ready
              ? <span className="local-model-ready"><Icon name="check" size={14} />已就绪</span>
              : <button type="button" disabled={busy || dirty || downloading} onClick={() => { void operation.run({ action: 'speech.model_download', id: model.key }, '下载' + model.label); }}>{downloading ? '下载中…' : failed ? '重试' : '下载'}</button>}
          </div>;
        })}
      </section>}
      {section === 'speech' && <div className="form-actions"><button type="button" disabled={busy || dirty} onClick={() => run('speech.probe', '检查语音服务')}>检查语音服务</button></div>}
    </form>}
    {resource.data && panels.map(name => { const Panel = Object.prototype.hasOwnProperty.call(PLUGIN_PANELS, name) ? PLUGIN_PANELS[name] : null; return Panel ? <Panel key={name} client={client} revision={resource.data!.revision} dirty={dirty} /> : null; })}
    {section === 'appearance' && <Live2DLibrary client={client} settingsDirty={!!resource.data && dirty} onChanged={resource.reload} />}
    {section === 'speech' && <VoicePreview client={client} disabled={dirty || busy} />}
    {resource.data?.status && <Notice>{typeof resource.data.status === 'string' ? resource.data.status : serviceStatusText(resource.data.status, statusText)}</Notice>}
  </>;
}
