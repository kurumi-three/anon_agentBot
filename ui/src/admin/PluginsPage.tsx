import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import './plugins.css';
import { OfficialPlugins } from './OfficialPlugins';

type Manifest = { id: string; name: string; version: string; description: string; permissions: string[]; runtime: { kind: string; command?: string; args?: string[]; env?: Record<string, string>; entry?: string; keepAlive?: boolean; url?: string; transport?: string; headers?: Record<string, string> } };
type CatalogItem = Manifest & { author: string; category: string; format: string; compatible: boolean; builtin: boolean; homepage: string; sha256: string };
type Catalog = { items: CatalogItem[]; revision: string; source: string; updatedAt: number | null };
type Installed = { id: string; manifest: Manifest; enabled: boolean; digest: string; error: string; busy: boolean; connected?: boolean; python: string; tools: { name: string; description: string }[] };
type Isolation = { mode: 'sandboxed' | 'trusted'; runtime: string; available: boolean; reason: string; bundledRuntime?: string };
type Job = { id?: string; state: string; error?: string; result?: { message?: string } };
const JOB_KEY = 'personai-plugin-job';

export function PluginsPage({ client }: { client: AdminClient }) {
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
  const [sourceOpen, setSourceOpen] = useState(false);
  const [source, setSource] = useState('');
  const [localOpen, setLocalOpen] = useState(false);
  const [localPath, setLocalPath] = useState('');
  const [mcpOpen, setMcpOpen] = useState(false);
  const [mcpJson, setMcpJson] = useState('');
  const [jobId, setJobId] = useState(() => sessionStorage.getItem(JOB_KEY) || '');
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
        else finish(job.state === 'completed' ? job.result?.message || '操作已完成' : job.error || '操作已取消', job.state !== 'completed');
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
    } catch (error) { setFailed(true); setMessage(error instanceof Error ? error.message : '操作失败'); }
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
    <OfficialPlugins client={client} />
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
      return <article className="panel plugin-card" key={row.id}><div className="plugin-card-title"><span className="plugin-icon">{row.name.slice(0, 1)}</span><div><h2>{row.name}</h2><small className="muted">{row.author} · v{row.version}</small></div></div><p>{row.description}</p><div className="plugin-tags"><span>{row.category}</span><span>{row.builtin ? '随程序提供' : '自定义源'}</span>{!row.compatible && <span>协议不兼容</span>}{local && <span>{local.enabled ? '已启用' : '已安装'}</span>}</div>{local && local.manifest.version !== row.version && <p className="muted">已装 v{local.manifest.version}；更换版本请先卸载，插件数据会保留。</p>}<div className="form-actions"><button onClick={() => setDetail(row)}>详情</button><button className="primary" disabled={busy || !!local || !row.compatible || !installed.data} onClick={() => void run({ action: 'market.install', id: row.id, revision: catalog.data!.revision })}>{local ? '已安装' : '安装'}</button></div></article>;
    })}{!items.length && !catalog.loading && <Empty>没有匹配的插件。可调整搜索条件或配置插件源。</Empty>}</div> : <div className="plugin-grid">{installedItems.map(row => <article className="panel plugin-card" key={row.id}><div className="plugin-card-title"><span className="plugin-icon">{row.manifest.name.slice(0, 1)}</span><div><h2>{row.manifest.name}</h2><small className="muted">v{row.manifest.version} · {row.enabled ? '已启用' : '已停用'}</small></div></div><p>{row.manifest.description}</p><p className="muted">{row.tools.length} 个已发现工具{row.busy ? ' · 运行中' : ''}</p>{row.error && <Notice error>{row.error}</Notice>}<div className="form-actions"><button onClick={() => setDetail(row)}>详情</button>{row.enabled ? <button disabled={busy} onClick={() => void run({ action: 'plugin.disable', id: row.id })}>停用</button> : <button className="primary" disabled={busy || row.busy} onClick={() => { setPython(row.python || installed.data?.defaultPython || ''); setEnable(row); }}>启用</button>}<button className="danger" disabled={busy || row.busy} onClick={() => { if (window.confirm('卸载“' + row.manifest.name + '”？插件文件将移除，插件数据保留。')) void run({ action: 'plugin.uninstall', id: row.id, confirmed: true }); }}>卸载</button></div></article>)}{!installedItems.length && !installed.loading && <Empty>尚无匹配的已安装插件。去“发现插件”安装，或选择本地插件包。</Empty>}</div>}
    {detail && manifest && <Modal title={manifest.name} onClose={() => setDetail(null)}><div className="form-stack"><p>{manifest.description}</p><p className="muted">{manifest.id} · v{manifest.version}</p><h3>声明的权限与用途</h3>{manifest.permissions.length ? <ul>{manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul> : <p>未声明额外用途</p>}{'manifest' in detail ? <><h3>提供的工具</h3>{detail.tools.length ? detail.tools.map(tool => <p key={tool.name}><strong>{tool.name}</strong> · {tool.description}</p>) : <p className="muted">启用时读取工具列表</p>}<label>安装内容校验值<input readOnly value={detail.digest} /></label></> : <><p>兼容性：{detail.compatible ? 'PersonAI Python MCP 插件' : '此协议暂不支持安装'}</p>{detail.homepage && <label>项目地址<input readOnly value={detail.homepage} /></label>}<label>内容校验值<input readOnly value={detail.sha256} /></label></>}</div></Modal>}
    {enable && <Modal title={'启用 ' + enable.manifest.name} onClose={() => setEnable(null)}><form className="form-stack" onSubmit={e => { e.preventDefault(); const kind = enable.manifest.runtime?.kind; void run({ action: 'plugin.enable', id: enable.id, python: kind === 'command-stdio' || kind === 'http' || sandboxed ? '' : python, digest: enable.digest, confirmed: true }); setEnable(null); }}>
    {enable.manifest.runtime?.kind === 'http'
      ? <>
        <p>启用会连接远程 MCP 服务（{enable.manifest.runtime.transport || 'streamable-http'}）：<code>{enable.manifest.runtime.url}</code></p>
        {enable.manifest.runtime.headers && Object.keys(enable.manifest.runtime.headers).length > 0 && <p className="muted">附带请求头：{Object.keys(enable.manifest.runtime.headers).join(', ')}（值已隐藏）</p>}
        <p className="muted">远程工具调用会将参数发送到目标地址，且每次调用仍需人工确认。请确认你信任该服务端点。</p>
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
    <ul>{enable.manifest.permissions.map(p => <li key={p}>{p}</li>)}</ul>
    <div className="form-actions"><button type="button" onClick={() => setEnable(null)}>取消</button><button className="primary" disabled={busy}>信任并启用</button></div>
  </form></Modal>}
    {sourceOpen && <Modal title="插件源" onClose={() => setSourceOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'market.source', path: source, revision: catalog.data!.revision }); setSourceOpen(false); }}><p>添加提供 PersonAI 插件目录的 HTTPS 地址，保存后点击“刷新目录”。留空使用内置目录。</p><label>目录地址<input type="url" value={source} onChange={e => setSource(e.target.value)} placeholder="https://your-host/plugins.json" /></label><p className="muted">MaiBot、Nekro Agent 的插件协议不同，原始目录不能直接安装。目录规范见项目 docs/plugins.md。</p><div className="form-actions"><button type="button" onClick={() => setSourceOpen(false)}>取消</button><button className="primary" disabled={busy}>保存</button></div></form></Modal>}
    {localOpen && <Modal title="安装本地插件" onClose={() => setLocalOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'plugin.install', path: localPath }); setLocalOpen(false); }}><label>插件文件夹或 ZIP 绝对路径<input required value={localPath} onChange={e => setLocalPath(e.target.value)} /></label><p className="muted">包根目录需包含 plugin.json。安装完成后默认停用。</p><div className="form-actions"><button type="button" onClick={() => setLocalOpen(false)}>取消</button><button className="primary" disabled={busy}>安装</button></div></form></Modal>}
    {mcpOpen && <Modal title="导入标准 mcpServers JSON" onClose={() => setMcpOpen(false)}><form className="form-stack" onSubmit={e => { e.preventDefault(); void run({ action: 'plugin.import_mcp', text: mcpJson }); setMcpOpen(false); setMcpJson(''); setTab('installed'); }}><p>粘贴标准 <code>mcpServers</code> JSON（兼容 Claude Desktop / Cursor / Cherry Studio / VS Code 格式），支持本地命令型（默认长连接复用）与远程 Streamable HTTP / SSE 服务。</p><label>MCP 配置 JSON<textarea required rows={10} value={mcpJson} onChange={e => setMcpJson(e.target.value)} placeholder={'{\n  "mcpServers": {\n    "demo": {\n      "command": "npx",\n      "args": ["-y", "@modelcontextprotocol/server-memory"]\n    },\n    "remote-docs": {\n      "url": "https://mcp.example.com/mcp"\n    }\n  }\n}'} /></label><p className="muted">导入后默认停用，请切到“已安装”核对命令或地址并确认启用。</p><div className="form-actions"><button type="button" onClick={() => setMcpOpen(false)}>取消</button><button className="primary" disabled={busy}>导入</button></div></form></Modal>}
  </>;
}
