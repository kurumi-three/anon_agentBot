import { BackupRestore } from './BackupRestore';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { HealthIncidents, type HealthSnapshot } from './HealthIncidents';
import type { AdminClient } from './api';
import { ActionStatus, useAdminAction } from './actions';
import { Empty, Notice, ResourceStatus, useResource } from './common';
import './resources.css';
import { serviceErrorText, serviceStateText } from './serviceStatus';

type Pack = { id: string; name: string; description: string; version: string; enabled: boolean; keywords: string[]; directory: string; knowledge_count: number; skill_count: number };
type SkillItem = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  directory: string;
  path: string;
  body: string;
  reference_count: number;
  script_count: number;
};
type SkillListing = { items: SkillItem[]; skillsDir?: string; revision: string };
type Listing<T> = { items: T[]; revision: string };
type Service = { state?: string; enabled?: boolean; running?: boolean; paused?: boolean; error?: string | null; lastError?: string | null; exists?: boolean; updated_at?: string | null; consecutiveFailures?: number; retryDelaySeconds?: number; nextRetryAt?: string | null };
type Watcher = { enabled: boolean; config_error?: string | null; effective_watch_dirs?: string[]; interval_seconds?: number; runtime: Service; context: { exists: boolean; error?: string | null; captured_at?: string | null; age_seconds?: number | null; changed_files_count?: number; active_file?: string | null; summary?: string | null } };
/** A plugin's own status card (decision 0017): its words, a link to its page. */
type PluginCard = { owner: string; title: string; page: string; status: Service; statusText: Record<string, string> };
type Diagnostics = { data_dir: string; active_workspace: { configured: boolean; name: string | null; path: string | null; exists: boolean }; code_watcher: Watcher; vision_watcher: Watcher; agentApi: Service & { host: string; port: number; allowLan: boolean }; pluginCards?: PluginCard[]; health?: HealthSnapshot; memory: Service & { accepting: boolean; activeJobs: number; recentFailures: number; lastFailure: string }; optionalPlugins?: OptionalPlugin[] };
type OptionalPlugin = { id: string; name: string; installed: boolean; lifecycle: { state: string; error: string } };

function Heading({ title, description, children }: { title: string; description: string; children?: ReactNode }) {
  return <div className="panel-heading"><div><h1>{title}</h1><p className="muted">{description}</p></div><div className="resource-actions">{children}</div></div>;
}
function Badge({ children, tone = '' }: { children: ReactNode; tone?: string }) { return <span className={'status-badge ' + tone}>{children}</span>; }
function Detail({ label, children }: { label: string; children: ReactNode }) { return <div className="resource-detail"><dt>{label}</dt><dd>{children || '暂无'}</dd></div>; }
function date(value?: string | null) { if (!value) return '暂无记录'; const parsed = new Date(value); return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN'); }

export function SkillsPage({ client }: { client: AdminClient }) {
  const resource = useResource<SkillListing>(client, '/resources/skills');
  const action = useAdminAction(client, 'skills', resource.reload);
  const [query, setQuery] = useState('');
  const [folderPath, setFolderPath] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<{ text: string; error?: boolean } | null>(null);
  const [editor, setEditor] = useState<{ id: string; description: string; body: string; isEdit?: boolean } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const items =
    resource.data?.items.filter(item =>
      `${item.id} ${item.name} ${item.description}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
    ) || [];

  const handleUploadZip = async (file: File | undefined) => {
    if (!file || uploading) return;
    setUploading(true);
    setUploadNotice(null);
    try {
      const res = await client.upload<{ message?: string }>('/skills/import', file);
      setUploadNotice({ text: res.message || '技能压缩包已导入。' });
      resource.reload();
    } catch (error) {
      setUploadNotice({
        text: error instanceof Error ? error.message : '导入技能压缩包失败',
        error: true,
      });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleImportFolder = async () => {
    const clean = folderPath.trim();
    if (!clean || action.busy) return;
    setUploadNotice(null);
    await action.run(
      { action: 'skill.import_folder', path: clean, revision: resource.data?.revision || '' },
      '从文件夹导入技能',
    );
    setFolderPath('');
  };

  const handleSaveEditor = async () => {
    if (!editor || action.busy) return;
    setUploadNotice(null);
    const ok = await action.run(
      {
        action: 'skill.save',
        id: editor.id.trim(),
        name: editor.id.trim(),
        description: editor.description.trim(),
        text: editor.body,
        revision: resource.data?.revision || '',
      },
      editor.isEdit ? '更新技能' : '创建技能',
    );
    if (ok !== false) setEditor(null);
  };

  const busy = action.busy || uploading;

  return (
    <>
      <Heading
        title="技能 (Skills)"
        description="兼容 Claude Code、Codex 与 DeepSeek Harness 的标准 SKILL.md 技能体系（含对话中 learn_skill 自学沉淀的技能）：对话时只按相关度注入一行简短描述，模型按需通过 read_file 读取完整步骤；静态背景资料与项目精读笔记请放在 knowledge/ 目录。"
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".zip,application/zip"
          hidden
          onChange={e => void handleUploadZip(e.target.files?.[0])}
        />
        <button type="button" disabled={busy} onClick={() => fileInputRef.current?.click()}>
          {uploading ? '导入中…' : '导入 ZIP 技能包'}
        </button>
        <button
          type="button"
          className="primary"
          disabled={busy}
          onClick={() =>
            setEditor({
              id: '',
              description: '',
              body: '## 适用场景\n\n说明何时使用该技能。\n\n## 执行步骤\n\n1. 第一步…\n2. 第二步…\n',
              isEdit: false,
            })
          }
        >
          新建 SKILL.md
        </button>
        <button type="button" disabled={busy} onClick={resource.reload}>
          刷新
        </button>
      </Heading>

      <ResourceStatus {...resource} />
      <ActionStatus action={action} />
      {uploadNotice && <Notice error={uploadNotice.error}>{uploadNotice.text}</Notice>}

      {editor && (
        <section className="panel skill-editor-panel" aria-label={editor.isEdit ? '编辑技能' : '新建技能'}>
          <div className="panel-heading">
            <h2>{editor.isEdit ? `编辑技能：${editor.id}` : '新建标准 SKILL.md 技能'}</h2>
            <button type="button" disabled={busy} onClick={() => setEditor(null)}>
              关闭
            </button>
          </div>
          <div className="skill-editor-grid">
            <label>
              <span>技能标识（英文/数字/连字符）</span>
              <input
                type="text"
                value={editor.id}
                disabled={busy || Boolean(editor.isEdit)}
                placeholder="例如：code-review 或 api-doc-writer"
                onChange={e => setEditor({ ...editor, id: e.target.value })}
              />
            </label>
            <label>
              <span>触发描述（description · 决定模型何时启用本技能）</span>
              <input
                type="text"
                value={editor.description}
                disabled={busy}
                maxLength={500}
                placeholder="例如：审查代码改动并输出潜在缺陷清单。当用户要求 Code Review 或检查 PR 时使用。"
                onChange={e => setEditor({ ...editor, description: e.target.value })}
              />
            </label>
          </div>
          <label className="skill-editor-body">
            <span>SKILL.md 正文指令（Markdown，模型命中后按需 read_file 读取）</span>
            <textarea
              rows={8}
              value={editor.body}
              disabled={busy}
              onChange={e => setEditor({ ...editor, body: e.target.value })}
            />
          </label>
          <div className="skill-editor-actions">
            <button type="button" disabled={busy} onClick={() => setEditor(null)}>
              取消
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy || !editor.id.trim() || !editor.description.trim()}
              onClick={() => void handleSaveEditor()}
            >
              保存技能
            </button>
          </div>
        </section>
      )}

      <div className="toolbar skill-toolbar">
        <input
          aria-label="搜索技能"
          placeholder="搜索技能名称或触发描述…"
          value={query}
          onChange={e => setQuery(e.target.value)}
        />
        <div className="skill-folder-import">
          <input
            aria-label="本地技能目录路径"
            placeholder="粘贴含 SKILL.md 的本地目录路径直接导入…"
            value={folderPath}
            disabled={busy}
            onChange={e => setFolderPath(e.target.value)}
          />
          <button type="button" disabled={busy || !folderPath.trim()} onClick={() => void handleImportFolder()}>
            目录导入
          </button>
        </div>
      </div>

      {resource.data && (
        <section className="panel" data-resource="skills">
          <h2>已安装技能 · {resource.data.items.length}</h2>
          {items.length ? (
            items.map(item => (
              <article className="resource-row" key={item.id}>
                <div className="resource-main">
                  <h3>
                    {item.name}{' '}
                    {item.id !== item.name && <code className="skill-id-code">{item.id}</code>}{' '}
                    <Badge tone={item.enabled ? 'good' : ''}>{item.enabled ? '已启用' : '已停用'}</Badge>
                  </h3>
                  <p>{item.description}</p>
                  <p className="muted">
                    标准 SKILL.md
                    {item.reference_count > 0 ? ` · ${item.reference_count} 份参考资料` : ''}
                    {item.script_count > 0 ? ` · ${item.script_count} 个脚本` : ''}
                  </p>
                  <details className="resource-extra">
                    <summary>查看指令预览与路径</summary>
                    <p className="resource-path">{item.path}</p>
                    {item.body && <pre className="skill-body-preview">{item.body.slice(0, 800)}{item.body.length > 800 ? '\n…' : ''}</pre>}
                  </details>
                </div>
                <div className="resource-actions">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      setEditor({
                        id: item.id,
                        description: item.description,
                        body: item.body,
                        isEdit: true,
                      })
                    }
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    className={item.enabled ? '' : 'primary'}
                    onClick={() =>
                      void action.run(
                        {
                          action: 'skill.toggle',
                          id: item.id,
                          enabled: !item.enabled,
                          revision: resource.data!.revision,
                        },
                        item.enabled ? '停用技能' : '启用技能',
                      )
                    }
                  >
                    {item.enabled ? '停用' : '启用'}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void action.run(
                        {
                          action: 'skill.delete',
                          id: item.id,
                          revision: resource.data!.revision,
                        },
                        '删除技能',
                      )
                    }
                  >
                    删除
                  </button>
                </div>
              </article>
            ))
          ) : (
            <Empty>
              {query
                ? '没有匹配的技能。'
                : '还没有安装任何 SKILL.md 技能。可点击右上角「导入 ZIP 技能包」「新建 SKILL.md」，或将开源技能目录放入下方文件夹。'}
            </Empty>
          )}
          {resource.data.skillsDir && (
            <p className="muted skill-dir-foot">
              技能存放目录：<code className="resource-path">{resource.data.skillsDir}</code>
            </p>
          )}
        </section>
      )}
    </>
  );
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
  const [exporting, setExporting] = useState(false);
  const [exportMsg, setExportMsg] = useState('');
  const [exportErr, setExportErr] = useState(false);
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden && document.documentElement.dataset.settingsVisible !== 'false') resource.reload();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [resource.reload]);
  const exportBundle = async () => {
    if (exporting) return;
    setExporting(true); setExportMsg(''); setExportErr(false);
    try {
      const blob = await client.download('/diagnostics/bundle');
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'personai-diagnostics.zip';
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      setExportMsg('脱敏诊断包已导出（不含 API 密钥、聊天记录与记忆库），可直接附在反馈或 Issue 中。');
    } catch (error) {
      setExportErr(true);
      setExportMsg(error instanceof Error ? error.message : '导出诊断包失败');
    } finally {
      setExporting(false);
    }
  };
  const data = resource.data;
  return <><Heading title="服务状态" description="查看后台服务是否正常，定位配置错误、连接问题和重试情况。"><div className="row-actions"><button type="button" disabled={exporting} onClick={() => void exportBundle()}>{exporting ? '正在打包…' : '导出脱敏诊断包'}</button><button onClick={resource.reload}>刷新状态</button></div></Heading>{exportMsg && <Notice error={exportErr}>{exportMsg}</Notice>}<ResourceStatus {...resource} loading={resource.loading && !data} />{data && <div data-resource="diagnostics"><HealthIncidents health={data.health} /><div className="two-columns"><section className="panel"><div className="panel-heading"><h2>本机管理服务</h2><ServiceBadge service={data.agentApi} /></div><ServiceError message={data.agentApi.error} /><dl className="resource-details"><Detail label="访问地址">{data.agentApi.host}:{data.agentApi.port}</Detail><Detail label="局域网访问">{data.agentApi.allowLan ? '允许' : '未开放'}</Detail></dl></section>{(data.pluginCards || []).map(card => <section key={card.owner} className="panel" data-plugin-card={card.owner}><div className="panel-heading"><h2>{card.title}</h2><ServiceBadge service={card.status} /></div><ServiceError message={card.status.error} own={card.statusText} /><p className="muted">详细活动可在“日志”中查看。</p><div className="row-actions"><button type="button" onClick={() => window.dispatchEvent(new CustomEvent('personai:admin-navigate', { detail: card.page }))}>打开设置</button></div></section>)}<section className="panel"><div className="panel-heading"><h2>记忆服务</h2><ServiceBadge service={data.memory} /></div><ServiceError message={data.memory.error} /><dl className="resource-details"><Detail label="接收新任务">{data.memory.accepting ? '是' : '否'}</Detail><Detail label="进行中的任务">{String(data.memory.activeJobs)}</Detail><Detail label="最近失败">{data.memory.recentFailures ? `${data.memory.recentFailures} 次（${data.memory.lastFailure}）` : '无'}</Detail></dl></section>{data.optionalPlugins && <section className="panel"><h2>可选插件</h2><dl className="resource-details">{data.optionalPlugins.map(plugin => <Detail key={plugin.id} label={plugin.name}>{!plugin.installed ? '未安装' : serviceStateText(plugin.lifecycle.state) || plugin.lifecycle.state}{plugin.lifecycle.error ? '（' + plugin.lifecycle.error + '）' : ''}</Detail>)}</dl><p className="muted">内置功能之外可单独安装、卸载的官方扩展，在“插件 → 插件与 MCP”管理；各自的开关在插件声明的设置位置。</p></section>}<WatcherCard title="项目文件监听" watcher={data.code_watcher} /><WatcherCard title="屏幕感知" watcher={data.vision_watcher} /></div><section className="panel"><h2>当前项目</h2>{data.active_workspace.configured ? <><h3>{data.active_workspace.name} <Badge tone={data.active_workspace.exists ? 'good' : 'bad'}>{data.active_workspace.exists ? '目录可用' : '目录不存在'}</Badge></h3><p className="resource-path">{data.active_workspace.path}</p></> : <p className="muted">尚未选择项目目录，可在聊天框左下角的工作空间浮层中添加或切换。</p>}<details className="resource-extra"><summary>数据保存位置</summary><p className="resource-path">{data.data_dir}</p></details></section></div>}</>;
}
