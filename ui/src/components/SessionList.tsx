import { useEffect, useState } from 'react';
import { planStatusLabel } from './PlanReviewDialog';
import type { AgentSessionCard, Task, WorkspaceArtifact, WorkspaceFact } from '../types';
import { channelGroupLabel, workspaceAttentionLabel } from '../lib/workspace';
import {
  acceptanceLabel,
  acceptanceState,
  acceptanceTone,
  compact,
  sessionIsActive,
  sessionStatusLabel,
  sessionTime,
  sessionTone,
  taskIsRunning,
} from '../lib/derive';

// 左栏：运行会话、全部记录、任务计划和能力帮手入口。
export function SessionList(props: {
  scope?: 'workspace' | 'archive';
  embedded?: boolean;
  bridgeReady: boolean;
  query: string;
  onQuery: (value: string) => void;
  runningSessions: AgentSessionCard[];
  visibleArchivedSessions: AgentSessionCard[];
  /** Chats from outside channels (QQ), shown in their own group. */
  channelSessions?: AgentSessionCard[];
  selectedArchiveIds: ReadonlySet<string>;
  archiveBulkMode: boolean;
  onToggleArchiveSelection: (id: string) => void;
  onSelectAllArchived: () => void;
  onEnterBulkDelete: (id: string) => void;
  onExitBulkDelete: () => void;
  onDeleteSelected: () => void;
  bulkDeleteBusy: boolean;
  archivedTotal: number;
  filteredTotal: number;
  focusedSessionId: string | null;
  unreadBySession: Record<string, number>;
  workspaceArtifacts: ReadonlyMap<string, WorkspaceArtifact>;
  workspaceFacts: ReadonlyMap<string, WorkspaceFact>;
  attentionSessions: AgentSessionCard[];
  onPickSession: (id: string) => void;
  onDeleteSession: (id: string) => void;
  archiveOpen: boolean;
  onToggleArchive: () => void;
  archiveQuery: string;
  onArchiveQuery: (value: string) => void;
  archiveStatus: string;
  onArchiveStatus: (value: string) => void;
  archiveKind: string;
  onArchiveKind: (value: string) => void;
  archiveLoading: boolean;
  onRefreshArchive: () => void;
  tasks: Task[];
  onStartTask: (id: string) => void;
  onStopTask: (id: string) => void;
  onRemoveTask: (id: string) => void;
  assistantName: string;
  onOpenComposer: () => void;

}) {
  const {
    bridgeReady,
    query,
    onQuery,
    runningSessions,
    visibleArchivedSessions,
    selectedArchiveIds,
    archiveBulkMode,
    onToggleArchiveSelection,
    onSelectAllArchived,
    onEnterBulkDelete,
    onExitBulkDelete,
    onDeleteSelected,
    bulkDeleteBusy,
    archivedTotal,
    filteredTotal,
    focusedSessionId,
    unreadBySession,
    workspaceArtifacts,
    workspaceFacts,
    attentionSessions,
    onPickSession,
    onDeleteSession,
    archiveOpen,
    onToggleArchive,
    archiveQuery,
    onArchiveQuery,
    archiveStatus,
    onArchiveStatus,
    archiveKind,
    onArchiveKind,
    archiveLoading,
    onRefreshArchive,
    tasks,
    onStartTask,
    onStopTask,
    onRemoveTask,
    assistantName,
    onOpenComposer,
  } = props;

  const [contextMenu, setContextMenu] = useState<{ id: string; x: number; y: number; channel?: boolean } | null>(null);

  useEffect(() => {
    if (!contextMenu) return undefined;
    const close = () => setContextMenu(null);
    document.addEventListener('click', close);
    document.addEventListener('scroll', close, true);
    return () => {
      document.removeEventListener('click', close);
      document.removeEventListener('scroll', close, true);
    };
  }, [contextMenu]);

  const sessionPreview = (session: AgentSessionCard) => session.errorReason === 'tool_budget'
    ? '进度已保存，可以继续执行' : workspaceArtifacts.get(session.id)?.latestPreview;

  const q = props.scope === 'archive' ? '' : query.trim().toLowerCase();
  const matchSession = (s: AgentSessionCard) =>
    !q ||
    [s.title, s.topic, ...s.participants.map((p) => p.name)].some((v) =>
      (v || '').toLowerCase().includes(q),
    );

  const shownRunning = runningSessions.filter(matchSession);
  const shownArchived = visibleArchivedSessions.filter(matchSession);
  const channelSessions = props.channelSessions || [];
  const shownChannels = channelSessions.filter(matchSession);
  const pendingTasks = tasks.filter((t) => !taskIsRunning(t) && t.status !== 'done');
  const runningTasks = tasks.filter((t) => taskIsRunning(t));

  return (
    <aside className={`session-pane${props.embedded ? ' embedded' : ''}`} aria-label="任务列表">
      {props.scope !== 'archive' && <div className="pane-search">
        <input
          value={query}
          onChange={(e) => onQuery(e.target.value)}
          placeholder="搜索最近任务"
          aria-label="搜索任务或记录"
        />
      </div>}

      <div className="pane-scroll">
        {props.scope !== 'archive' && attentionSessions.length > 0 && (
          <div className="pane-group">
            <div className="pane-group-head">需要你处理 · {attentionSessions.length}</div>
            {attentionSessions.filter(matchSession).map((session) => (
              <div
                key={session.id}
                className={`convo-row failed ${focusedSessionId === session.id ? 'active' : ''}`.trim()}
              >
                <button className="attention-pick" onClick={() => onPickSession(session.id)}>
                <span className="convo-badge">⚠</span>
                <span className="convo-main">
                  <span className="convo-title">{compact(session.title || session.topic, 14)}</span>
                  <span className="convo-sub">
                    {workspaceAttentionLabel(workspaceFacts.get(session.id)?.attentionReasons || [])}
                  </span>
                </span>
                </button>
                <button className="row-action" aria-label={`删除会话：${session.title || session.topic}`}
                  title="删除记录（需确认）" disabled={!bridgeReady}
                  onClick={() => onDeleteSession(session.id)}>✕</button>
              </div>
            ))}
          </div>
        )}
        {/* ── 当前运行与历史记录 ── */}
        <div className="pane-group">
          {props.scope !== 'archive' && (shownRunning.length > 0 || !props.embedded) && <>
          <div className="pane-group-head">进行中</div>
          {shownRunning.map((s) => (
            (() => {
              const singleAgentSession = ['agent', 'task', 'chat'].includes(s.kind);
              return (
                <button
                  key={s.id}
                  className={`convo-row live ${focusedSessionId === s.id ? 'active' : ''}`.trim()}
                  onClick={() => onPickSession(s.id)}
                >
                  <span className="convo-badge live-ring">{singleAgentSession ? '⚙️' : '💬'}</span>
                  <span className="convo-main">
                    <span className="convo-title">
                      <span className="live-dot" />
                      {compact(s.title || s.topic || '未命名讨论', 14)}
                    </span>
                    <span className="convo-sub">
                      {(s.errorReason === 'tool_budget' ? '等待继续' : sessionStatusLabel(s.status, s.kind))}
                    </span>
                    {sessionPreview(s) && (
                      <span className="convo-sub" title={sessionPreview(s)}>
                        {compact(sessionPreview(s) || '', 36)}
                      </span>
                    )}
                  </span>
                  {Boolean(unreadBySession[s.id]) && (
                    <span className="unread-badge">
                      {unreadBySession[s.id] > 99 ? '99+' : unreadBySession[s.id]}
                    </span>
                  )}
                  <span className={`state-pill ${(s.errorReason === 'tool_budget' ? 'pending' : sessionTone(s.status))}`}>
                    {(s.errorReason === 'tool_budget' ? '等待继续' : sessionStatusLabel(s.status, s.kind))}
                  </span>
                </button>
              );
            })()
          ))}
          {!shownRunning.length && (
            <div className="empty-copy compact-empty">没有进行中的任务。</div>
          )}
          </>}

          <button
            className={`archive-toggle ${archiveOpen ? 'open' : ''}`.trim()}
            onClick={onToggleArchive}
          >
            <span>{props.scope === 'workspace' ? '最近任务' : '全部记录'}</span>
            <span className="archive-count">
              {filteredTotal}/{archivedTotal} {archiveOpen ? '▾' : '▸'}
            </span>
          </button>
          {archiveOpen && props.scope !== 'workspace' && (
            <div className="archive-tools">
              <input
                value={archiveQuery}
                onChange={(e) => onArchiveQuery(e.target.value)}
                placeholder="搜索标题、要求或历史参与者"
                aria-label="搜索档案"
              />
              <div className="archive-filter-row">
                <select
                  value={archiveStatus}
                  onChange={(e) => onArchiveStatus(e.target.value)}
                  aria-label="按会话状态筛选"
                >
                  <option value="all">全部状态</option>
                  <option value="completed">已完成</option>
                  <option value="failed">失败</option>
                  <option value="cancelled">已取消</option>
                  <option value="interrupted">已中断</option>
                  <option disabled>── 验收 ──</option>
                  <option value="acceptance:pending">待验收</option>
                  <option value="acceptance:evaluating">验收中</option>
                  <option value="acceptance:accepted">已通过</option>
                  <option value="acceptance:rejected">未通过</option>
                  <option value="acceptance:blocked">受阻</option>
                  <option value="acceptance:stale">待重新验收</option>
                </select>
                <select
                  value={archiveKind}
                  onChange={(e) => onArchiveKind(e.target.value)}
                  aria-label="按会话类型筛选"
                >
                  <option value="all">全部类型</option>
                  <option value="chat">日常对话</option>
                  <option value="task">任务</option>
                  <option value="collaboration">协作记录</option>
                </select>
                <button
                  className="row-action"
                  onClick={onRefreshArchive}
                  disabled={archiveLoading || !bridgeReady}
                >
                  {archiveLoading ? '读取中' : '刷新'}
                </button>
              </div>
            </div>
          )}
          {archiveBulkMode && (
            <div className="archive-bulk-row">
              <button className="row-action" onClick={onSelectAllArchived}
                disabled={!shownArchived.length || bulkDeleteBusy}>
                {shownArchived.length > 0 && shownArchived.every((item) => selectedArchiveIds.has(item.id))
                  ? '取消全选' : '全选当前结果'}
              </button>
              <span className="archive-selected-count">
                已选 {selectedArchiveIds.size} 条
              </span>
              <button className="row-action" onClick={onExitBulkDelete}
                disabled={bulkDeleteBusy}>
                取消
              </button>
            </div>
          )}
          {shownArchived.map((s) => {
            const acceptance = acceptanceState(s);
            return (
            <div
              key={s.id}
              className={`convo-row ${s.status === 'failed' ? 'failed' : ''} ${focusedSessionId === s.id ? 'active' : ''}`.trim()}
              onContextMenu={(event) => {
                event.preventDefault();
                setContextMenu({ id: s.id, x: event.clientX, y: event.clientY });
              }}
            >
              {archiveBulkMode && (
                <input
                  className="archive-check"
                  type="checkbox"
                  checked={selectedArchiveIds.has(s.id)}
                  onChange={() => onToggleArchiveSelection(s.id)}
                  onClick={(event) => event.stopPropagation()}
                  aria-label={`选择会话：${s.title || s.topic}`}
                />
              )}
              <button className="convo-pick" onClick={() => onPickSession(s.id)}>
                <span className="convo-badge">
                  {s.status === 'failed'
                    ? '⚠️'
                    : acceptance === 'accepted'
                      ? '✅'
                      : acceptance === 'rejected' || acceptance === 'blocked'
                        ? '↩️'
                        : ['agent', 'task', 'chat'].includes(s.kind) ? '👤' : '📁'}
                </span>
                <span className="convo-main">
                  <span className="convo-title">{compact(s.title || s.topic || '未命名讨论', 14)}</span>
                  <span className="convo-sub">
                    {sessionTime(s.updated_at)}
                  </span>
                  {sessionPreview(s) && (
                    <span className="convo-sub" title={sessionPreview(s)}>
                      {compact(sessionPreview(s) || '', 36)}
                    </span>
                  )}
                </span>
                {Boolean(unreadBySession[s.id]) && (
                  <span className="unread-badge">
                    {unreadBySession[s.id] > 99 ? '99+' : unreadBySession[s.id]}
                  </span>
                )}
                <span className="convo-pills">
                  {/* 执行状态与验收状态并列：执行失败 ≠ 验收未通过 */}
                  {acceptance ? (
                    <span className={`state-pill ${acceptanceTone(acceptance)}`} title="验收状态">
                      {acceptanceLabel(acceptance)}
                    </span>
                  ) : (
                    <span className={`state-pill ${(s.errorReason === 'tool_budget' ? 'pending' : sessionTone(s.status))}`}>
                      {(s.errorReason === 'tool_budget' ? '等待继续' : sessionStatusLabel(s.status, s.kind))}
                    </span>
                  )}
                </span>
              </button>
            </div>
            );
          })}
          {!shownArchived.length && (
            <div className="empty-copy compact-empty">{archiveLoading ? '正在读取档案…' : archivedTotal > 0 ? '没有符合条件的档案。' : '暂时没有历史记录。'}</div>
          )}
          {props.scope === 'workspace' && filteredTotal > shownArchived.length && (
            <button className="archive-more" onClick={onToggleArchive}>
              查看全部 {archivedTotal} 条记录
            </button>
          )}
        </div>

        {/* ── 外部渠道（QQ）：单独一组，不和项目对话混排 ── */}
        {shownChannels.length > 0 && (
          <div className="pane-group">
            <div className="pane-group-head">{channelGroupLabel(channelSessions)} · {channelSessions.length}</div>
            {shownChannels.map((s) => (
              <div
                key={s.id}
                className={`convo-row ${s.status === 'failed' ? 'failed' : ''} ${focusedSessionId === s.id ? 'active' : ''}`.trim()}
                onContextMenu={(event) => {
                  event.preventDefault();
                  setContextMenu({ id: s.id, x: event.clientX, y: event.clientY, channel: true });
                }}
              >
                <button className="convo-pick" onClick={() => onPickSession(s.id)}>
                  <span className={`convo-badge${sessionIsActive(s.status) ? ' live-ring' : ''}`}>💬</span>
                  <span className="convo-main">
                    <span className="convo-title">{compact(s.title || s.topic || '未命名对话', 14)}</span>
                    <span className="convo-sub">{sessionTime(s.updated_at)}</span>
                  </span>
                  {Boolean(unreadBySession[s.id]) && (
                    <span className="unread-badge">
                      {unreadBySession[s.id] > 99 ? '99+' : unreadBySession[s.id]}
                    </span>
                  )}
                  <span className={`state-pill ${sessionTone(s.status)}`}>{sessionStatusLabel(s.status, s.kind)}</span>
                </button>
              </div>
            ))}
          </div>
        )}

        {/* ── 任务计划:待确认/进行中的委托 ── */}
        {!props.scope && (pendingTasks.length > 0 || runningTasks.length > 0) && (
          <div className="pane-group">
            <div className="pane-group-head">任务计划</div>
            {[...runningTasks, ...pendingTasks].map((task) => {
              const running = taskIsRunning(task);
              return (
                <div key={task.id} className="task-row">
                  <span className="convo-badge">{running ? '⏳' : '📮'}</span>
                  <span className="convo-main">
                    <span className="convo-title">{compact(task.title || '未命名委托', 12)}</span>
                    <span className="convo-sub">
                      {task.planReview ? planStatusLabel(task.planReview.status) : task.assistantName || assistantName}
                    </span>
                  </span>
                  <button
                    className={`row-action ${running ? '' : 'primary'}`.trim()}
                    disabled={!bridgeReady}
                    onClick={() => (running ? onStopTask(task.id) : onStartTask(task.id))}
                  >
                    {running ? '停止' : task.planReview ? '查看计划' : '开始'}
                  </button>
                  <button
                    className="row-action"
                    disabled={!bridgeReady || running}
                    title={running ? '先停止再删除' : '删除这个委托'}
                    onClick={() => onRemoveTask(task.id)}
                  >
                    ✕
                  </button>
                </div>
              );
            })}
          </div>
        )}

      </div>

      {contextMenu && (
        <div
          className="archive-context-menu"
          style={{ left: contextMenu.x, top: contextMenu.y }}
          onClick={(event) => event.stopPropagation()}
        >
          <button
            onClick={() => {
              onPickSession(contextMenu.id);
              setContextMenu(null);
            }}
          >
            打开记录
          </button>
          <button
            disabled={!bridgeReady || bulkDeleteBusy}
            onClick={() => {
              onDeleteSession(contextMenu.id);
              setContextMenu(null);
            }}
          >
            删除
          </button>
          {!contextMenu.channel && <button
            disabled={!bridgeReady || bulkDeleteBusy}
            onClick={() => {
              onEnterBulkDelete(contextMenu.id);
              setContextMenu(null);
            }}
          >
            批量删除
          </button>}
        </div>
      )}

      {(!props.embedded || archiveBulkMode) && <div className="pane-footer">
        {!props.embedded && <button className="composer-launch" onClick={onOpenComposer} disabled={!bridgeReady}>
          ＋ 委托任务
        </button>}
        {archiveBulkMode && (
          <button
            className="composer-launch danger"
            disabled={!selectedArchiveIds.size || bulkDeleteBusy || !bridgeReady}
            onClick={onDeleteSelected}
          >
            {bulkDeleteBusy ? '删除中…' : `删除所选（${selectedArchiveIds.size}）`}
          </button>
        )}
      </div>}
    </aside>
  );
}
