import { useState } from 'react';
import type { AdminClient } from './api';
import { Modal, Notice, ResourceStatus, useResource } from './common';
import type { PluginPage } from './navigation';

type Warning = { code: string; message: string };
export type OfficialPlugin = {
  id: string; title: string; version: string; installed: boolean; onDisk: boolean; bundled: boolean;
  archive: string; load: string; reason: string; source: string; restartPending: boolean;
  lifecycle: { state: string; error: string }; warnings: Warning[]; data: string[];
};
type OfficialList = { items: OfficialPlugin[] };
type Job = { id?: string; state: string; error?: string; result?: { message?: string } };

/** What one official plugin's card says about its state (decision 0014). */
export function officialState(row: OfficialPlugin): { label: string; tone: string } {
  if (row.restartPending) return { label: row.onDisk ? '已安装，重启后生效' : '已卸载，重启后生效', tone: 'warn' };
  if (row.load === 'loaded') {
    if (row.lifecycle.state === 'running') return { label: '运行中', tone: 'good' };
    if (row.lifecycle.state === 'failed') return { label: '启动失败', tone: 'bad' };
    return { label: '已安装，未启用', tone: '' };
  }
  if (row.load === 'outdated') return { label: '需要更新', tone: 'warn' };
  if (row.load === 'rejected') return { label: '安装内容无效', tone: 'bad' };
  if (row.load === 'unavailable') return { label: '本程序构建不支持', tone: '' };
  return { label: '未安装', tone: '' };
}

export function OfficialPlugins({ client, pluginPages = [], onNavigate }: {
  client: AdminClient; pluginPages?: PluginPage[]; onNavigate?: (page: string) => void;
}) {
  const resource = useResource<OfficialList>(client, '/resources/official-plugins');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const [fileOpen, setFileOpen] = useState(false);
  const [path, setPath] = useState('');

  const run = async (body: Record<string, unknown>) => {
    setBusy(true); setFailed(false); setMessage('');
    try {
      let job = await client.request<Job>('/actions', 'POST', body);
      while (job.state === 'running' && job.id) {
        await new Promise(resolve => setTimeout(resolve, 500));
        job = await client.request<Job>('/jobs/' + encodeURIComponent(job.id));
      }
      setFailed(job.state !== 'completed');
      setMessage(job.error || job.result?.message || '操作已完成');
    } catch (error) { setFailed(true); setMessage(error instanceof Error ? error.message : '操作失败'); }
    finally { setBusy(false); resource.reload(); }
  };
  const rows = resource.data?.items || [];

  return <section className="panel official-plugins" aria-label="官方插件">
    <div className="panel-heading"><div><h2>官方插件</h2><p className="muted">PersonAI 自己发布的可选功能。安装、更新、卸载都在重启 PersonAI 后生效；只接受与本版本官方目录一致的插件包。</p></div>
      <div className="row-actions"><button disabled={busy} onClick={() => setFileOpen(true)}>从本地文件安装</button><button disabled={busy} onClick={resource.reload}>刷新</button></div></div>
    <ResourceStatus {...resource} />
    {message && <Notice error={failed}>{message}</Notice>}
    <div className="plugin-grid">{rows.map(row => {
      const state = officialState(row);
      const configPage = row.load === 'loaded' && !row.restartPending
        ? pluginPages.find(page => page.owner === row.id)
        : undefined;
      return <article className="panel plugin-card" key={row.id} data-plugin={row.id}>
        <div className="plugin-card-title"><span className="plugin-icon">{row.title.slice(0, 1)}</span><div><h2>{row.title}</h2><small className="muted">v{row.version} · {row.id}</small></div></div>
        <div className="plugin-tags"><span className={'status-badge ' + state.tone}>{state.label}</span>
          {row.warnings.map(warning => <span key={warning.code} className="status-badge warn" title={warning.message} data-warning={warning.code}>环境提示</span>)}</div>
        {row.warnings.map(warning => <p key={warning.code} className="official-warning">{warning.message}</p>)}
        {!row.restartPending && row.load === 'rejected' && row.reason && <Notice error>{row.reason}</Notice>}
        {!row.restartPending && row.load === 'outdated' && <p className="muted">{row.reason}</p>}
        {!row.restartPending && row.load === 'unavailable' && <p className="muted">{row.reason}</p>}
        {!row.onDisk && !row.bundled && <p className="muted">本程序没有随附这个插件包，可选择单独下载的 {row.archive} 安装。</p>}
        {row.data.length > 0 && !row.onDisk && <p className="muted">保留的插件数据：{row.data.join('、')}</p>}
        <div className="form-actions">
          {configPage && <button type="button" className="primary" disabled={busy} onClick={() => {
            if (onNavigate) onNavigate(configPage.id);
            else window.dispatchEvent(new CustomEvent('personai:admin-navigate', { detail: configPage.id }));
          }}>配置</button>}
          {row.onDisk && row.load === 'rejected' && !row.restartPending && row.bundled
            && <button className="primary" disabled={busy} onClick={() => void run({ action: 'official.install', id: row.id })}>重新安装</button>}
          {row.onDisk
            ? <button className="danger" disabled={busy} onClick={() => { if (window.confirm('卸载“' + row.title + '”？插件会先停止；插件文件移除，设置与数据保留，重启后完全生效。')) void run({ action: 'official.uninstall', id: row.id, confirmed: true }); }}>卸载</button>
            : <button className="primary" disabled={busy || !row.bundled || row.load === 'unavailable'} onClick={() => void run({ action: 'official.install', id: row.id })}>{row.load === 'outdated' ? '更新' : '安装'}</button>}
          {!row.onDisk && row.data.length > 0 && <button className="danger" disabled={busy || row.installed} onClick={() => { if (window.confirm('删除“' + row.title + '”的插件数据？将删除：' + row.data.join('、') + '。聊天记录与记忆不会删除，此操作不能撤销。')) void run({ action: 'official.delete_data', id: row.id, confirmed: true }); }}>删除插件数据</button>}
        </div>
      </article>;
    })}</div>
    {fileOpen && <Modal title="从本地文件安装官方插件" onClose={() => setFileOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'official.install_file', path }); setFileOpen(false); }}>
      <label>官方插件包（personai-plugin-*.zip）绝对路径<input required value={path} onChange={e => setPath(e.target.value)} placeholder="C:\Downloads\personai-plugin-qq-0.3.0.zip" /></label>
      <p className="muted">只接受与本版本 PersonAI 官方目录一致的插件包；其他文件会被拒绝。安装后重启生效。</p>
      <div className="form-actions"><button type="button" onClick={() => setFileOpen(false)}>取消</button><button className="primary" disabled={busy}>安装</button></div>
    </form></Modal>}
  </section>;
}
