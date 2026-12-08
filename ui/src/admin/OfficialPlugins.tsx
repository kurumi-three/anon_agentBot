import { useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import { Icon } from './icons';
import { ConfigPage } from './ManagementPages';
import type { OfficialPluginPage } from './navigation';
import { confirmAction } from '../components/ConfirmDialog';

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

export function OfficialPlugins({ client, pluginPages = [], query = '', onNavigate, onChanged }: {
  client: AdminClient;
  pluginPages?: OfficialPluginPage[];
  query?: string;
  onNavigate?: (page: string) => void;
  onChanged?: () => void;
}) {
  const resource = useResource<OfficialList>(client, '/resources/official-plugins');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const [fileOpen, setFileOpen] = useState(false);
  const [path, setPath] = useState('');
  const [openPageId, setOpenPageId] = useState<string | null>(null);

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
    finally {
      setBusy(false);
      resource.reload();
      onChanged?.();
    }
  };

  const needle = query.trim().toLocaleLowerCase();
  const rows = (resource.data?.items || []).filter(row => {
    if (!needle) return true;
    const pageDesc = pluginPages.find(page => page.owner === row.id)?.description || '';
    return `${row.title} ${row.id} ${pageDesc}`.toLocaleLowerCase().includes(needle);
  });
  const activeRows = rows.filter(row => row.onDisk || row.restartPending);
  const availableRows = rows.filter(row => !row.onDisk && !row.restartPending);

  const renderCard = (row: OfficialPlugin) => {
    const state = officialState(row);
    const configPage = row.load === 'loaded' && !row.restartPending
      ? pluginPages.find(page => page.owner === row.id)
      : undefined;
    const isConfiguring = Boolean(configPage && openPageId === configPage.id);
    const summary = configPage?.description || '';
    const toggleConfig = () => {
      if (!configPage || busy) return;
      setOpenPageId(prev => (prev === configPage.id ? null : configPage.id));
    };

    return (
      <article
        className={'dsh-pcard' + (isConfiguring ? ' is-open' : '')}
        key={row.id}
        data-plugin={row.id}
      >
        <div className="dsh-pcard-header-row">
          <div
            className={'dsh-pcard-head-main' + (configPage ? ' is-clickable' : '')}
            onClick={configPage ? toggleConfig : undefined}
          >
            <div className="dsh-pcard-title-row">
              <span className="dsh-pcard-name">{row.title}</span>
              <span className={'status-badge ' + state.tone}>
                {state.tone === 'good' && <i className="plugin-live-dot" aria-hidden="true" />}
                {state.label}
              </span>
              {row.warnings.map(warning => (
                <span key={warning.code} className="status-badge warn" title={warning.message} data-warning={warning.code}>
                  环境提示
                </span>
              ))}
            </div>
            <span className="dsh-pcard-desc">
              {summary ? `${summary}` : `${row.id} · v${row.version}`}
            </span>
          </div>

          <div className="dsh-pcard-trailing">
            {configPage && (
              <button
                type="button"
                className={'dsh-pcard-disclosure' + (isConfiguring ? ' is-open' : '')}
                aria-expanded={isConfiguring}
                disabled={busy}
                onClick={toggleConfig}
              ><Icon name="chevronDown" size={14} />{isConfiguring ? '收起' : '配置'}</button>
            )}
            {!configPage && row.restartPending && row.onDisk && (
              <button type="button" className="dsh-ghost-btn" disabled title="扩展刚完成安装，重启桌宠后即可展开配置">重启后可配置</button>
            )}
            {row.onDisk && row.load === 'rejected' && !row.restartPending && row.bundled && (
              <button className="dsh-ghost-btn primary" disabled={busy} onClick={() => void run({ action: 'official.install', id: row.id })}>重新安装</button>
            )}
            {row.onDisk ? (
              <button
                className="dsh-ghost-btn subtle-danger"
                disabled={busy}
                onClick={async () => {
                  const ok = await confirmAction({
                    title: `卸载「${row.title}」？`,
                    description: '扩展会立即停止并收起配置面板，文件将移除，重启后彻底退出进程。',
                    confirmLabel: '卸载',
                    tone: 'danger',
                  });
                  if (ok) void run({ action: 'official.uninstall', id: row.id, confirmed: true });
                }}
              >卸载</button>
            ) : (
              <button
                className="dsh-ghost-btn primary"
                disabled={busy || !row.bundled || row.load === 'unavailable'}
                onClick={() => void run({ action: 'official.install', id: row.id })}
              >{row.load === 'outdated' ? '更新' : '安装'}</button>
            )}
            {!row.onDisk && row.data.length > 0 && (
              <button
                className="dsh-ghost-btn subtle-danger"
                disabled={busy || row.installed}
                onClick={async () => {
                  const ok = await confirmAction({
                    title: `删除「${row.title}」的扩展数据？`,
                    description: `将删除：${row.data.join('、')}。\n聊天记录与记忆不会删除，此操作不能撤销。`,
                    confirmLabel: '删除数据',
                    tone: 'danger',
                  });
                  if (ok) void run({ action: 'official.delete_data', id: row.id, confirmed: true });
                }}
              >删除插件数据</button>
            )}
          </div>
        </div>

        {(row.warnings.length > 0 ||
          (!row.restartPending && (row.load === 'rejected' || row.load === 'outdated' || row.load === 'unavailable') && row.reason) ||
          (!row.onDisk && !row.bundled) ||
          (row.data.length > 0 && !row.onDisk)) && (
          <div className="dsh-pcard-notes">
            {row.warnings.map(warning => <p key={warning.code} className="official-warning">{warning.message}</p>)}
            {!row.restartPending && row.load === 'rejected' && row.reason && <Notice error>{row.reason}</Notice>}
            {!row.restartPending && row.load === 'outdated' && <p className="muted">{row.reason}</p>}
            {!row.restartPending && row.load === 'unavailable' && <p className="muted">{row.reason}</p>}
            {!row.onDisk && !row.bundled && <p className="muted">本程序没有随附这个扩展包，可选择单独下载的 {row.archive} 安装。</p>}
            {row.data.length > 0 && !row.onDisk && <p className="muted">保留的扩展数据：{row.data.join('、')}</p>}
          </div>
        )}

        {isConfiguring && configPage && (
          <div className="dsh-pcard-body" data-plugin-config={configPage.id}>
            <ConfigPage
              key={configPage.id}
              client={client}
              section={configPage.settings}
              title={configPage.title}
              description={configPage.description}
              panels={configPage.panels}
              statusText={configPage.statusText}
              embedded
              compactHeader
              onOpenStandalone={onNavigate ? () => onNavigate(configPage.id) : undefined}
              onChanged={() => {
                resource.reload();
                onChanged?.();
              }}
            />
          </div>
        )}
      </article>
    );
  };

  return (
    <section className="dsh-plugin-group" aria-label="功能扩展">
      <div className="dsh-group-bar">
        <div className="dsh-group-bar-title">
          <h3>功能扩展</h3>
          <span>已启用或可原位展开配置的官方模块</span>
        </div>
        <div className="dsh-group-bar-actions">
          <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={() => setFileOpen(true)}>从本地文件安装</button>
          <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={resource.reload}>刷新</button>
        </div>
      </div>

      <ResourceStatus {...resource} />
      {message && <Notice error={failed}>{message}</Notice>}

      {activeRows.length > 0 ? (
        <div className="dsh-pcard-list">{activeRows.map(renderCard)}</div>
      ) : (
        !resource.loading && (
          <Empty>{needle ? '没有匹配的已安装功能扩展。' : '当前没有已安装的功能扩展；可在下方按需展开安装。'}</Empty>
        )
      )}

      {availableRows.length > 0 && (
        <details className="dsh-available-drawer" open={activeRows.length === 0}>
          <summary>可安装的功能扩展（{availableRows.length} 个）</summary>
          <div className="dsh-pcard-list">{availableRows.map(renderCard)}</div>
        </details>
      )}

      {fileOpen && (
        <Modal title="从本地文件安装官方扩展" onClose={() => setFileOpen(false)}>
          <form
            className="form-stack"
            onSubmit={e => {
              e.preventDefault();
              void run({ action: 'official.install_file', path });
              setFileOpen(false);
            }}
          >
            <label>
              官方扩展包（personai-plugin-*.zip）绝对路径
              <input required value={path} onChange={e => setPath(e.target.value)} placeholder="C:\Downloads\personai-plugin-demo-0.3.0.zip" />
            </label>
            <p className="muted">只接受与本版本 PersonAI 官方目录一致的扩展包；其他文件会被拒绝。安装后重启生效。</p>
            <div className="form-actions">
              <button type="button" onClick={() => setFileOpen(false)}>取消</button>
              <button className="primary" disabled={busy}>安装</button>
            </div>
          </form>
        </Modal>
      )}
    </section>
  );
}
