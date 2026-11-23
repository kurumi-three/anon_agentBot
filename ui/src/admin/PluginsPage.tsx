import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import type { PluginPage } from './navigation';
import './plugins.css';
import { OfficialPlugins } from './OfficialPlugins';

type Manifest = { id: string; name: string; version: string; description: string; permissions: string[]; runtime: { kind: string; command?: string; args?: string[]; env?: Record<string, string>; entry?: string; keepAlive?: boolean; url?: string; transport?: string; headers?: Record<string, string> } };
type CatalogItem = Manifest & { author: string; category: string; format: string; compatible: boolean; builtin: boolean; homepage: string; sha256: string };
type Catalog = { items: CatalogItem[]; revision: string; source: string; updatedAt: number | null };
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
type UpgradeChanges = {
  permissionsChanged?: boolean;
  runtimeChanged?: boolean;
  configSchemaChanged?: boolean;
  skillsChanged?: boolean;
  sourceChanged?: boolean;
  isolationChanged?: boolean;
  tools?: { added: string[]; removed: string[]; changed: string[] } | null;
};
type Installed = {
  id: string; manifest: Manifest; enabled: boolean; digest: string; error: string; busy: boolean;
  connected?: boolean; upgrading?: boolean; devLink?: boolean; devPath?: string;
  skillFiles?: string[]; skillCount?: number;
  python: string; generation: string; trustPolicy?: TrustPolicy;
  hasConfigSchema?: boolean; missingRequiredConfig?: string[]; tools: PluginTool[];
};
type Isolation = { mode: 'sandboxed' | 'trusted'; runtime: string; available: boolean; reason: string; bundledRuntime?: string };
type JobResult = { message?: string; requiresConfirmation?: boolean; previousVersion?: string; version?: string; changes?: UpgradeChanges };
type Job = { id?: string; state: string; error?: string; result?: JobResult };
const JOB_KEY = 'personai-plugin-job';

export function formatUpgradeResult(result?: JobResult): string {
  const base = result?.message || '操作已完成';
  const changes = result?.changes;
  if (!changes) return base;
  const notes: string[] = [];
  if (changes.permissionsChanged) notes.push('权限说明变更');
  if (changes.runtimeChanged) notes.push('运行时变更');
  if (changes.configSchemaChanged) notes.push('配置项变更');
  if (changes.skillsChanged) notes.push('内嵌 Skill 变更');
  if (changes.sourceChanged) notes.push('安装来源变更');
  if (changes.isolationChanged) notes.push('运行隔离模式变更');
  if (changes.tools) {
    if (changes.tools.added.length) notes.push('新增工具 ' + changes.tools.added.join('、'));
    if (changes.tools.removed.length) notes.push('移除工具 ' + changes.tools.removed.join('、'));
    if (changes.tools.changed.length) notes.push('工具说明变更 ' + changes.tools.changed.join('、'));
  }
  const versionSpan = result?.previousVersion && result?.version ? `（v${result.previousVersion} → v${result.version}）` : '';
  return notes.length ? `${base}${versionSpan} 变更：${notes.join('；')}。` : `${base}${versionSpan}`;
}

export function PluginsPage({ client, pluginPages = [], onNavigate }: { client: AdminClient; pluginPages?: PluginPage[]; onNavigate?: (page: string) => void }) {
  const catalog = useResource<Catalog>(client, '/resources/market');
  const installed = useResource<{ items: Installed[]; defaultPython: string; isolation?: Isolation }>(client, '/resources/plugins');
  const sandboxed = installed.data?.isolation?.mode === 'sandboxed';
  const [tab, setTab] = useState('market');
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [compatibleOnly, setCompatibleOnly] = useState(true);
  const [detail, setDetail] = useState<CatalogItem | Installed | null>(null);
  const [enable, setEnable] = useState<Installed | null>(null);
  const [python, setPython] = useState('');
  const [trust, setTrust] = useState<Installed | null>(null);
  const [trustPolicy, setTrustPolicy] = useState<TrustPolicy>('ask');
  const [configTarget, setConfigTarget] = useState<Installed | null>(null);
  const [upgradeTarget, setUpgradeTarget] = useState<{ local: Installed; target: CatalogItem } | null>(null);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [source, setSource] = useState('');
  const [localOpen, setLocalOpen] = useState(false);
  const [localPath, setLocalPath] = useState('');
  const [localDevLink, setLocalDevLink] = useState(false);
  const [mcpOpen, setMcpOpen] = useState(false);
  const [mcpJson, setMcpJson] = useState('');
  const [jobId, setJobId] = useState(() => (typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(JOB_KEY) || '' : ''));
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const reload = () => { catalog.reload(); installed.reload(); };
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
        else finish(job.state === 'completed' ? formatUpgradeResult(job.result) : job.error || '操作已取消', job.state !== 'completed');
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
        setMessage(job.error || formatUpgradeResult(job.result)); reload();
      }
      return job.state === 'running' || job.state === 'completed';
    } catch (error) { setFailed(true); setMessage(error instanceof Error ? error.message : '操作失败'); installed.reload(); return false; }
    finally { setSubmitting(false); }
  };
  const rows = installed.data?.items || [];
  const search = (row: Manifest) => [row.id, row.name, row.description].join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  const items = (catalog.data?.items || []).filter(row => search(row) && (!category || row.category === category) && (!compatibleOnly || row.compatible)).sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
  const categories = [...new Set((catalog.data?.items || []).map(row => row.category))];
  const installedItems = rows.filter(row => search(row.manifest));
  const manifest = detail && ('manifest' in detail ? detail.manifest : detail);

  return <>
    <div className="panel-heading"><div><h1>插件市场</h1><p className="muted">发现工具、查看权限，按需安装和启用。</p></div><div className="row-actions">
      <button disabled={busy} onClick={() => setMcpOpen(true)}>导入 MCP JSON</button>
      <button disabled={busy} onClick={() => setLocalOpen(true)}>本地安装</button>
      <button disabled={busy || !catalog.data} onClick={() => { setSource(catalog.data?.source || ''); setSourceOpen(true); }}>插件源</button>
      <button disabled={busy} onClick={() => void run({ action: 'market.refresh' })}>刷新目录</button>
    </div></div>
    <OfficialPlugins client={client} pluginPages={pluginPages} onNavigate={onNavigate} />
    <h2 className="plugin-section-title">第三方工具插件</h2>
    <ResourceStatus {...catalog} /><ResourceStatus {...installed} />
    {busy && <Notice>正在处理插件操作…完成后将自动更新列表。{jobId && <button onClick={() => void client.request('/jobs/' + jobId, 'DELETE').catch(error => { setFailed(true); setMessage(String(error)); })}>取消操作</button>}</Notice>}
    {message && <Notice error={failed}>{message}</Notice>}
    {tab === 'installed' && installed.data?.isolation && (sandboxed
      ? <Notice error={!installed.data.isolation.available}>{installed.data.isolation.available
        ? 'Python 插件在受限环境中运行（tools.pluginIsolation = sandboxed）：不能联网，读不到配置、密钥和聊天记录。'
        : '受限模式当前不可用：' + installed.data.isolation.reason + ' Python 插件不会启动，也不会改按信任模式运行。'}</Notice>
      : <Notice>Python 插件按信任模式运行，拥有当前用户的文件与网络权限。{installed.data.isolation.bundledRuntime
        ? '将 tools.pluginIsolation 设为 sandboxed 后改为受限运行，使用随程序提供的运行时。'
        : '将 tools.pluginIsolation 设为 sandboxed 并配置 tools.isolatedRuntime 后改为受限运行。'}</Notice>)}
    <section className="panel market-summary"><div><strong>{catalog.data?.items.length ?? 0} 个目录插件</strong><span className="muted"> · 已安装 {rows.length} 个 · 已启用 {rows.filter(row => row.enabled).length} 个</span></div><p className="muted">{catalog.data?.source ? '内置目录 + 自定义插件源' : '当前使用内置目录，可添加 PersonAI 兼容插件源。'}{catalog.data?.updatedAt ? ' · 更新于 ' + new Date(catalog.data.updatedAt * 1000).toLocaleString() : ''}</p></section>
    <div className="toolbar plugin-toolbar"><div className="tabs"><button className={tab === 'market' ? 'active' : ''} onClick={() => setTab('market')}>发现插件</button><button className={tab === 'installed' ? 'active' : ''} onClick={() => setTab('installed')}>已安装</button></div><input aria-label="搜索插件" placeholder="搜索名称、ID 或用途" value={query} onChange={e => setQuery(e.target.value)} />{tab === 'market' && <><select aria-label="插件分类" value={category} onChange={e => setCategory(e.target.value)}><option value="">所有分类</option>{categories.map(value => <option key={value}>{value}</option>)}</select><label className="check"><input type="checkbox" checked={compatibleOnly} onChange={e => setCompatibleOnly(e.target.checked)} />仅兼容</label></>}<button disabled={busy} onClick={reload}>刷新状态</button></div>
    {tab === 'market' ? <div className="plugin-grid">{items.map(row => {
      const local = rows.find(value => value.id === row.id);
      const canUpgrade = !!local && !local.devLink && local.manifest.version !== row.version && row.compatible;
      return <article className="panel plugin-card" key={row.id}><div className="plugin-card-title"><span className="plugin-icon">{row.name.slice(0, 1)}</span><div><h2>{row.name}</h2><small className="muted">{row.author} · v{row.version}</small></div></div><p>{row.description}</p><div className="plugin-tags"><span>{row.category}</span><span>{row.builtin ? '随程序提供' : '自定义源'}</span>{!row.compatible && <span>协议不兼容</span>}{local && <span>{local.enabled ? '已启用' : '已安装'}</span>}{local?.devLink && <span className="dev-tag">开发模式</span>}</div>{canUpgrade && <p className="muted">当前已装 v{local!.manifest.version}，可原地更新到 v{row.version}（保留数据与凭据）。</p>}{local?.devLink && local.manifest.version !== row.version && <p className="muted">当前为开发模式链接（v{local.manifest.version}），不支持市场原地更新。</p>}<div className="form-actions"><button onClick={() => setDetail(row)}>详情</button>{canUpgrade
        ? <button className="primary" disabled={busy || local!.busy || !catalog.data} onClick={() => setUpgradeTarget({ local: local!, target: row })}>更新到 v{row.version}</button>
        : <button className="primary" disabled={busy || !!local || !row.compatible || !installed.data} onClick={() => void run({ action: 'market.install', id: row.id, revision: catalog.data!.revision })}>{local ? '已安装' : '安装'}</button>}</div></article>;
    })}{!items.length && !catalog.loading && <Empty>没有匹配的插件。可调整搜索条件或配置插件源。</Empty>}</div> : <div className="plugin-grid">{installedItems.map(row => {
      const kind = row.manifest.runtime?.kind;
      const runtimeTag = kind === 'http'
        ? (row.manifest.runtime.transport === 'sse' ? '远程 SSE' : '远程 HTTP')
        : kind === 'command-stdio' ? '命令型 MCP' : 'Python MCP';
      const missingCount = row.missingRequiredConfig?.length || 0;
      const marketUpdate = !row.devLink
        ? catalog.data?.items.find(item => item.id === row.id && item.compatible && item.version !== row.manifest.version)
        : undefined;
      return <article className="panel plugin-card" key={row.id}><div className="plugin-card-title"><span className="plugin-icon">{row.manifest.name.slice(0, 1)}</span><div><h2>{row.manifest.name}</h2><small className="muted">v{row.manifest.version} · {row.enabled ? '已启用' : '已停用'}</small></div></div><p>{row.manifest.description}</p><div className="plugin-tags"><span>{runtimeTag}</span>{row.devLink && <span className="dev-tag">开发模式</span>}{row.manifest.runtime?.keepAlive && <span>长连接</span>}{row.connected && <span className="live"><i className="plugin-live-dot" aria-hidden="true" />已连接</span>}<span>{row.tools.length} 个工具</span>{(row.skillCount || 0) > 0 && <span>含 {row.skillCount} 份 Skill</span>}<span>{trustLabels[row.trustPolicy || 'ask']}</span>{missingCount > 0 && <span className="warn-tag">待配置（缺 {missingCount} 项）</span>}{row.upgrading ? <span className="warn-tag">升级中</span> : row.busy && <span>运行中</span>}</div>{row.error && <Notice error>{row.error}</Notice>}<div className="form-actions"><button onClick={() => setDetail(row)}>详情</button>{row.hasConfigSchema && <button disabled={busy} onClick={() => setConfigTarget(row)}>配置</button>}<button disabled={busy} onClick={() => { setTrust(row); setTrustPolicy(row.trustPolicy || 'ask'); }}>信任策略</button>{row.devLink && <button disabled={busy || row.busy} onClick={() => void run({ action: 'plugin.reload', id: row.id })}>重载</button>}{marketUpdate && <button className="primary" disabled={busy || row.busy} onClick={() => setUpgradeTarget({ local: row, target: marketUpdate })}>更新到 v{marketUpdate.version}</button>}{row.enabled ? <button disabled={busy} onClick={() => void run({ action: 'plugin.disable', id: row.id })}>停用</button> : <button className="primary" disabled={busy || row.busy} onClick={() => { setPython(row.python || installed.data?.defaultPython || ''); setEnable(row); }}>启用</button>}<button className="danger" disabled={busy || row.busy} onClick={() => { const promptText = row.devLink ? '移除开发链接“' + row.manifest.name + '”？只会取消登记，不会删除工作区源目录和插件数据。' : '卸载“' + row.manifest.name + '”？插件文件将移除，插件数据保留。'; if (window.confirm(promptText)) void run({ action: 'plugin.uninstall', id: row.id, confirmed: true }); }}>{row.devLink ? '移除链接' : '卸载'}</button></div></article>;
    })}{!installedItems.length && !installed.loading && <Empty>尚无匹配的已安装插件。去“发现插件”安装、导入 MCP JSON 或选择本地插件包。</Empty>}</div>}
    {detail && manifest && <Modal title={manifest.name} onClose={() => setDetail(null)}><div className="form-stack"><p>{manifest.description}</p><p className="muted">{manifest.id} · v{manifest.version}</p><h3>声明的权限与用途</h3>{manifest.permissions.length ? <ul>{manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul> : <p>未声明额外用途</p>}{'manifest' in detail ? <>{!!detail.skillFiles?.length && <><h3>内嵌 Skill 文档</h3><ul>{detail.skillFiles.map(file => <li key={file}><code>{file}</code></li>)}</ul></>}{detail.devLink && detail.devPath && <label>开发模式源目录<input readOnly value={detail.devPath} /></label>}<h3>提供的工具</h3>{detail.tools.length ? detail.tools.map(tool => <div className="plugin-tool" key={tool.name}>
        <p><strong>{tool.name}</strong> · {tool.description}</p>
        <div className="plugin-tags">
          {tool.annotations?.readOnlyHint === true && <span>插件声明只读</span>}
          {tool.annotations?.destructiveHint === true && <span>插件声明有破坏性</span>}
          {tool.annotations?.idempotentHint === true && <span>插件声明可重复执行</span>}
          {tool.annotations?.openWorldHint === true && <span>插件声明访问外部资源</span>}
          <span>{tool.requiresConfirmation === false ? '按插件策略自动允许' : '需要确认'}</span>
        </div>
      </div>) : <p className="muted">启用时读取工具列表</p>}<label>安装内容校验值<input readOnly value={detail.digest} /></label></> : <><p>兼容性：{detail.compatible ? 'PersonAI Python MCP 插件' : '此协议暂不支持安装'}</p>{detail.homepage && <label>项目地址<input readOnly value={detail.homepage} /></label>}<label>内容校验值<input readOnly value={detail.sha256} /></label></>}</div></Modal>}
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
        <p className="muted">策略会保存到本机。更改后取消该插件的在途操作，后续调用使用新策略。已发生的外部操作需自行核实。执行权限和渠道限制仍会参与判断。</p>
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
        <p className="muted">命令型插件（如 npx/uvx 启动的 MCP 服务）不在本机沙箱内运行，首次可能从网络下载依赖{enable.manifest.runtime.keepAlive ? '；已启用长连接复用，停用或退出时自动关闭进程' : ''}。请确认你信任其来源与命令内容；权限声明不构成系统沙箱。</p>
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
    <p>当前信任策略为{trustLabels[enable.trustPolicy || 'ask']}，可在已安装卡片的“信任策略”中修改。</p>
    {(enable.missingRequiredConfig?.length || 0) > 0 && <Notice error>该插件还有 {enable.missingRequiredConfig!.length} 项必填配置尚未填写，请先完成配置再启用。<button type="button" onClick={() => { const target = enable; setEnable(null); setConfigTarget(target); }}>去配置</button></Notice>}
    <ul>{enable.manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul>
    <div className="form-actions"><button type="button" onClick={() => setEnable(null)}>取消</button><button className="primary" disabled={busy || (enable.missingRequiredConfig?.length || 0) > 0}>信任并启用</button></div>
  </form></Modal>}
    {configTarget && <PluginConfigModal client={client} pluginId={configTarget.id} pluginName={configTarget.manifest.name}
      onClose={() => setConfigTarget(null)}
      onSaved={() => { setConfigTarget(null); setFailed(false); setMessage('插件配置已保存。'); reload(); }} />}
    {upgradeTarget && <Modal title={'原地更新 · ' + upgradeTarget.local.manifest.name} onClose={() => setUpgradeTarget(null)}>
      <form className="form-stack" onSubmit={e => {
        e.preventDefault();
        if (!catalog.data) return;
        void run({
          action: 'plugin.upgrade',
          id: upgradeTarget.local.id,
          revision: catalog.data.revision,
          generation: upgradeTarget.local.generation,
          confirmed: true,
        });
        setUpgradeTarget(null);
      }}>
        <p>将 <strong>{upgradeTarget.local.manifest.name}</strong> 从 <code>v{upgradeTarget.local.manifest.version}</code> 更新到 <code>v{upgradeTarget.target.version}</code>。</p>
        <p className="muted">更新前会排空在途调用并备份旧包，保留插件数据与已加密保存的凭据；如新版本变更了权限、配置项、Skill 或工具说明，更新后将停留在停用状态等待你重新确认。</p>
        <h3>新版本声明的权限与用途</h3>
        {upgradeTarget.target.permissions.length ? <ul>{upgradeTarget.target.permissions.map(p => <li key={p}>{p}</li>)}</ul> : <p className="muted">未声明额外用途</p>}
        <div className="form-actions"><button type="button" onClick={() => setUpgradeTarget(null)}>取消</button><button className="primary" disabled={busy}>确认并更新</button></div>
      </form>
    </Modal>}
    {sourceOpen && <Modal title="插件源" onClose={() => setSourceOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'market.source', path: source, revision: catalog.data!.revision }); setSourceOpen(false); }}><p>添加提供 PersonAI 插件目录的 HTTPS 地址，保存后点击“刷新目录”。留空使用内置目录。</p><label>目录地址<input type="url" value={source} onChange={e => setSource(e.target.value)} placeholder="https://your-host/plugins.json" /></label><p className="muted">MaiBot、Nekro Agent 的插件协议不同，原始目录不能直接安装。目录规范见项目 docs/plugins.md。</p><div className="form-actions"><button type="button" onClick={() => setSourceOpen(false)}>取消</button><button className="primary" disabled={busy}>保存</button></div></form></Modal>}
    {localOpen && <Modal title={localDevLink ? '开发模式链接本地插件' : '安装本地插件'} onClose={() => setLocalOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: localDevLink ? 'plugin.link_dev' : 'plugin.install', path: localPath }); setLocalOpen(false); setTab('installed'); }}><label>{localDevLink ? '插件源码文件夹绝对路径' : '插件文件夹或 ZIP 绝对路径'}<input required value={localPath} onChange={e => setLocalPath(e.target.value)} placeholder="E:\workspace\my-plugin" /></label><label className="check"><input type="checkbox" checked={localDevLink} onChange={e => setLocalDevLink(e.target.checked)} /><span>开发模式链接（直接指向本地源码目录，修改后可一键重载；移除链接不会删除源文件夹）</span></label><p className="muted">包根目录需包含 plugin.json（可附带 SKILL.md）。登记完成后默认停用，请切到“已安装”核对并启用。</p><div className="form-actions"><button type="button" onClick={() => setLocalOpen(false)}>取消</button><button className="primary" disabled={busy}>{localDevLink ? '链接' : '安装'}</button></div></form></Modal>}
    {mcpOpen && <Modal title="导入标准 mcpServers JSON" onClose={() => setMcpOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'plugin.import_mcp', text: mcpJson }); setMcpOpen(false); setMcpJson(''); setTab('installed'); }}><p>粘贴标准 <code>mcpServers</code> JSON（兼容 Claude Desktop / Cursor / Cherry Studio / VS Code 格式），支持本地命令型（默认长连接复用）与远程 Streamable HTTP / SSE 服务。</p><label>MCP 配置 JSON<textarea required rows={10} value={mcpJson} onChange={e => setMcpJson(e.target.value)} placeholder={'{\n  "mcpServers": {\n    "demo": {\n      "command": "npx",\n      "args": ["-y", "@modelcontextprotocol/server-memory"]\n    },\n    "remote-docs": {\n      "url": "https://mcp.example.com/mcp"\n    }\n  }\n}'} /></label><p className="muted">导入后默认停用，请切到“已安装”核对命令或地址并确认启用。</p><div className="form-actions"><button type="button" onClick={() => setMcpOpen(false)}>取消</button><button className="primary" disabled={busy}>导入</button></div></form></Modal>}
  </>;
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
      ? <p className="muted">该插件未声明可配置项。</p>
      : <form className="form-stack plugin-config-form" onSubmit={e => { e.preventDefault(); void save(); }}>
        {fields.map(field => {
          const isSecret = field.type === 'secret';
          const stored = isSecret && storedSet.has(field.key);
          const clearing = clearSecrets.includes(field.key);
          const value = draft[field.key];
          const targetHint = field.env ? `环境变量 ${field.env}` : field.header ? `请求头 ${field.header}` : '';
          return <div className="plugin-config-field" key={field.key}>
            {field.type === 'boolean'
              ? <label className="switch">
                <input type="checkbox" checked={!!value} disabled={saving}
                  onChange={e => updateValue(field.key, e.target.checked)} />
                <span>{field.label}</span>
              </label>
              : <label>
                <span className="plugin-config-label">
                  {field.label}
                  {field.required && <em className="plugin-required">必填</em>}
                  {stored && !clearing && <span className="plugin-secret-badge">已加密保存</span>}
                </span>
                {field.type === 'select'
                  ? <select value={String(value ?? '')} disabled={saving} onChange={e => updateValue(field.key, e.target.value)}>
                    {(field.choices || []).map(choice => <option key={choice.id} value={choice.id}>{choice.label}</option>)}
                  </select>
                  : field.type === 'number'
                    ? <input type="number" step="any" required={!!field.required} disabled={saving}
                      value={value === undefined || value === null ? '' : String(value)}
                      onChange={e => updateValue(field.key, e.target.value === '' ? '' : Number(e.target.value))} />
                    : isSecret
                      ? <input type="password" autoComplete="new-password" disabled={saving || clearing}
                        required={!!field.required && !stored}
                        placeholder={clearing ? '保存后将清除已存凭据' : stored ? '已加密保存，留空保持不变' : '输入敏感凭据（本机加密保存）'}
                        value={String(value ?? '')}
                        onChange={e => updateValue(field.key, e.target.value)} />
                      : <input type="text" required={!!field.required} disabled={saving}
                        value={String(value ?? '')}
                        onChange={e => updateValue(field.key, e.target.value)} />}
              </label>}
            {stored && <label className="check plugin-clear-secret">
              <input type="checkbox" checked={clearing} disabled={saving}
                onChange={e => toggleClearSecret(field.key, e.target.checked)} />
              <span>清除已保存的凭据</span>
            </label>}
            {(field.hint || targetHint) && <small className="muted">
              {field.hint}{field.hint && targetHint ? ' · ' : ''}{targetHint}
            </small>}
          </div>;
        })}
        <p className="muted">敏感凭据经本机加密存储，绝不明文回传前端；保存后会重置该插件的长连接以应用新配置。</p>
        <div className="form-actions">
          <button type="button" onClick={onClose} disabled={saving}>取消</button>
          <button className="primary" disabled={saving}>{saving ? '保存中…' : '保存配置'}</button>
        </div>
      </form>)}
  </Modal>;
}
