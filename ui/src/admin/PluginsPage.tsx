import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import { Icon } from './icons';
import type { CommunityPage, PluginPage } from './navigation';
import './plugins.css';
import { OfficialPlugins, officialState, type OfficialPlugin } from './OfficialPlugins';
import { LocalUpgrade } from './LocalUpgrade';
import { confirmAction } from '../components/ConfirmDialog';

type Manifest = { id: string; name: string; version: string; description: string; permissions: string[]; eventSubscriptions?: string[]; runtime: { kind: string; command?: string; args?: string[]; env?: Record<string, string>; entry?: string; keepAlive?: boolean; url?: string; transport?: string; headers?: Record<string, string> } };
type TrustPolicy = 'ask' | 'auto-read' | 'auto-all';
const trustLabels: Record<TrustPolicy, string> = { ask: '每次确认', 'auto-read': '只读自动允许', 'auto-all': '全部自动允许' };
type ConfigFieldType = 'string' | 'secret' | 'boolean' | 'number' | 'select';
export type PluginConfigField = {
  key: string; label: string; type: ConfigFieldType; required?: boolean; hint?: string;
  default?: unknown; choices?: { id: string; label: string }[]; env?: string; header?: string;
};
export type PluginConfigSnapshot = {
  id: string; name: string; fields: PluginConfigField[]; values: Record<string, unknown>;
  storedSecrets: string[]; missingRequired: string[]; trustPolicy: TrustPolicy; generation: string; revision: string;
};
type PluginTool = { name: string; description: string; annotations?: { readOnlyHint?: boolean; destructiveHint?: boolean; idempotentHint?: boolean; openWorldHint?: boolean }; requiresConfirmation?: boolean };
type EventStatus = { text?: string; ok?: boolean; dropped?: number; timestamp?: string };
type Installed = {
  id: string; manifest: Manifest; enabled: boolean; digest: string; error: string; busy: boolean;
  eventStatus?: EventStatus;
  connected?: boolean; devLink?: boolean; devPath?: string;
  skillFiles?: string[]; skillCount?: number;
  python: string; generation: string; trustPolicy?: TrustPolicy;
  hasConfigSchema?: boolean; missingRequiredConfig?: string[]; tools: PluginTool[];
};
type Isolation = { mode: 'sandboxed' | 'trusted'; runtime: string; available: boolean; reason: string; bundledRuntime?: string };
type JobResult = { message?: string };
type Job = { id?: string; state: string; error?: string; result?: JobResult };
type CoreInventoryItem = { id: string; name: string; description: string; state: string; running: boolean; error: string };
type McpInventoryItem = {
  id: string; name: string; version: string; description: string;
  runtimeKind: string; transport: string; enabled: boolean; connected: boolean; devLink: boolean;
  trustPolicy: TrustPolicy; toolCount: number; tools: string[]; skillCount: number; error: string;
};
type PluginInventoryData = { core: CoreInventoryItem[]; official: OfficialPlugin[]; mcp: McpInventoryItem[] };

const eventLabels: Record<string, string> = { 'agent.runtime.started': '任务开始', 'agent.runtime.finished': '任务结束' };

function eventNames(manifest: Manifest): string {
  return (manifest.eventSubscriptions || []).map(topic => eventLabels[topic] || topic).join('、');
}

const JOB_KEY = 'personai-plugin-job';

function EventReceipt({ status }: { status?: EventStatus }) {
  return <p role="status">{status?.text || '等待首个事件'}
    {!!status?.timestamp && <> · {new Date(status.timestamp).toLocaleTimeString()}</>}
    {!!status?.dropped && <> · 队列已满，跳过 {status.dropped} 次</>}
  </p>;
}

function usePollEvents(watchEvents: boolean, refreshPlugins: () => void) {
  useEffect(() => {
    if (!watchEvents) return;
    const timer = window.setInterval(() => {
      if (!document.hidden && document.documentElement.dataset.settingsVisible !== 'false') refreshPlugins();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [watchEvents, refreshPlugins]);
}

export function CommunityPluginPage({ client, page }: { client: AdminClient; page: CommunityPage }) {
  type Status = Pick<Installed, 'enabled' | 'hasConfigSchema' | 'error' | 'eventStatus'> & {
    version: string; eventSubscriptions: string[];
  };
  const resource = useResource<Status>(client, '/plugins/' + encodeURIComponent(page.owner) + '/page');
  const state = resource.data;
  const [editing, setEditing] = useState(false);
  usePollEvents(Boolean(state?.enabled && state.eventSubscriptions.length), resource.reload);
  return <section className="panel">
    <div className="panel-heading"><div><h1>{page.title}</h1><p className="muted">{page.description}</p></div>
      {state?.hasConfigSchema && <button onClick={() => setEditing(true)}>配置</button>}
    </div>
    <ResourceStatus {...resource} />
    {state && <><p>{page.owner} · v{state.version} · {state.enabled ? '已启用' : '已停用'}</p>
      {!!state.error && <Notice error>{state.error}</Notice>}
      {!!state.eventSubscriptions.length && <>
        <h2>后台订阅</h2><p>{state.eventSubscriptions.map(topic => eventLabels[topic] || topic).join('、')}</p>
        {state.enabled && <EventReceipt status={state.eventStatus} />}
      </>}
    </>}
    {editing && <PluginConfigModal client={client} pluginId={page.owner} pluginName={page.title}
      onClose={() => setEditing(false)} onSaved={() => { setEditing(false); resource.reload(); }} />}
  </section>;
}

function runtimeLabel(kind?: string, transport?: string): string {
  if (kind === 'http') return transport === 'sse' ? '远程 SSE' : '远程 HTTP';
  if (kind === 'command-stdio') return '命令型 MCP';
  return 'Python MCP';
}

export function PluginsPage({ client, pluginPages = [], onNavigate, onPagesChanged }: {
  client: AdminClient;
  pluginPages?: PluginPage[];
  onNavigate?: (page: string) => void;
  onPagesChanged?: () => void;
}) {
  const installed = useResource<{ items: Installed[]; defaultPython: string; isolation?: Isolation }>(client, '/resources/plugins');
  const [inventoryRevision, setInventoryRevision] = useState(0);
  const sandboxed = installed.data?.isolation?.mode === 'sandboxed';
  const [activeTab, setActiveTab] = useState<'config' | 'inventory'>('config');
  const [query, setQuery] = useState('');
  const [detail, setDetail] = useState<Installed | null>(null);
  const [enable, setEnable] = useState<Installed | null>(null);
  const [python, setPython] = useState('');
  const [trust, setTrust] = useState<Installed | null>(null);
  const [trustPolicy, setTrustPolicy] = useState<TrustPolicy>('ask');
  const [configTarget, setConfigTarget] = useState<Installed | null>(null);
  const [upgrade, setUpgrade] = useState<Installed | null>(null);
  const [localOpen, setLocalOpen] = useState(false);
  const [localPath, setLocalPath] = useState('');
  const [localDevLink, setLocalDevLink] = useState(false);
  const [mcpOpen, setMcpOpen] = useState(false);
  const [mcpJson, setMcpJson] = useState('');
  const [jobId, setJobId] = useState(() => (typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(JOB_KEY) || '' : ''));
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const reload = () => { installed.reload(); setInventoryRevision(v => v + 1); onPagesChanged?.(); };
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const busy = submitting || !!jobId;

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const finish = (text: string, error: boolean) => {
      sessionStorage.removeItem(JOB_KEY);
      setJobId(''); setMessage(text); setFailed(error); reloadRef.current();
    };
    const poll = async () => {
      try {
        const job = await client.request<Job>('/jobs/' + encodeURIComponent(jobId));
        if (!active) return;
        if (job.state === 'running') timer = setTimeout(poll, 600);
        else finish(job.state === 'completed' ? (job.result?.message || '操作已完成') : (job.error || '操作已取消'), job.state !== 'completed');
      } catch (error) {
        if (active) finish((error instanceof Error ? error.message : '读取操作进度失败') + '；请刷新检查插件实际状态。', true);
      }
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [client, jobId]);

  const run = async (body: Record<string, unknown>) => {
    setSubmitting(true); setFailed(false); setMessage('');
    try {
      const job = await client.request<Job>('/actions', 'POST', body);
      if (job.state === 'running' && job.id) {
        sessionStorage.setItem(JOB_KEY, job.id); setJobId(job.id);
      } else {
        setFailed(job.state !== 'completed');
        setMessage(job.error || job.result?.message || '操作已完成'); reload();
      }
      return job.state === 'running' || job.state === 'completed';
    } catch (error) { setFailed(true); setMessage(error instanceof Error ? error.message : '操作失败'); reload(); return false; }
    finally { setSubmitting(false); }
  };

  const rows = installed.data?.items || [];
  const watchEvents = activeTab === 'config' && rows.some(row => row.enabled && row.manifest.eventSubscriptions?.length);
  const refreshPlugins = installed.reload;
  usePollEvents(watchEvents, refreshPlugins);

  const needle = query.trim().toLocaleLowerCase();
  const matchText = (...parts: Array<string | undefined>) => !needle || parts.filter(Boolean).join(' ').toLocaleLowerCase().includes(needle);
  const installedItems = rows.filter(row => matchText(row.manifest.id, row.manifest.name, row.manifest.description));
  const hasPythonPlugin = rows.some(row => (row.manifest.runtime?.kind || 'python-stdio') === 'python-stdio');

  return (
    <div className="dsh-plugins-section">
      <div className="dsh-plugins-heading-block">
        <h1>插件与 MCP</h1>
        <p className="dsh-plugins-intro">配置和查看本部署已安装的插件与 MCP 服务。</p>
      </div>

      <div className="dsh-plugin-tabs" role="tablist" aria-label="插件视图">
        <button
          type="button"
          role="tab"
          className="dsh-plugin-tab"
          aria-selected={activeTab === 'config'}
          data-active={activeTab === 'config' ? 'true' : undefined}
          onClick={() => setActiveTab('config')}
        >
          插件配置
        </button>
        <button
          type="button"
          role="tab"
          className="dsh-plugin-tab"
          aria-selected={activeTab === 'inventory'}
          data-active={activeTab === 'inventory' ? 'true' : undefined}
          onClick={() => setActiveTab('inventory')}
        >
          插件列表
        </button>
      </div>

      {busy && (
        <Notice>
          正在处理插件操作…完成后将自动更新列表。
          {jobId && (
            <button onClick={() => void client.request('/jobs/' + jobId, 'DELETE').catch(error => { setFailed(true); setMessage(String(error)); })}>
              取消操作
            </button>
          )}
        </Notice>
      )}
      {message && <Notice error={failed}>{message}</Notice>}

      {activeTab === 'config' ? (
        <div className="dsh-plugin-tabpanel">
          <OfficialPlugins
            client={client}
            pluginPages={pluginPages.filter(page => page.kind !== 'community')}
            onNavigate={onNavigate}
            onChanged={() => { setInventoryRevision(v => v + 1); onPagesChanged?.(); }}
          />

          <section className="dsh-plugin-group dsh-mcp-group" aria-label="MCP 服务与工具插件">
            <div className="dsh-group-bar">
              <div className="dsh-group-bar-title">
                <h3>MCP 服务与社区插件</h3>
                <span>已配置 {rows.length} · 启用 {rows.filter(row => row.enabled).length}</span>
              </div>
              <div className="dsh-group-bar-actions">
                <button type="button" className="dsh-ghost-btn primary" disabled={busy} onClick={() => setMcpOpen(true)}>导入 MCP JSON</button>
                <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={() => setLocalOpen(true)}>本地安装</button>
              </div>
            </div>

            <ResourceStatus {...installed} />
            {hasPythonPlugin && installed.data?.isolation && (sandboxed
              ? <Notice error={!installed.data.isolation.available}>{installed.data.isolation.available
                ? 'Python 插件在受限环境中运行（tools.pluginIsolation = sandboxed）：不能联网，读不到配置、密钥和聊天记录。'
                : '受限模式当前不可用：' + installed.data.isolation.reason + ' Python 插件不会启动，也不会改按信任模式运行。'}</Notice>
              : <Notice>Python 插件按信任模式运行，拥有当前用户的文件与网络权限。</Notice>)}

            {installedItems.length > 0 ? (
              <div className="dsh-pcard-list">
                {installedItems.map(row => {
                  const rtTag = runtimeLabel(row.manifest.runtime?.kind, row.manifest.runtime?.transport);
                  const communityPage = pluginPages.find(page => page.kind === 'community' && page.owner === row.id);
                  const missingCount = row.missingRequiredConfig?.length || 0;
                  return (
                    <article className="dsh-pcard" key={row.id}>
                      <div className="dsh-pcard-header-row">
                        <div className="dsh-pcard-head-main">
                          <div className="dsh-pcard-title-row">
                            <span className="dsh-pcard-name">{row.manifest.name}</span>
                            <span className={'status-badge ' + (row.enabled ? (row.error ? 'bad' : 'good') : '')}>
                              {row.connected && <i className="plugin-live-dot" aria-hidden="true" />}
                              {row.enabled ? (row.connected ? '已连接' : '已启用') : '已停用'}
                            </span>
                            <span className="status-badge">{rtTag}</span>
                            {row.devLink && <span className="status-badge dev-tag">开发模式</span>}
                            {missingCount > 0 && <span className="status-badge warn">待配置（缺 {missingCount} 项）</span>}
                          </div>
                          <span className="dsh-pcard-desc">
                            {row.manifest.description ? `${row.manifest.description} · ` : ''}
                            v{row.manifest.version} · {row.tools.length} 个工具{(row.skillCount || 0) > 0 ? ` · ${row.skillCount} 份 Skill` : ''}{(row.tools.length > 0 || !row.manifest.eventSubscriptions?.length) && ` · ${trustLabels[row.trustPolicy || 'ask']}`}
                          </span>
                        </div>
                        <div className="dsh-pcard-trailing">
                          <button type="button" className="dsh-ghost-btn" onClick={() => setDetail(row)}>详情</button>
                          {communityPage && onNavigate && <button type="button" className="dsh-ghost-btn" onClick={() => onNavigate(communityPage.id)}>打开页面</button>}
                          {row.hasConfigSchema && <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={() => setConfigTarget(row)}>配置</button>}
                          {(row.tools.length > 0 || !row.manifest.eventSubscriptions?.length) &&
                            <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={() => { setTrust(row); setTrustPolicy(row.trustPolicy || 'ask'); }}>信任策略</button>}
                          {!row.devLink && <button type="button" className="dsh-ghost-btn" disabled={busy || row.busy} onClick={() => setUpgrade(row)}>本地升级</button>}
                          {row.devLink && <button type="button" className="dsh-ghost-btn" disabled={busy || row.busy} onClick={() => void run({ action: 'plugin.reload', id: row.id })}>重载</button>}
                          {row.enabled
                            ? <button type="button" className="dsh-ghost-btn" disabled={busy} onClick={() => void run({ action: 'plugin.disable', id: row.id })}>停用</button>
                            : <button type="button" className="dsh-ghost-btn primary" disabled={busy || row.busy} onClick={() => { setPython(row.python || installed.data?.defaultPython || ''); setEnable(row); }}>启用</button>}
                          <button
                            type="button"
                            className="dsh-ghost-btn subtle-danger"
                            disabled={busy || row.busy}
                            onClick={async () => {
                              const ok = await confirmAction({
                                title: row.devLink
                                  ? `移除开发链接「${row.manifest.name}」？`
                                  : `删除「${row.manifest.name}」？`,
                                description: row.devLink
                                  ? '如已启用将自动停用，不会删除源目录。'
                                  : '如已启用将自动停用并立即移除插件文件（保留插件数据）。',
                                confirmLabel: row.devLink ? '移除链接' : '删除',
                                tone: 'danger',
                              });
                              if (ok) void run({ action: 'plugin.uninstall', id: row.id, confirmed: true });
                            }}
                          >
                            {row.devLink ? '移除链接' : '删除'}
                          </button>
                        </div>
                      </div>
                      {!!row.manifest.eventSubscriptions?.length && <div className="dsh-pcard-notes">
                        <span>后台订阅 · {eventNames(row.manifest)}</span>
                        {row.enabled && <EventReceipt status={row.eventStatus} />}
                      </div>}
                      {row.error && <div className="dsh-pcard-notes"><Notice error>{row.error}</Notice></div>}
                    </article>
                  );
                })}
              </div>
            ) : (
              !installed.loading && (
                <p className="dsh-empty-line">
                  尚未配置 MCP 服务或本地工具插件，点击右侧「导入 MCP JSON」即可接入标准 <code>mcpServers</code> 服务。
                </p>
              )
            )}
          </section>
        </div>
      ) : (
        <div className="dsh-plugin-tabpanel">
          <label className="dsh-inv-search">
            <Icon name="search" size={16} />
            <input
              type="search"
              aria-label="搜索插件"
              placeholder="按插件名称或 ID 筛选…"
              value={query}
              onChange={e => setQuery(e.target.value)}
            />
          </label>
          <PluginInventory key={inventoryRevision} client={client} query={needle} />
        </div>
      )}

      {detail && <Modal title={detail.manifest.name} onClose={() => setDetail(null)}><div className="form-stack">
        <p>{detail.manifest.description}</p>
        <p className="muted">{detail.manifest.id} · v{detail.manifest.version}</p>
        <h3>声明的权限与用途</h3>
        {detail.manifest.permissions.length ? <ul>{detail.manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul> : <p>未声明额外用途</p>}
        {!!detail.skillFiles?.length && <><h3>内嵌 Skill 文档</h3><ul>{detail.skillFiles.map(file => <li key={file}><code>{file}</code></li>)}</ul></>}
        {detail.devLink && detail.devPath && <label>开发模式源目录<input readOnly value={detail.devPath} /></label>}
        <h3>提供的工具</h3>
        {detail.tools.length ? detail.tools.map(tool => <div className="plugin-tool" key={tool.name}>
          <p><strong>{tool.name}</strong> · {tool.description}</p>
          <div className="plugin-tags">
            {tool.annotations?.readOnlyHint === true && <span>插件声明只读</span>}
            {tool.annotations?.destructiveHint === true && <span>插件声明有破坏性</span>}
            {tool.annotations?.idempotentHint === true && <span>插件声明可重复执行</span>}
            {tool.annotations?.openWorldHint === true && <span>插件声明访问外部资源</span>}
            <span>{tool.requiresConfirmation === false ? '按插件策略自动允许' : '需要确认'}</span>
          </div>
        </div>) : <p className="muted">{detail.enabled ? '没有工具' : '启用时读取工具列表'}</p>}
        <label>安装内容校验值<input readOnly value={detail.digest} /></label>
      </div></Modal>}

      {trust && <Modal title={'信任策略 · ' + trust.manifest.name} onClose={() => setTrust(null)}>
        <form className="form-stack" onSubmit={async e => {
          e.preventDefault();
          const saved = await run({ action: 'plugin.trust', id: trust.id, trustPolicy, revision: trust.generation, confirmed: true });
          if (saved) setTrust(null);
        }}>
          <label>工具调用授权<select value={trustPolicy} onChange={e => setTrustPolicy(e.target.value as TrustPolicy)}>
            {Object.entries(trustLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          {trustPolicy === 'ask' && <p>每次调用此插件的工具都需要确认。</p>}
          {trustPolicy === 'auto-read' && <p>仅自动允许插件声明只读且没有声明破坏性的工具，其余工具每次确认。标注由插件作者提供，请先确认可信。</p>}
          {trustPolicy === 'auto-all' && <p>此插件的全部工具可自动执行，包括修改数据、删除内容和向外部服务发送请求。请确认你信任该插件的全部操作。</p>}
          <p className="muted">策略会保存到本机。更改后取消该插件的在途操作，后续调用使用新策略。执行权限和渠道限制仍会参与判断。</p>
          {failed && message && <Notice error>{message}</Notice>}
          <div className="form-actions"><button type="button" onClick={() => setTrust(null)}>取消</button><button className="primary" disabled={busy}>确认并保存</button></div>
        </form>
      </Modal>}

      {enable && <Modal title={'启用 ' + enable.manifest.name} onClose={() => setEnable(null)}><form className="form-stack" onSubmit={e => { e.preventDefault(); const kind = enable.manifest.runtime?.kind; void run({ action: 'plugin.enable', id: enable.id, python: kind === 'command-stdio' || kind === 'http' || sandboxed ? '' : python, digest: enable.digest, confirmed: true }); setEnable(null); }}>
        {enable.manifest.runtime?.kind === 'http'
          ? <>
            <p>启用会连接远程 MCP 服务（{enable.manifest.runtime.transport || 'streamable-http'}）：<code>{enable.manifest.runtime.url}</code></p>
            {enable.manifest.runtime.headers && Object.keys(enable.manifest.runtime.headers).length > 0 && <p className="muted">附带请求头：{Object.keys(enable.manifest.runtime.headers).join(', ')}（值已隐藏）</p>}
            <p className="muted">远程工具调用会将参数发送到目标地址。请确认你信任该服务端点。</p>
          </>
          : enable.manifest.runtime?.kind === 'command-stdio'
          ? <>
            <p>启用会运行外部命令：<code>{[enable.manifest.runtime.command, ...(enable.manifest.runtime.args || [])].join(' ')}</code></p>
            <p className="muted">命令型 MCP 服务不在本机沙箱内运行，首次可能从网络下载依赖{enable.manifest.runtime.keepAlive ? '；已启用长连接复用，停用或退出时自动关闭进程' : ''}。请确认你信任其来源与命令内容。</p>
          </>
          : sandboxed ? <>
            <p>此插件将在受限环境中运行：只能读取运行时与插件自身文件，不能联网，读不到 PersonAI 的配置、密钥和聊天记录。</p>
            <p className="muted">使用受限运行时 <code>{installed.data?.isolation?.runtime}</code>，不加载第三方库，也不提供插件数据目录。</p>
          </>
          : <>
            <p>启用会运行此插件的 Python 程序。请确认你信任其来源；权限声明不构成系统沙箱。</p>
            <label>Python 解释器绝对路径<input required value={python} onChange={e => setPython(e.target.value)} placeholder="C:\Python313\python.exe" /></label>
            <p className="muted">依赖需由插件作者说明并单独安装；启用时会检查工具是否可用。</p>
          </>}
        <p>当前信任策略为{trustLabels[enable.trustPolicy || 'ask']}，可在卡片的“信任策略”中修改。</p>
        {(enable.missingRequiredConfig?.length || 0) > 0 && <Notice error>该插件还有 {enable.missingRequiredConfig!.length} 项必填配置尚未填写，请先完成配置再启用。<button type="button" onClick={() => { const target = enable; setEnable(null); setConfigTarget(target); }}>去配置</button></Notice>}
        {!!enable.manifest.eventSubscriptions?.length && <Notice>
          启用后会自动向上述服务发送{eventNames(enable.manifest)}通知。内容仅含事件编号、类型、时间和结束状态。插件可返回一行状态文字。
        </Notice>}
        <ul>{enable.manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul>
        <div className="form-actions"><button type="button" onClick={() => setEnable(null)}>取消</button><button className="primary" disabled={busy || (enable.missingRequiredConfig?.length || 0) > 0}>信任并启用</button></div>
      </form></Modal>}

      {upgrade && <LocalUpgrade client={client} id={upgrade.id} name={upgrade.manifest.name} onClose={() => setUpgrade(null)} onCommit={run} />}

      {configTarget && <PluginConfigModal client={client} pluginId={configTarget.id} pluginName={configTarget.manifest.name}
        onClose={() => setConfigTarget(null)}
        onSaved={() => { setConfigTarget(null); setFailed(false); setMessage('插件配置已保存。'); reload(); }} />}

      {localOpen && <Modal title={localDevLink ? '开发模式链接本地插件' : '安装本地插件包'} onClose={() => setLocalOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: localDevLink ? 'plugin.link_dev' : 'plugin.install', path: localPath }); setLocalOpen(false); }}>
        <label>{localDevLink ? '插件源码文件夹绝对路径' : '插件文件夹或 ZIP 绝对路径'}<input required value={localPath} onChange={e => setLocalPath(e.target.value)} placeholder="E:\workspace\my-plugin" /></label>
        <label className="check"><input type="checkbox" checked={localDevLink} onChange={e => setLocalDevLink(e.target.checked)} /><span>开发模式链接（直接指向本地源码目录，修改后可一键重载；移除链接不会删除源文件夹）</span></label>
        <p className="muted">包根目录需包含 plugin.json（可附带 SKILL.md）。登记完成后默认停用，核对后启用。</p>
        <div className="form-actions"><button type="button" onClick={() => setLocalOpen(false)}>取消</button><button className="primary" disabled={busy}>{localDevLink ? '链接' : '安装'}</button></div>
      </form></Modal>}

      {mcpOpen && <Modal title="导入标准 mcpServers JSON" onClose={() => setMcpOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'plugin.import_mcp', text: mcpJson }); setMcpOpen(false); setMcpJson(''); }}>
        <p>粘贴标准 <code>mcpServers</code> JSON（兼容 Claude Desktop / Cursor / Cherry Studio / VS Code 格式），支持本地命令型（默认长连接复用）与远程 Streamable HTTP / SSE 服务。</p>
        <label>MCP 配置 JSON<textarea required rows={10} value={mcpJson} onChange={e => setMcpJson(e.target.value)} placeholder={'{\n  "mcpServers": {\n    "demo": {\n      "command": "npx",\n      "args": ["-y", "@modelcontextprotocol/server-memory"]\n    },\n    "remote-docs": {\n      "url": "https://mcp.example.com/mcp"\n    }\n  }\n}'} /></label>
        <p className="muted">导入后默认停用，请核对命令或地址并确认启用。</p>
        <div className="form-actions"><button type="button" onClick={() => setMcpOpen(false)}>取消</button><button className="primary" disabled={busy}>导入</button></div>
      </form></Modal>}
    </div>
  );
}

function PluginInventory({ client, query }: { client: AdminClient; query: string }) {
  const inventory = useResource<PluginInventoryData>(client, '/resources/plugin-inventory');
  return <PluginInventoryTab data={inventory.data} loading={inventory.loading} error={inventory.error} query={query} onReload={inventory.reload} />;
}

/** Read-only DSH-style 2-column Plugin Inventory view (`PluginInventorySettingsTab`). */
export function PluginInventoryTab({ data, loading, error, query, onReload }: {
  data?: PluginInventoryData;
  loading: boolean;
  error: string;
  query: string;
  onReload: () => void;
}) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const toggle = (key: string) => setExpanded(prev => (prev === key ? null : key));
  const match = (...parts: Array<string | undefined>) => !query || parts.filter(Boolean).join(' ').toLocaleLowerCase().includes(query);
  const mcpRows = (data?.mcp || []).filter(item => match(item.id, item.name, item.description, ...item.tools));
  const officialRows = (data?.official || []).filter(item => match(item.id, item.title));
  const coreRows = (data?.core || []).filter(item => match(item.id, item.name, item.description));

  return (
    <div className="dsh-inv-catalog" aria-label="插件只读清单">
      <ResourceStatus loading={loading} error={error} reload={onReload} />
      {data && (
        <>
          <section className="dsh-inv-group">
            <div className="dsh-group-bar">
              <div className="dsh-group-bar-title">
                <h3>功能扩展</h3>
                <span>{officialRows.length} 个模块</span>
              </div>
            </div>
            {officialRows.length > 0 ? (
              <ul className="dsh-inv-grid">
                {officialRows.map(row => {
                  const st = officialState(row);
                  const key = 'off:' + row.id;
                  const open = expanded === key;
                  const dotTone = st.tone === 'good' ? ' good' : st.tone === 'bad' ? ' bad' : st.tone === 'warn' ? ' warn' : '';
                  return (
                    <li className="dsh-inv-card" key={row.id} data-open={open ? 'true' : undefined}>
                      <button type="button" className="dsh-inv-card-btn" aria-expanded={open} onClick={() => toggle(key)}>
                        <span className="dsh-inv-main-row">
                          <strong className="dsh-inv-title">{row.title}</strong>
                          <span className="dsh-inv-trailing">
                            <span className={'plugin-status-dot' + dotTone} aria-hidden="true" />
                            <span className={'status-badge ' + st.tone}>{st.label}</span>
                            <Icon name="chevronDown" size={13} />
                          </span>
                        </span>
                        <code className="dsh-inv-id">{row.id}</code>
                      </button>
                      {open && (
                        <div className="dsh-inv-details">
                          <dl className="dsh-inv-facts">
                            <div><dt>模块标识</dt><dd><code>{row.id}</code></dd></div>
                            <div><dt>版本</dt><dd>v{row.version}</dd></div>
                            <div><dt>加载状态</dt><dd>{row.load}</dd></div>
                            <div><dt>运行状态</dt><dd>{row.lifecycle.state}</dd></div>
                            {row.reason && <div><dt>说明</dt><dd>{row.reason}</dd></div>}
                          </dl>
                          {row.warnings.map(w => <p key={w.code} className="official-warning">{w.message}</p>)}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <Empty>没有匹配的功能扩展。</Empty>
            )}
          </section>

          <section className="dsh-inv-group">
            <div className="dsh-group-bar">
              <div className="dsh-group-bar-title">
                <h3>MCP 与工具插件</h3>
                <span>{mcpRows.length} 个服务</span>
              </div>
            </div>
            {mcpRows.length > 0 ? (
              <ul className="dsh-inv-grid">
                {mcpRows.map(item => {
                  const key = 'mcp:' + item.id;
                  const open = expanded === key;
                  const dotTone = item.enabled ? (item.error ? ' bad' : ' good') : '';
                  return (
                    <li className="dsh-inv-card" key={item.id} data-open={open ? 'true' : undefined}>
                      <button type="button" className="dsh-inv-card-btn" aria-expanded={open} onClick={() => toggle(key)}>
                        <span className="dsh-inv-main-row">
                          <strong className="dsh-inv-title">{item.name}</strong>
                          <span className="dsh-inv-trailing">
                            <span className={'plugin-status-dot' + dotTone} aria-hidden="true" />
                            <span className={'status-badge ' + (item.enabled ? (item.error ? 'bad' : 'good') : '')}>
                              {item.enabled ? (item.connected ? '已连接' : '已启用') : '已停用'}
                            </span>
                            <Icon name="chevronDown" size={13} />
                          </span>
                        </span>
                        <code className="dsh-inv-id">{item.id} · {item.toolCount} 工具</code>
                      </button>
                      <div className="dsh-inv-details" hidden={!open}>
                        <dl className="dsh-inv-facts">
                          <div><dt>类型</dt><dd>{runtimeLabel(item.runtimeKind, item.transport)}</dd></div>
                          <div><dt>版本</dt><dd>v{item.version || '—'}</dd></div>
                          <div><dt>信任策略</dt><dd>{trustLabels[item.trustPolicy || 'ask']}</dd></div>
                          {item.tools.length > 0 && <div><dt>暴露工具</dt><dd><code>{item.tools.join(', ')}</code></dd></div>}
                        </dl>
                        {item.error && <Notice error>{item.error}</Notice>}
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="dsh-empty-line">{query ? '没有匹配的 MCP 服务。' : '当前未配置 MCP 服务或工具插件。'}</p>
            )}
          </section>

          <details className="dsh-available-drawer" open={!!query && coreRows.length > 0}>
            <summary>内置核心宿主服务（{coreRows.length} 项 · 只读）</summary>
            <ul className="dsh-inv-grid">
              {coreRows.map(item => (
                <li className="dsh-inv-card" key={item.id}>
                  <div className="dsh-inv-card-static">
                    <span className="dsh-inv-main-row">
                      <strong className="dsh-inv-title">{item.name}</strong>
                      <span className="dsh-inv-trailing">
                        <span className={'plugin-status-dot' + (item.running ? ' good' : item.error ? ' bad' : '')} aria-hidden="true" />
                        <span className={'status-badge ' + (item.running ? 'good' : item.error ? 'bad' : '')}>{item.running ? '运行中' : item.state}</span>
                      </span>
                    </span>
                    <code className="dsh-inv-id">{item.id}</code>
                    <p className="dsh-inv-static-desc">{item.description}</p>
                    {item.error && <Notice error>{item.error}</Notice>}
                  </div>
                </li>
              ))}
            </ul>
          </details>
        </>
      )}
    </div>
  );
}

export function PluginConfigModal({ client, pluginId, pluginName, onClose, onSaved }: {
  client: AdminClient; pluginId: string; pluginName: string; onClose: () => void; onSaved: () => void;
}) {
  const path = '/plugins/' + encodeURIComponent(pluginId) + '/config';
  const resource = useResource<PluginConfigSnapshot>(client, path);
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [clearSecrets, setClearSecrets] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!resource.data) return;
    setDraft(resource.data.values || {});
    setClearSecrets([]);
  }, [resource.data]);

  const storedSet = new Set(resource.data?.storedSecrets || []);
  const fields = resource.data?.fields || [];

  const updateValue = (key: string, value: unknown) => {
    setDraft(prev => ({ ...prev, [key]: value }));
    if (clearSecrets.includes(key)) setClearSecrets(prev => prev.filter(k => k !== key));
  };

  const toggleClearSecret = (key: string, checked: boolean) => {
    setClearSecrets(prev => checked ? [...prev.filter(k => k !== key), key] : prev.filter(k => k !== key));
    if (checked) setDraft(prev => ({ ...prev, [key]: '' }));
  };

  const save = async () => {
    if (!resource.data || saving) return;
    setSaving(true); setError('');
    try {
      await client.request<PluginConfigSnapshot>(path, 'PUT', {
        revision: resource.data.revision,
        values: draft,
        clearSecrets,
      });
      onSaved();
    } catch (ex) {
      setError(ex instanceof Error ? ex.message : '保存插件配置失败');
    } finally {
      setSaving(false);
    }
  };

  return <Modal title={'配置 · ' + pluginName} onClose={onClose}>
    <ResourceStatus {...resource} />
    {error && <Notice error>{error}</Notice>}
    {resource.data && (fields.length === 0
      ? <Empty>该插件未声明可配置项。</Empty>
      : <form className="form-stack" onSubmit={e => { e.preventDefault(); void save(); }}>
        {fields.map(field => {
          const val = draft[field.key];
          const hasStored = storedSet.has(field.key);
          const cleared = clearSecrets.includes(field.key);
          return <div className="plugin-config-field" key={field.key}>
            <label className="plugin-config-label">
              <span>{field.label}</span>
              {field.required && <em className="plugin-required">必填</em>}
              {field.type === 'secret' && hasStored && !cleared && <span className="plugin-secret-badge">已加密保存</span>}
              {field.env && <small className="muted">环境变量 {field.env}</small>}
              {field.header && <small className="muted">请求头 {field.header}</small>}
            </label>
            {field.type === 'boolean'
              ? <label className="check"><input type="checkbox" checked={Boolean(val)} onChange={e => updateValue(field.key, e.target.checked)} /><span>启用</span></label>
              : field.type === 'select'
              ? <select value={String(val ?? '')} onChange={e => updateValue(field.key, e.target.value)}>
                {(field.choices || []).map(choice => <option key={choice.id} value={choice.id}>{choice.label}</option>)}
              </select>
              : field.type === 'number'
              ? <input type="number" step="any" value={val === undefined || val === null ? '' : String(val)}
                onChange={e => updateValue(field.key, e.target.value === '' ? '' : Number(e.target.value))} />
              : field.type === 'secret'
              ? <>
                <input type="password" autoComplete="new-password" value={String(val ?? '')}
                  placeholder={hasStored && !cleared ? '留空保持已保存的凭据' : '输入密钥'}
                  onChange={e => updateValue(field.key, e.target.value)} />
                {hasStored && <label className="check plugin-clear-secret">
                  <input type="checkbox" checked={cleared} onChange={e => toggleClearSecret(field.key, e.target.checked)} />
                  <span>清除已保存的凭据</span>
                </label>}
              </>
              : <input type="text" value={String(val ?? '')} onChange={e => updateValue(field.key, e.target.value)} />}
            {field.hint && <small className="muted">{field.hint}</small>}
          </div>;
        })}
        <p className="muted">密钥会使用系统凭据库加密存储，不会以明文回显。保存后如果插件正在运行，建议停用并重新启用使新配置立即生效。</p>
        <div className="form-actions">
          <button type="button" onClick={onClose}>取消</button>
          <button className="primary" disabled={saving}>{saving ? '保存中…' : '保存配置'}</button>
        </div>
      </form>)}
  </Modal>;
}
