import { useMemo, useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Notice, ResourceStatus, useResource } from './common';
import { Icon } from './icons';

export type ArchivedSessionItem = {
  id: string;
  title: string;
  kind: string;
  status: string;
  workspaceRoot: string;
  workspaceName: string;
  archivedAt: string;
  updatedAt: string;
};

const kindLabels: Record<string, string> = {
  chat: '日常对话',
  task: '任务',
  agent: '任务',
  discussion: '协作记录',
  delegation: '协作记录',
};

function formatTime(iso: string): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date);
}

export function ArchivedSessionsPage({ client }: { client: AdminClient }) {
  const resource = useResource<{ items: ArchivedSessionItem[] }>(client, '/sessions/archived');
  const [query, setQuery] = useState('');
  const [busyId, setBusyId] = useState('');
  const [notice, setNotice] = useState('');
  const [failed, setFailed] = useState(false);

  const items = resource.data?.items || [];
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return items;
    return items.filter(item =>
      item.title.toLowerCase().includes(needle)
      || item.workspaceName.toLowerCase().includes(needle)
      || item.workspaceRoot.toLowerCase().includes(needle),
    );
  }, [items, query]);

  const unarchive = async (item: ArchivedSessionItem) => {
    if (busyId) return;
    setBusyId(item.id);
    setNotice('');
    setFailed(false);
    try {
      const response = await client.request<{ restored: boolean; items: ArchivedSessionItem[] }>(
        '/sessions/' + encodeURIComponent(item.id) + '/unarchive',
        'POST',
      );
      resource.setData({ items: response.items });
      setNotice(`已恢复会话「${item.title}」，现已重新显示在桌宠空间列表中。`);
    } catch (error) {
      setFailed(true);
      setNotice(error instanceof Error ? error.message : '取消归档失败，请稍后重试。');
    } finally {
      setBusyId('');
    }
  };

  return <div className="archived-sessions-page">
    <div className="panel-heading">
      <div>
        <h1>已归档会话{resource.data && <span className="count-badge">{items.length}</span>}</h1>
        <p className="muted">从桌宠空间侧栏隐藏的会话会保留在这里，按归档时间由新到旧排列，可随时搜索并恢复。</p>
      </div>
      <div className="row-actions">
        <button type="button" disabled={!!busyId} onClick={resource.reload}>
          <Icon name="refresh" size={15} />刷新
        </button>
      </div>
    </div>

    <div className="toolbar">
      <input
        type="search"
        value={query}
        onChange={event => setQuery(event.target.value)}
        placeholder="搜索会话标题或工作区…"
        aria-label="搜索已归档会话"
      />
    </div>

    <ResourceStatus {...resource} />
    {notice && <Notice error={failed}>{notice}</Notice>}

    {resource.data && items.length === 0 && <Empty>暂无已归档会话。在桌宠空间归档的会话会出现在这里。</Empty>}
    {resource.data && items.length > 0 && filtered.length === 0 && <Empty>没有匹配的已归档会话。</Empty>}

    {filtered.length > 0 && <section className="panel archived-sessions-list" aria-label="已归档会话列表">
      {filtered.map(item => <div className="archived-session-row" key={item.id}>
        <div className="archived-session-copy">
          <strong>{item.title}</strong>
          <div className="archived-session-meta">
            <span className="archived-ws-pill" title={item.workspaceRoot || '未绑定工作区'}>
              {item.workspaceName || '未绑定工作区'}
            </span>
            <span className="muted">{kindLabels[item.kind] || '会话'}</span>
            {(item.archivedAt || item.updatedAt) && <span className="muted">
              归档于 {formatTime(item.archivedAt || item.updatedAt)}
            </span>}
          </div>
        </div>
        <div className="row-actions">
          <button
            type="button"
            disabled={!!busyId}
            onClick={() => void unarchive(item)}
          >
            {busyId === item.id ? '恢复中…' : '取消归档'}
          </button>
        </div>
      </div>)}
    </section>}
  </div>;
}
