import { useState } from 'react';
import type { AdminClient, Provider, Settings } from './api';
import { Modal, Notice, ResourceStatus, useResource, useToast } from './common';

export function SettingsPage({ client }: { client: AdminClient }) {
  const resource = useResource<Settings>(client, '/settings');
  const settings = resource.data;
  const { toast, show } = useToast();
  const [editing, setEditing] = useState<Provider | 'new' | null>(null);
  const [saving, setSaving] = useState(false);
  const selectProvider = async (id: string) => {
    if (!settings || saving) return;
    setSaving(true);
    try {
      await client.request('/settings', 'PUT', { revision: settings.revision, selectedProviderId: id, autoMemoryEnabled: settings.autoMemoryEnabled, conversationHabitsEnabled: settings.conversationHabitsEnabled });
      resource.reload(); show('已保存，下一次聊天调用使用新模型。');
    } catch (e) { show(e instanceof Error ? e.message : '保存失败'); }
    finally { setSaving(false); }
  };
  return <>
    <div className="panel-heading"><div><h1>模型配置</h1><p className="muted">添加模型服务，选择默认聊天模型。API Key 不会回显；保存后用于下一次调用。</p></div><button onClick={resource.reload}>刷新</button></div>
    <ResourceStatus {...resource} />{toast && <Notice>{toast}</Notice>}
    {settings && <>
      <section className="panel"><h2>默认聊天模型</h2><label className="field-inline">默认模型服务<select disabled={saving} value={settings.selectedProviderId} onChange={e => void selectProvider(e.target.value)}><option value="">未选择</option>{settings.providers.filter(p => p.enabled).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label></section>
      <section className="panel"><div className="panel-heading"><h2>模型服务</h2><button className="primary" onClick={() => setEditing('new')}>添加模型服务</button></div>
        {settings.providers.length ? settings.providers.map(provider => <div className="provider-row" key={provider.id}><div><strong>{provider.name}</strong><small>{provider.model} · {provider.baseUrl}</small></div><span className={provider.enabled ? 'status-ok' : 'muted'}>{provider.enabled ? '已启用' : '已停用'} · {provider.hasCredential ? '已配置密钥' : '无密钥'}</span><div><button onClick={() => setEditing(provider)}>编辑 / 测试</button><button className="danger" onClick={async () => { if (!window.confirm('删除这个模型服务？')) return; try { await client.request('/providers/' + encodeURIComponent(provider.id), 'DELETE', { revision: settings.revision }); show('模型服务已删除'); resource.reload(); } catch (e) { show(e instanceof Error ? e.message : '删除失败'); } }}>删除</button></div></div>) : <p className="muted">还没有模型服务。</p>}
      </section>
    </>}
    {editing && settings && <ProviderEditor client={client} settings={settings} initial={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); resource.reload(); show('模型服务已保存，下一次调用生效。'); }} />}
  </>;
}

type Check = { ok: boolean; message: string; models?: string[] };
function ProviderEditor({ client, settings, initial, onClose, onSaved }: { client: AdminClient; settings: Settings; initial: Provider | null; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(initial?.name || '');
  const [baseUrl, setBaseUrl] = useState(initial?.baseUrl || 'https://api.openai.com');
  const [model, setModel] = useState(initial?.model || '');
  const [temperature, setTemperature] = useState(String(initial?.temperature ?? 0.7));
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [credential, setCredential] = useState('');
  const [models, setModels] = useState<string[]>([]);
  const [result, setResult] = useState<Check | null>(null);
  const [busy, setBusy] = useState('');
  const check = async (operation: 'test' | 'models') => {
    if (busy) return;
    setBusy(operation); setResult(null);
    if (operation === 'models') setModels([]);
    try {
      const value = await client.request<Check>('/providers/check', 'POST', { operation, id: initial?.id || '', revision: settings.revision, baseUrl, model, temperature: Number(temperature), credential: credential || null });
      if (value.ok && value.models) setModels(value.models);
      setResult(value);
    } catch (e) { setResult({ ok: false, message: e instanceof Error ? e.message : '检查失败' }); }
    finally { setBusy(''); }
  };
  return <Modal title={initial ? '编辑模型服务' : '添加模型服务'} onClose={onClose}>
    <form className="form-stack" onSubmit={async e => {
      e.preventDefault(); if (busy) return; setBusy('save'); setResult(null);
      try { await client.request('/providers', 'PUT', { revision: settings.revision, id: initial?.id || '', name, baseUrl, model, temperature: Number(temperature), enabled, credential: credential || null }); onSaved(); }
      catch (error) { setResult({ ok: false, message: error instanceof Error ? error.message : '保存失败' }); }
      finally { setBusy(''); }
    }}>
      <label>名称<input value={name} onChange={e => setName(e.target.value)} required disabled={!!busy} /></label>
      <label>服务地址（Base URL）<input value={baseUrl} onChange={e => { setBaseUrl(e.target.value); setModels([]); setResult(null); }} required disabled={!!busy} /></label>
      <label>API Key（留空保留原密钥）<input type="password" value={credential} onChange={e => { setCredential(e.target.value); setModels([]); setResult(null); }} autoComplete="new-password" disabled={!!busy} /></label>
      <button type="button" disabled={!!busy || !baseUrl.trim()} onClick={() => void check('models')}>{busy === 'models' ? '正在读取…' : '读取模型列表'}</button>
      {!!models.length && <label>从列表选择<select value={models.includes(model) ? model : ''} onChange={e => { if (e.target.value) { setModel(e.target.value); setResult(null); } }} disabled={!!busy}><option value="">选择模型，或在下方手动填写</option>{models.map(id => <option key={id} value={id}>{id}</option>)}</select></label>}
      <label>模型名称<input value={model} onChange={e => { setModel(e.target.value); setResult(null); }} required disabled={!!busy} /></label>
      <label>Temperature<input type="number" min="0" max="2" step="0.1" value={temperature} onChange={e => { setTemperature(e.target.value); setResult(null); }} disabled={!!busy} /></label>
      <label className="switch"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} disabled={!!busy} />启用</label>
      <p className="muted">测试使用当前表单，不会保存配置。连接测试会发送一条固定短消息，可能产生少量费用；不会发送聊天记录。</p>
      {result && <Notice error={!result.ok}>{result.message}</Notice>}
      <div className="form-actions"><button type="button" onClick={onClose}>取消</button><button type="button" disabled={!!busy || !model.trim() || !baseUrl.trim()} onClick={() => void check('test')}>{busy === 'test' ? '正在测试…' : '测试连接'}</button><button className="primary" disabled={!!busy}>{busy === 'save' ? '正在保存…' : '保存'}</button></div>
    </form>
  </Modal>;
}
