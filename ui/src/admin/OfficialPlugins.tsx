import { useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import { Icon } from './icons';
import { ConfigPage } from './ManagementPages';
import type { OfficialPluginPage } from './navigation';
import { confirmAction } from '../components/ConfirmDialog';

type Warning = { code: string; message: string };
export type OfficialPlugin = {
  id: string; title: string; version: string; installed: boolean; onDisk: boolean; bundled: boolean; installable: boolean;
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

/** Tones that keep a feature from working: what the attention bar lists. */
const ATTENTION_TONES = new Set(['bad', 'warn']);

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
  const [openId, setOpenId] = useState<string | null>(null);
  const [tab, setTab] = useState<'config' | 'diagnostics'>('config');
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [attentionOpen, setAttentionOpen] = useState(false);

  const run = async (body: Record<string, unknown>) => {
    setBusy(true); setFailed(false);
    setMessage(body.action === 'official.install' ? '正在获取并安装扩展…' : '');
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
  const descriptionOf = (row: OfficialPlugin) => pluginPages.find(page => page.owner === row.id)?.description || '';
  const attentionRows = rows.filter(row => ATTENTION_TONES.has(officialState(row).tone) && !dismissed.includes(row.id));
  const activeRows = rows.filter(row => row.onDisk || row.restartPending);
  const availableRows = rows.filter(row => !row.onDisk && !row.restartPending);
  const openRow = openId ? rows.find(row => row.id === openId) : undefined;

  const installLabel = (row: OfficialPlugin) => (row.load === 'outdated' ? '更新' : row.bundled ? '安装' : '下载安装');
  const canRepair = (row: OfficialPlugin) => row.installable && !row.restartPending && (row.load === 'rejected' || row.load === 'outdated');
  const repairLabel = (row: OfficialPlugin) => (row.load === 'outdated' ? '更新' : '重新安装');
  const detailOf = (row: OfficialPlugin) => (!row.restartPending && row.reason ? row.reason : officialState(row).label);

  const uninstall = async (row: OfficialPlugin) => {
    const ok = await confirmAction({
      title: `卸载「${row.title}」？`,
      description: '扩展会立即停止并收起配置面板，文件将移除，重启后彻底退出进程。',
      confirmLabel: '卸载',
      tone: 'danger',
    });
    if (ok) void run({ action: 'official.uninstall', id: row.id, confirmed: true });
  };
  const deleteData = async (row: OfficialPlugin) => {
    const ok = await confirmAction({
      title: `删除「${row.title}」的扩展数据？`,
      description: `将删除：${row.data.join('、')}。\n聊天记录与记忆不会删除，此操作不能撤销。`,
      confirmLabel: '删除数据',
      tone: 'danger',
    });
    if (ok) void run({ action: 'official.delete_data', id: row.id, confirmed: true });
  };

  const attentionRow = (row: OfficialPlugin) => {
    const state = officialState(row);
    return <div className="dsh-attention-row" key={row.id}>
      <span className={'plugin-status-dot ' + state.tone} aria-hidden="true" />
      <div className="dsh-attention-copy">
        <div className="dsh-attention-title">{row.title} · {state.label}</div>
        <div className="dsh-attention-detail">{detailOf(row)}</div>
      </div>
      <div className="dsh-attention-actions">
        {canRepair(row) ? (
          <button type="button" className="dsh-ghost-btn primary" disabled={busy}
            onClick={() => void run({ action: 'official.install', id: row.id })}>{repairLabel(row)}</button>
        ) : (
          <button type="button" className="dsh-ghost-btn"
            onClick={() => { setOpenId(row.id); setTab('diagnostics'); }}>查看</button>
        )}
        <button type="button" className="dsh-ghost-btn subtle-danger"
          onClick={() => setDismissed(prev => (prev.includes(row.id) ? prev : [...prev, row.id]))}>忽略</button>
      </div>
    </div>;
  };

  /** One item shows itself; several collapse into a summary that opens the list. */
  const renderAttention = () => {
    if (!attentionRows.length) return null;
    if (attentionRows.length === 1) {
      return <section className="dsh-attention" aria-label="需要处理">{attentionRow(attentionRows[0])}</section>;
    }
    return <section className="dsh-attention" aria-label="需要处理">
      <button type="button" className="dsh-attention-summary" aria-expanded={attentionOpen}
        onClick={() => setAttentionOpen(open => !open)}>
        <span className="dsh-attention-faces" aria-hidden="true">
          {attentionRows.slice(0, 4).map(row => <span className="dsh-attention-face" key={row.id}>{row.title.slice(0, 1)}</span>)}
        </span>
        <span className="dsh-attention-copy">
          <span className="dsh-attention-title">{attentionRows.length} 项需要处理</span>
          <span className="dsh-attention-detail">影响：{attentionRows.map(row => row.title).join('、')}</span>
        </span>
        <span className={'dsh-attention-chevron' + (attentionOpen ? ' open' : '')}><Icon name="chevronDown" size={14} /></span>
      </button>
      {attentionOpen && <div className="dsh-attention-list">{attentionRows.map(attentionRow)}</div>}
    </section>;
  };

  const renderCard = (row: OfficialPlugin) => {
    const state = officialState(row);
    const installable = !row.onDisk && !row.restartPending;
    return <article className="dsh-mod-card" key={row.id} data-plugin={row.id}>
      <button type="button" className="dsh-mod-main" aria-label={`${row.title} 详情`}
        onClick={() => { setOpenId(row.id); setTab('config'); }}>
        <span className="dsh-mod-copy">
          <span className="dsh-mod-name">{row.title}</span>
          <span className="dsh-mod-desc">{descriptionOf(row) || `${row.id} · v${row.version}`}</span>
        </span>
        <span className="dsh-mod-glyph" aria-hidden="true"><Icon name="plugins" size={22} /></span>
      </button>
      <div className="dsh-mod-foot">
        <span className={'plugin-status-dot ' + state.tone} aria-hidden="true" />
        <span className="dsh-mod-state">{state.label}</span>
        {row.warnings.map(warning => (
          <span key={warning.code} className="status-badge warn" title={warning.message} data-warning={warning.code}>环境提示</span>
        ))}
        {installable && (
          <button type="button" className="dsh-ghost-btn primary dsh-mod-action" disabled={busy || !row.installable}
            onClick={() => void run({ action: 'official.install', id: row.id })}>{installLabel(row)}</button>
        )}
      </div>
    </article>;
  };

  const renderDiagnostics = (row: OfficialPlugin) => <div className="dsh-mod-diag">
    <dl className="dsh-mod-facts">
      <div><dt>模块标识</dt><dd><code>{row.id}</code></dd></div>
      <div><dt>版本</dt><dd>v{row.version}</dd></div>
      <div><dt>加载状态</dt><dd>{row.load}</dd></div>
      <div><dt>运行状态</dt><dd>{row.lifecycle.state}{row.lifecycle.error ? ` · ${row.lifecycle.error}` : ''}</dd></div>
      {row.reason && <div><dt>说明</dt><dd>{row.reason}</dd></div>}
      {row.data.length > 0 && <div><dt>保留的扩展数据</dt><dd>{row.data.join('、')}</dd></div>}
    </dl>
    {row.warnings.map(warning => <p key={warning.code} className="official-warning">{warning.message}</p>)}
    {!row.onDisk && !row.bundled && row.installable && <p className="muted">安装时自动下载与当前版本匹配的官方扩展包，完成后重启 PersonAI 生效。</p>}
    {!row.installable && !row.reason && <p className="muted">当前程序构建不包含此扩展，请使用包含该功能的程序包。</p>}
  </div>;

  const renderDetail = (row: OfficialPlugin) => {
    const state = officialState(row);
    const configPage = row.load === 'loaded' && !row.restartPending
      ? pluginPages.find(page => page.owner === row.id)
      : undefined;
    const needsAttention = ATTENTION_TONES.has(state.tone) && !dismissed.includes(row.id);
    return <section className="dsh-plugin-group" aria-label={row.title}>
      <div className="dsh-group-bar">
        <div className="dsh-group-bar-title">
          <button type="button" className="dsh-ghost-btn" onClick={() => setOpenId(null)}>返回</button>
        </div>
        <div className="dsh-group-bar-actions">
          <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={resource.reload}>刷新</button>
        </div>
      </div>
      <ResourceStatus {...resource} />
      {message && <Notice error={failed}>{message}</Notice>}
      {needsAttention && <section className="dsh-attention" aria-label="需要处理">{attentionRow(row)}</section>}

      <header className="dsh-mod-head">
        <span className="dsh-mod-glyph lg" aria-hidden="true"><Icon name="plugins" size={26} /></span>
        <div className="dsh-mod-head-copy">
          <h3>{row.title}</h3>
          <p className="muted">{descriptionOf(row) || '官方功能扩展'}</p>
          <p className="dsh-mod-meta">
            <span className={'plugin-status-dot ' + state.tone} aria-hidden="true" />
            {row.id} · v{row.version} · {state.label}
          </p>
        </div>
      </header>

      <div className="dsh-mod-tabs" role="tablist" aria-label="扩展详情">
        <button type="button" role="tab" aria-selected={tab === 'config'} className={tab === 'config' ? 'active' : ''}
          onClick={() => setTab('config')}>配置</button>
        <button type="button" role="tab" aria-selected={tab === 'diagnostics'} className={tab === 'diagnostics' ? 'active' : ''}
          onClick={() => setTab('diagnostics')}>诊断</button>
      </div>

      {tab === 'config' ? (
        configPage ? (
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
        ) : (
          <div className="dsh-mod-empty">
            {row.restartPending ? (
              <Notice>扩展刚完成安装，重启桌宠后即可展开配置。</Notice>
            ) : row.load === 'loaded' ? (
              <p className="muted">这个扩展没有可配置的选项。</p>
            ) : (
              <>
                <Notice error={row.load === 'rejected'}>插件未加载，配置已停用。修复后重启即可恢复。</Notice>
                {canRepair(row) && (
                  <button type="button" className="dsh-ghost-btn primary" disabled={busy}
                    onClick={() => void run({ action: 'official.install', id: row.id })}>{repairLabel(row)}</button>
                )}
                {!row.onDisk && !row.restartPending && (
                  <button type="button" className="dsh-ghost-btn primary" disabled={busy || !row.installable}
                    onClick={() => void run({ action: 'official.install', id: row.id })}>{installLabel(row)}</button>
                )}
              </>
            )}
          </div>
        )
      ) : renderDiagnostics(row)}

      <div className="dsh-mod-danger">
        <div className="dsh-mod-danger-copy">
          <strong>{row.onDisk ? '卸载这个扩展' : '删除扩展数据'}</strong>
          <span className="muted">
            {row.onDisk
              ? '会立即停止并收起配置面板，文件将移除，重启后彻底退出进程。聊天记录与记忆不受影响。'
              : `将删除：${row.data.join('、')}。聊天记录与记忆不会删除，此操作不能撤销。`}
          </span>
        </div>
        {row.onDisk ? (
          <button type="button" className="dsh-ghost-btn subtle-danger" disabled={busy} onClick={() => void uninstall(row)}>卸载</button>
        ) : (
          <button type="button" className="dsh-ghost-btn subtle-danger" disabled={busy || row.installed || !row.data.length}
            onClick={() => void deleteData(row)}>删除插件数据</button>
        )}
      </div>
    </section>;
  };

  return (
    <section className="dsh-plugin-group" aria-label="功能扩展">
      {openRow ? renderDetail(openRow) : (
        <>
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
          {renderAttention()}

          {activeRows.length > 0 ? (
            <div className="dsh-mod-grid">{activeRows.map(renderCard)}</div>
          ) : (
            !resource.loading && (
              <Empty>{needle ? '没有匹配的已安装功能扩展。' : '当前没有已安装的功能扩展；可在下方按需展开安装。'}</Empty>
            )
          )}

          {availableRows.length > 0 && (
            <details className="dsh-available-drawer" open={activeRows.length === 0}>
              <summary>可安装的功能扩展（{availableRows.length} 个）</summary>
              <div className="dsh-mod-grid">{availableRows.map(renderCard)}</div>
            </details>
          )}
        </>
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
