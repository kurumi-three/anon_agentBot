import { BackupRestore } from './BackupRestore';
import { useState, type ReactNode } from 'react';
import type { AdminClient } from './api';
import { ActionStatus, useAdminAction } from './actions';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import './resources.css';
import { serviceErrorText, serviceStateText } from './serviceStatus';

type Project = { id: string; name: string; path: string; is_active: boolean; createdAt: string };
type Pack = { id: string; name: string; description: string; version: string; enabled: boolean; keywords: string[]; directory: string; knowledge_count: number; skill_count: number };
type Listing<T> = { items: T[]; revision: string };
type Service = { state?: string; enabled?: boolean; running?: boolean; paused?: boolean; error?: string | null; lastError?: string | null; exists?: boolean; updated_at?: string | null; consecutiveFailures?: number; retryDelaySeconds?: number; nextRetryAt?: string | null };
type Watcher = { enabled: boolean; config_error?: string | null; effective_watch_dirs?: string[]; interval_seconds?: number; runtime: Service; context: { exists: boolean; error?: string | null; captured_at?: string | null; age_seconds?: number | null; changed_files_count?: number; active_file?: string | null; summary?: string | null } };
/** A plugin's own status card (decision 0017): its words, a link to its page. */
type PluginCard = { owner: string; title: string; page: string; status: Service; statusText: Record<string, string> };
type Diagnostics = { data_dir: string; active_workspace: { configured: boolean; name: string | null; path: string | null; exists: boolean }; code_watcher: Watcher; vision_watcher: Watcher; agentApi: Service & { host: string; port: number; allowLan: boolean }; pluginCards?: PluginCard[]; memory: Service & { accepting: boolean; activeJobs: number; recentFailures: number; lastFailure: string }; optionalPlugins?: OptionalPlugin[] };
type OptionalPlugin = { id: string; name: string; installed: boolean; lifecycle: { state: string; error: string } };

function Heading({ title, description, children }: { title: string; description: string; children?: ReactNode }) {
  return <div className="panel-heading"><div><h1>{title}</h1><p className="muted">{description}</p></div><div className="resource-actions">{children}</div></div>;
}
function Badge({ children, tone = '' }: { children: ReactNode; tone?: string }) { return <span className={'status-badge ' + tone}>{children}</span>; }
function Detail({ label, children }: { label: string; children: ReactNode }) { return <div className="resource-detail"><dt>{label}</dt><dd>{children || '暂无'}</dd></div>; }
function date(value?: string | null) { if (!value) return '暂无记录'; const parsed = new Date(value); return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN'); }

export function ProjectsPage({ client }: { client: AdminClient }) {
  const resource = useResource<Listing<Project>>(client, '/resources/projects');
  const action = useAdminAction(client, 'projects', resource.reload);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const [removing, setRemoving] = useState<Project | null>(null);
  return <>
    <Heading title="项目" description="登记项目目录，选择桌宠当前关注的项目。"><button disabled={action.busy} onClick={resource.reload}>刷新</button><button className="primary" disabled={action.busy || !resource.data} onClick={() => setAdding(true)}>登记项目</button></Heading>
    <ResourceStatus {...resource} /><ActionStatus action={action} />
    {resource.data && <section className="panel" data-resource="projects"><h2>已登记项目 · {resource.data.items.length}</h2>{resource.data.items.length ? resource.data.items.map(item => <article className="resource-row" key={item.id}><div className="resource-main"><h3>{item.name} {item.is_active && <Badge tone="good">当前项目</Badge>}</h3><p className="resource-path">{item.path}</p><small className="muted">登记于 {date(item.createdAt)}</small></div><div className="resource-actions"><button disabled={action.busy || item.is_active} onClick={() => void action.run({ action: 'project.activate', id: item.id, revision: resource.data!.revision }, '切换项目')}>{item.is_active ? '正在关注' : '设为当前项目'}</button><button className="danger" disabled={action.busy} onClick={() => setRemoving(item)}>移除登记</button></div></article>) : <Empty>还没有项目。登记目录后，桌宠可跟随项目切换工作上下文。</Empty>}</section>}
    {adding && <Modal title="登记项目" onClose={() => setAdding(false)}><form className="form-stack" onSubmit={async e => { e.preventDefault(); if (await action.run({ action: 'project.add', path: path.trim(), name: name.trim(), revision: resource.data!.revision }, '登记项目')) { setAdding(false); setName(''); setPath(''); } }}><label>项目名称（可选）<input value={name} maxLength={200} onChange={e => setName(e.target.value)} placeholder="留空使用文件夹名称" /></label><label>项目目录<input required value={path} maxLength={4000} onChange={e => setPath(e.target.value)} placeholder="例如 E:\MyProject" /></label><p className="muted">填写本机已有的文件夹。用于编码委托时，请选择 Git 仓库根目录。</p><ActionStatus action={action} /><div className="form-actions"><button type="button" onClick={() => setAdding(false)}>取消</button><button className="primary" disabled={action.busy || !path.trim()}>登记</button></div></form></Modal>}
    {removing && <Modal title="移除项目登记" onClose={() => setRemoving(null)}><p>移除“{removing.name}”的登记？项目文件会保留。</p>{removing.is_active && <p className="muted">当前项目将自动切换到剩余列表的第一个项目。</p>}<div className="form-actions"><button onClick={() => setRemoving(null)}>取消</button><button className="danger" disabled={action.busy} onClick={async () => { if (await action.run({ action: 'project.remove', id: removing.id, revision: resource.data!.revision }, '移除登记')) setRemoving(null); }}>移除登记</button></div><ActionStatus action={action} /></Modal>}
  </>;
}

export function PacksPage({ client }: { client: AdminClient }) {
  const resource = useResource<Listing<Pack>>(client, '/resources/packs');
  const action = useAdminAction(client, 'packs', resource.reload);
  const [query, setQuery] = useState('');
  const items = resource.data?.items.filter(item => [item.name, item.description, ...item.keywords].join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())) || [];
  return <>
    <Heading title="知识包" description="通过声明式知识包提供领域参考资料和工作步骤，与聊天中自动形成的记忆分别管理。"><button disabled={action.busy} onClick={resource.reload}>刷新</button></Heading>
    <ResourceStatus {...resource} /><ActionStatus action={action} />
    <div className="toolbar"><input aria-label="搜索知识包" placeholder="搜索名称、用途或关键词" value={query} onChange={e => setQuery(e.target.value)} /></div>
    {resource.data && <section className="panel" data-resource="packs"><h2>本地知识包 · {resource.data.items.length}</h2>{items.length ? items.map(item => <article className="resource-row" key={item.directory}><div className="resource-main"><h3>{item.name} <Badge tone={item.enabled ? 'good' : ''}>{item.enabled ? '已启用' : '已停用'}</Badge></h3><p>{item.description || '暂无用途说明'}</p><p className="muted">版本 {item.version || '未标注'} · {item.knowledge_count} 份资料 · {item.skill_count} 个工作步骤</p><div className="resource-tags">{item.keywords.map(keyword => <span key={keyword}>{keyword}</span>)}</div><details className="resource-extra"><summary>存放目录</summary><p className="resource-path">{item.directory}</p></details></div><button disabled={action.busy} className={item.enabled ? '' : 'primary'} onClick={() => void action.run({ action: 'pack.toggle', id: item.id, enabled: !item.enabled, revision: resource.data!.revision }, item.enabled ? '停用知识包' : '启用知识包')}>{item.enabled ? '停用' : '启用'}</button></article>) : <Empty>{query ? '没有匹配的知识包。' : '还没有本地知识包。放入数据目录的 packs 文件夹后刷新即可显示。'}</Empty>}</section>}
  </>;
}

export function BackupPage({ client }: { client: AdminClient }) {
  const [downloading, setDownloading] = useState(false);
  const [message, setMessage] = useState('');
  const [failed, setFailed] = useState(false);
  const backup = async () => {
    setDownloading(true); setMessage(''); setFailed(false);
    try {
      const blob = await client.download('/backup');
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a'); link.href = url; link.download = 'personai-backup.zip';
      document.body.appendChild(link); link.click(); link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      setMessage('备份已生成，请在保存对话框中选择位置。');
    } catch (error) { setFailed(true); setMessage(error instanceof Error ? error.message : '下载备份失败'); }
    finally { setDownloading(false); }
  };
  return <>
    <Heading title="备份" description="手动导出配置、记忆和运行记录。" />
    {message && <Notice error={failed}>{message}</Notice>}
    <section className="panel" data-resource="backup"><h2>下载备份</h2><p>默认跳过本地模型、日志和语音缓存，备份包含模型凭据，请妥善保存。</p><button className="primary" disabled={downloading} onClick={() => void backup()}>{downloading ? '正在生成备份…' : '下载备份'}</button></section>
    <BackupRestore client={client} />
  </>;
}

function ServiceBadge({ service, enabled }: { service: Service; enabled?: boolean }) {
  if (service.state === 'disabled' || enabled === false) return <Badge>未启用</Badge>;
  if (service.error || service.lastError || service.state === 'failed') return <Badge tone="bad">需要检查</Badge>;
  if (service.paused) return <Badge>已暂停</Badge>;
  const label = ({ starting: '启动中', connecting: '连接中', reconnecting: '重连中', stopped: '已停止', stopping: '停止中', running: '运行中', connected: '已连接' } as Record<string, string>)[service.state || ''];
  return <Badge tone={service.running ? 'good' : ''}>{label || (service.running ? '运行中' : service.exists === false ? '暂无运行记录' : '未运行')}</Badge>;
}
function ServiceError({ message, own }: { message?: string | null; own?: Record<string, string> }) { return message ? <Notice error>{serviceErrorText(message, own)}</Notice> : null; }
function WatcherCard({ title, watcher }: { title: string; watcher: Watcher }) {
  const runtime = watcher.runtime;
  const error = watcher.config_error || runtime.error || runtime.lastError || watcher.context.error;
  return <section className="panel"><div className="panel-heading"><h2>{title}</h2><ServiceBadge service={{ ...runtime, error }} enabled={watcher.enabled} /></div><ServiceError message={error} /><dl className="resource-details"><Detail label="最近更新">{date(runtime.updated_at)}</Detail><Detail label="最近摘要">{watcher.context.exists ? date(watcher.context.captured_at) : '尚未生成'}</Detail>{watcher.interval_seconds != null && <Detail label="检查间隔">{watcher.interval_seconds} 秒</Detail>}{watcher.context.changed_files_count != null && <Detail label="最近变更文件">{watcher.context.changed_files_count} 个</Detail>}{!!runtime.consecutiveFailures && <Detail label="连续失败">{runtime.consecutiveFailures} 次</Detail>}{runtime.nextRetryAt && <Detail label="下次重试">{date(runtime.nextRetryAt)}</Detail>}{!!runtime.retryDelaySeconds && <Detail label="重试等待">{runtime.retryDelaySeconds} 秒</Detail>}</dl>{watcher.effective_watch_dirs && <details className="resource-extra"><summary>监听目录</summary>{watcher.effective_watch_dirs.map(path => <p key={path} className="resource-path">{path}</p>)}</details>}{watcher.context.summary && <details className="resource-extra"><summary>最近屏幕摘要</summary><p className="resource-text">{watcher.context.summary}</p></details>}</section>;
}
export function DiagnosticsPage({ client }: { client: AdminClient }) {
  const resource = useResource<Diagnostics>(client, '/resources/diagnostics');
  const data = resource.data;
  return <><Heading title="服务状态" description="查看后台服务是否正常，定位配置错误、连接问题和重试情况。"><button onClick={resource.reload}>刷新状态</button></Heading><ResourceStatus {...resource} />{data && <div data-resource="diagnostics"><div className="two-columns"><section className="panel"><div className="panel-heading"><h2>本机管理服务</h2><ServiceBadge service={data.agentApi} /></div><ServiceError message={data.agentApi.error} /><dl className="resource-details"><Detail label="访问地址">{data.agentApi.host}:{data.agentApi.port}</Detail><Detail label="局域网访问">{data.agentApi.allowLan ? '允许' : '未开放'}</Detail></dl></section>{(data.pluginCards || []).map(card => <section key={card.owner} className="panel" data-plugin-card={card.owner}><div className="panel-heading"><h2>{card.title}</h2><ServiceBadge service={card.status} /></div><ServiceError message={card.status.error} own={card.statusText} /><p className="muted">详细活动可在“日志”中查看。</p><div className="row-actions"><button type="button" onClick={() => window.dispatchEvent(new CustomEvent('personai:admin-navigate', { detail: card.page }))}>打开设置</button></div></section>)}<section className="panel"><div className="panel-heading"><h2>记忆服务</h2><ServiceBadge service={data.memory} /></div><ServiceError message={data.memory.error} /><dl className="resource-details"><Detail label="接收新任务">{data.memory.accepting ? '是' : '否'}</Detail><Detail label="进行中的任务">{String(data.memory.activeJobs)}</Detail><Detail label="最近失败">{data.memory.recentFailures ? `${data.memory.recentFailures} 次（${data.memory.lastFailure}）` : '无'}</Detail></dl></section>{data.optionalPlugins && <section className="panel"><h2>可选插件</h2><dl className="resource-details">{data.optionalPlugins.map(plugin => <Detail key={plugin.id} label={plugin.name}>{!plugin.installed ? '未安装' : serviceStateText(plugin.lifecycle.state) || plugin.lifecycle.state}{plugin.lifecycle.error ? '（' + plugin.lifecycle.error + '）' : ''}</Detail>)}</dl><p className="muted">内置功能之外可单独安装、卸载的官方插件，在“插件市场”管理；各自的开关在插件声明的设置位置。</p></section>}<WatcherCard title="项目文件监听" watcher={data.code_watcher} /><WatcherCard title="屏幕感知" watcher={data.vision_watcher} /></div><section className="panel"><h2>当前项目</h2>{data.active_workspace.configured ? <><h3>{data.active_workspace.name} <Badge tone={data.active_workspace.exists ? 'good' : 'bad'}>{data.active_workspace.exists ? '目录可用' : '目录不存在'}</Badge></h3><p className="resource-path">{data.active_workspace.path}</p></> : <p className="muted">尚未登记项目，可在“工作区 → 项目”中添加。</p>}<details className="resource-extra"><summary>数据保存位置</summary><p className="resource-path">{data.data_dir}</p></details></section></div>}</>;
}
