import { useState } from 'react';
import Markdown from 'react-markdown';
import { MemoryRecall, MemorySource } from './MemoryRecall';
import type {
  AdminClient,
  MarkdownMemoryDoc,
  MemoryPage as PageData,
  MemoryRow,
  WorkspaceInstructionsSnapshot,
} from './api';
import { Empty, Modal, Notice, Pager, ResourceStatus, useResource, useToast, number } from './common';
import { confirmAction } from '../components/ConfirmDialog';

const SCOPE_LABELS: Record<string, string> = {
  global: '全局',
  workspace: '项目',
  local: '本地覆盖',
};

export function MarkdownMemoryPage({ client, onNavigate }: { client: AdminClient; onNavigate: (page: string) => void }) {
  const docResource = useResource<MarkdownMemoryDoc>(client, '/memories/markdown');
  const [draft, setDraft] = useState('');
  const [editRevision, setEditRevision] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState('');
  const { toast, show } = useToast();

  const doc = docResource.data;
  const editing = editRevision !== null;
  const dirty = editing && draft !== doc?.content;
  const startEditing = () => {
    if (!doc) return;
    setDraft(doc.content);
    setEditRevision(doc.revision);
  };

  const save = async () => {
    if (!doc || editRevision === null || saving) return;
    setSaving(true); setError('');
    try {
      const updated = await client.request<MarkdownMemoryDoc>('/memories/markdown', 'PUT', {
        revision: editRevision,
        content: draft,
      });
      docResource.setData(updated);
      setEditRevision(null);
      show('MEMORY.md 已保存，下一轮对话立即生效');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存 MEMORY.md 失败');
    } finally {
      setSaving(false);
    }
  };

  const openFile = async () => {
    if (opening) return;
    setOpening(true); setError('');
    try {
      await client.request('/memories/markdown/open-file', 'POST');
      show('已用系统编辑器打开 MEMORY.md；外部修改后可点“刷新”同步');
      setEditRevision(null);
      docResource.reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法打开 MEMORY.md');
    } finally {
      setOpening(false);
    }
  };

  return <>
    <div className="panel-heading">
      <div>
        <h1>已记住的内容</h1>
        <p className="muted">只属于你的个人长期备忘（MEMORY.md），自动随桌面/私聊生效，不会暴露给 QQ 群聊与好友。</p>
      </div>
      <div className="row-actions">
        {editing ? <>
          <button type="button" disabled={saving} onClick={() => { setEditRevision(null); setError(''); docResource.reload(); }}>取消</button>
          <button type="button" className="primary" disabled={!dirty || saving} onClick={() => void save()}>{saving ? '保存中…' : '保存修改'}</button>
        </> : <>
          <button type="button" disabled={docResource.loading} onClick={docResource.reload}>刷新</button>
          <button type="button" disabled={!doc} onClick={startEditing}>编辑内容</button>
        </>}
      </div>
    </div>
    <ResourceStatus {...docResource} />
    {error && <Notice error>{error}</Notice>}
    {toast && <Notice>{toast}</Notice>}
    {doc && <section className="panel memory-md-panel" aria-label="个人长期记忆">
      {editing ? <>
        <textarea
          className="memory-md-editor"
          aria-label="MEMORY.md 内容"
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
              e.preventDefault();
              if (dirty && !saving) void save();
            }
          }}
          rows={14}
          maxLength={doc.maxChars}
          placeholder={doc.template}
          spellCheck={false}
        />
        <div className="memory-md-footer">
          <small className="muted">{number(draft.length)} / {number(doc.maxChars)} 字</small>
          <button type="button" disabled={opening || dirty || saving} onClick={() => void openFile()}>{opening ? '打开中…' : '打开原文件'}</button>
        </div>
      </> : doc.active ? <>
        <Markdown allowedElements={['p', 'h1', 'h2', 'h3', 'h4', 'ul', 'ol', 'li', 'strong', 'em', 'blockquote', 'pre', 'code', 'br']} unwrapDisallowed>{doc.preview ?? doc.content}</Markdown>
        <div className="memory-md-footer">
          <small className="muted">{number(doc.chars)} / {number(doc.promptBudget)} 字注入预算</small>
          <button type="button" className="ghost-link" disabled={opening} onClick={() => void openFile()}>{opening ? '打开中…' : '打开原文件'}</button>
        </div>
      </> : <p>还没有个人记忆。在聊天里说“记住，以后先给结论”，就能添加一条。</p>}
      {!editing && doc.truncated && <small className="memory-budget-warn">超过 {number(doc.promptBudget)} 字的内容不会随对话发送。</small>}
    </section>}
    {!editing && <details className="general-advanced-details">
      <summary>过往对话检索与上下文压缩设置</summary>
      <div className="row-actions" style={{ marginTop: 10 }}>
        <button type="button" onClick={() => onNavigate('memory-behavior')}>查找过往对话</button>
        <button type="button" onClick={() => onNavigate('recall')}>保存与召回</button>
        <button type="button" onClick={() => onNavigate('conversation-memory')}>长对话自动压缩</button>
      </div>
    </details>}
  </>;
}

export function WorkspaceInstructionsPanel({ client }: { client: AdminClient }) {
  const resource = useResource<WorkspaceInstructionsSnapshot>(client, '/memories/instructions');
  const [openingPath, setOpeningPath] = useState('');
  const [error, setError] = useState('');
  const { toast, show } = useToast();

  const openInstruction = async (path: string) => {
    if (openingPath) return;
    setOpeningPath(path || '__global__'); setError('');
    try {
      await client.request('/memories/instructions/open-file', 'POST', { path });
      show('已用系统编辑器打开指令文件');
      resource.reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法打开指令文件');
    } finally {
      setOpeningPath('');
    }
  };

  const data = resource.data;
  const workspaceId = new URLSearchParams(typeof window === 'undefined' ? '' : window.location.search).get('workspaceId');
  const workspaces = data?.workspaces.filter(ws => !workspaceId || ws.id === workspaceId) || [];

  return <section className="panel" aria-label="项目指令 AGENTS.md">
    <div className="panel-heading">
      <div>
        <h2>项目工作区指令（AGENTS.md / CLAUDE.md）</h2>
        <p className="muted">桌宠在项目目录中工作时自动加载，用于规范代码风格、测试命令与项目约定；不会注入闲聊或外部渠道，也不能覆盖权限策略。</p>
      </div>
      <button type="button" onClick={() => resource.reload()} disabled={resource.loading}>重新扫描</button>
    </div>
    <ResourceStatus {...resource} />
    {error && <Notice error>{error}</Notice>}
    {toast && <Notice>{toast}</Notice>}
    {data && <div className="instruction-list">
      <article className="instruction-row">
        <div className="instruction-main">
          <div className="instruction-title">
            <span className="tag">全局</span>
            <strong>.personai/AGENTS.md</strong>
            <small className="muted">{data.globalFile.exists ? `${number(data.globalFile.chars)} 字` : '未创建（可选）'}</small>
          </div>
          <small className="muted">对所有已绑定工作区的项目会话生效，适合写通用的代码与测试偏好。</small>
          {data.globalFile.exists && data.globalFile.preview && <details className="instruction-preview">
            <summary>查看预览</summary>
            <pre>{data.globalFile.preview}</pre>
          </details>}
        </div>
        <div className="row-actions">
          <button type="button" disabled={!!openingPath} onClick={() => void openInstruction('')}>
            {openingPath === '__global__' ? '正在打开…' : data.globalFile.exists ? '打开文件' : '创建并打开'}
          </button>
        </div>
      </article>

      {workspaces.length ? workspaces.map(ws => <div className="instruction-workspace" key={ws.id || ws.path}>
        <div className="instruction-ws-head">
          <strong>{ws.name}</strong>
          {ws.isActive && <span className="archived-ws-pill">当前活跃</span>}
          <small className="muted">{ws.path}</small>
        </div>
        {ws.files.length ? ws.files.map(file => <article className="instruction-row nested" key={file.path}>
          <div className="instruction-main">
            <div className="instruction-title">
              <span className="tag">{SCOPE_LABELS[file.scope] || file.scope}</span>
              <strong>{file.relativePath}</strong>
              <small className="muted">{number(file.chars)} 字{file.truncated ? ' · 超过 64KB 已截断' : ''}</small>
            </div>
            <details className="instruction-preview">
              <summary>查看只读预览</summary>
              <pre>{file.preview}</pre>
            </details>
          </div>
          <div className="row-actions">
            <button type="button" disabled={!!openingPath} onClick={() => void openInstruction(file.path)}>
              {openingPath === file.path ? '正在打开…' : '打开文件'}
            </button>
          </div>
        </article>) : <p className="muted instruction-empty">尚未在该目录发现 AGENTS.md / CLAUDE.md / AGENTS.local.md</p>}
      </div>) : <Empty>没有找到对应的项目目录，可在聊天框中打开或切换工作区。</Empty>}
    </div>}
  </section>;
}

export function ConversationsMemoryPanel({ client, onSettings }: { client: AdminClient; onSettings: () => void }) {
  const [view, setView] = useState<'list' | 'recall'>('list');
  const [source, setSource] = useState('');
  const [cursors, setCursors] = useState<number[]>([]);
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [before, setBefore] = useState(0);
  const [editing, setEditing] = useState<MemoryRow | null>(null);
  const path = '/memories?category=conversations&q=' + encodeURIComponent(search) + '&before=' + before + '&limit=50';
  const resource = useResource<PageData>(client, path);
  const { toast, show } = useToast();

  const save = async (row: MemoryRow, title: string, text: string) => {
    try {
      await client.request('/memories', 'PUT', { category: 'conversations', locator: row.locator, revision: row.revision, title, text });
      setEditing(null); show('已保存'); resource.reload();
    } catch (error) { show(error instanceof Error ? error.message : '保存失败'); }
  };
  const remove = async (row: MemoryRow) => {
    const ok = await confirmAction({
      title: '删除这条过往对话记录？',
      description: '删除后该条记忆将不再被召回，且无法恢复。',
      confirmLabel: '删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await client.request('/memories', 'DELETE', { category: 'conversations', locator: row.locator, revision: row.revision, title: '', text: '' });
      show('已删除'); resource.reload();
    } catch (error) { show(error instanceof Error ? error.message : '删除失败'); }
  };

  if (view === 'recall') {
    return <>
      <div className="panel-heading">
        <div>
          <h1>记忆召回试搜</h1>
          <p className="muted">输入问题检查过往对话的关键词与语义召回结果。</p>
        </div>
        <button onClick={() => setView('list')}>返回过往对话</button>
      </div>
      <MemoryRecall client={client} />
    </>;
  }

  return <>
    <div className="panel-heading">
      <div>
        <h1>过往对话</h1>
        <p className="muted">按需搜索、查看来源或纠正历史对话片段；修改会同步刷新全文索引。</p>
      </div>
      <div className="row-actions">
        <button type="button" onClick={onSettings}>保存与召回</button>
        <button type="button" onClick={() => setView('recall')}>召回试搜</button>
      </div>
    </div>
    <div className="toolbar">
      <form onSubmit={e => { e.preventDefault(); setSearch(query); setBefore(0); setCursors([]); }}>
        <input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索过往对话" />
        <button type="submit">搜索</button>
      </form>
    </div>
    <ResourceStatus {...resource} />
    {toast && <Notice>{toast}</Notice>}
    {resource.data && <>
      <div className="memory-list">
        {resource.data.items.length ? resource.data.items.map(row => <article className="memory-row" key={JSON.stringify(row.locator)}>
          <div className="memory-main">
            <span className="tag">{row.label || '过往对话'}</span>
            <h3>{row.title || '（无标题）'}</h3>
            <p>{row.text}</p>
            <small>{row.channel || ''}{row.scope ? ' · ' + row.scope : ''}{row.createdAt ? ' · ' + row.createdAt : ''}</small>
          </div>
          <div className="row-actions">
            <button onClick={() => setSource(String(row.locator.turnId))}>查看来源</button>
            <button onClick={() => setEditing(row)}>编辑</button>
            <button className="danger" onClick={() => remove(row)}>删除</button>
          </div>
        </article>) : <Empty>没有匹配的过往对话</Empty>}
      </div>
      <Pager
        label={'共 ' + number(resource.data.total) + ' 条'}
        disabled={resource.loading}
        previous={cursors.length ? () => { setBefore(cursors[cursors.length - 1]); setCursors(cursors.slice(0, -1)); } : undefined}
        next={resource.data?.nextBefore ? () => { setCursors([...cursors, before]); setBefore(resource.data?.nextBefore || 0); } : undefined}
      />
    </>}
    {source && <MemorySource client={client} turnId={source} onClose={() => setSource('')} />}
    {editing && <MemoryEditor row={editing} onClose={() => setEditing(null)} onSave={save} />}
  </>;
}

function MemoryEditor({ row, onClose, onSave }: { row: MemoryRow; onClose: () => void; onSave: (row: MemoryRow, title: string, text: string) => Promise<void> }) {
  const [title, setTitle] = useState(row.title); const [text, setText] = useState(row.text); const [busy, setBusy] = useState(false);
  return <Modal title="纠正过往对话" onClose={onClose}><form className="form-stack" onSubmit={async e => { e.preventDefault(); setBusy(true); await onSave(row, title, text); setBusy(false); }}><label>用户原话<input value={title} onChange={e => setTitle(e.target.value)} maxLength={4000} /></label><label>助手回复<textarea value={text} onChange={e => setText(e.target.value)} rows={10} maxLength={6000} /></label><div className="form-actions"><button type="button" onClick={onClose}>取消</button><button className="primary" disabled={busy || !text.trim()}>保存</button></div></form></Modal>;
}
