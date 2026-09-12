import type { AgentSessionCard, Helper, Selection, Task, WorkspaceArtifact, WorkspaceFact } from '../types';
import { workspaceAttentionLabel } from '../lib/workspace';
import {
  compact,
  sessionKindLabel,
  sessionStatusLabel,
  sessionTime,
  sessionTone,
  taskIsRunning,
} from '../lib/derive';
import { PetAvatar } from './PetAvatar';

// 左栏：运行会话、档案柜、委托箱和能力帮手入口。
export function SessionList(props: {
  bridgeReady: boolean;
  query: string;
  onQuery: (value: string) => void;
  runningSessions: AgentSessionCard[];
  visibleArchivedSessions: AgentSessionCard[];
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
  helpers: Helper[];
  selection: Selection;
  onPickHelper: (id: string) => void;
  onOpenComposer: () => void;
}) {
  const {
    bridgeReady,
    query,
    onQuery,
    runningSessions,
    visibleArchivedSessions,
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
    helpers,
    selection,
    onPickHelper,
    onOpenComposer,
  } = props;

  const q = query.trim().toLowerCase();
  const matchSession = (s: AgentSessionCard) =>
    !q ||
    [s.title, s.topic, ...s.participants.map((p) => p.name)].some((v) =>
      (v || '').toLowerCase().includes(q),
    );
  const matchHelper = (h: Helper) =>
    !q ||
    [h.name, h.description, h.persona, h.instructions, ...(h.callConditions || [])].some(
      (v) => (v || '').toLowerCase().includes(q),
    );

  const shownRunning = runningSessions.filter(matchSession);
  const shownArchived = visibleArchivedSessions.filter(matchSession);
  const shownHelpers = helpers.filter(matchHelper);
  const pendingTasks = tasks.filter((t) => !taskIsRunning(t) && t.status !== 'done');
  const runningTasks = tasks.filter((t) => taskIsRunning(t));

  return (
    <aside className="session-pane">
      <div className="pane-search">
        <input
          value={query}
          onChange={(e) => onQuery(e.target.value)}
          placeholder="搜索会话 / 帮手"
          aria-label="搜索会话或帮手"
        />
      </div>

      <div className="pane-scroll">
        {attentionSessions.length > 0 && (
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
          <div className="pane-group-head">工作中 · 会话</div>
          {shownRunning.map((s) => (
            (() => {
              const singleAgentSession = ['agent', 'task'].includes(s.kind);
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
                      {singleAgentSession
                        ? sessionKindLabel(s.kind)
                        : s.participants.map((p) => p.name).join('、') || '主桌宠'}{' '}
                      · {s.messageCount} 条
                    </span>
                    {workspaceArtifacts.get(s.id)?.latestPreview && (
                      <span className="convo-sub" title={workspaceArtifacts.get(s.id)?.latestPreview}>
                        {compact(workspaceArtifacts.get(s.id)?.latestPreview || '', 36)}
                      </span>
                    )}
                  </span>
                  {Boolean(unreadBySession[s.id]) && (
                    <span className="unread-badge">
                      {unreadBySession[s.id] > 99 ? '99+' : unreadBySession[s.id]}
                    </span>
                  )}
                  <span className={`state-pill ${sessionTone(s.status)}`}>
                    {sessionStatusLabel(s.status, s.kind)}
                  </span>
                </button>
              );
            })()
          ))}
          {!shownRunning.length && (
            <div className="empty-copy compact-empty">现在没有进行中的任务或协作。</div>
          )}

          <button
            className={`archive-toggle ${archiveOpen ? 'open' : ''}`.trim()}
            onClick={onToggleArchive}
          >
            <span>▥ 档案柜</span>
            <span className="archive-count">
              {filteredTotal}/{archivedTotal} {archiveOpen ? '▾' : '▸'}
            </span>
          </button>
          {archiveOpen && (
            <div className="archive-tools">
              <input
                value={archiveQuery}
                onChange={(e) => onArchiveQuery(e.target.value)}
                placeholder="搜索标题、要求或参与帮手"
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
                </select>
                <select
                  value={archiveKind}
                  onChange={(e) => onArchiveKind(e.target.value)}
                  aria-label="按会话类型筛选"
                >
                  <option value="all">全部类型</option>
                  <option value="discussion">模型讨论</option>
                  <option value="delegation">任务协作</option>
                  <option value="agent">单 Agent 执行</option>
                  <option value="task">单 Agent 任务</option>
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
          {shownArchived.map((s) => (
            <button
              key={s.id}
              className={`convo-row ${s.status === 'failed' ? 'failed' : ''} ${focusedSessionId === s.id ? 'active' : ''}`.trim()}
              onClick={() => onPickSession(s.id)}
            >
              <span className="convo-badge">
                {s.status === 'failed' ? '⚠️' : ['agent', 'task'].includes(s.kind) ? '👤' : '📁'}
              </span>
              <span className="convo-main">
                <span className="convo-title">{compact(s.title || s.topic || '未命名讨论', 14)}</span>
                <span className="convo-sub">
                  {sessionKindLabel(s.kind)} · {sessionTime(s.updated_at)}
                </span>
                {workspaceArtifacts.get(s.id)?.latestPreview && (
                  <span className="convo-sub" title={workspaceArtifacts.get(s.id)?.latestPreview}>
                    {compact(workspaceArtifacts.get(s.id)?.latestPreview || '', 36)}
                  </span>
                )}
              </span>
              {Boolean(unreadBySession[s.id]) && (
                <span className="unread-badge">
                  {unreadBySession[s.id] > 99 ? '99+' : unreadBySession[s.id]}
                </span>
              )}
              <span className={`state-pill ${sessionTone(s.status)}`}>
                {sessionStatusLabel(s.status, s.kind)}
              </span>
            </button>
          ))}
          {!shownArchived.length && archivedTotal > 0 && (
            <div className="empty-copy compact-empty">没有符合条件的档案。</div>
          )}
          {!archiveOpen && filteredTotal > 5 && (
            <button className="archive-more" onClick={onToggleArchive}>
              打开档案柜，再看 {filteredTotal - 5} 场
            </button>
          )}
        </div>

        {/* ── 委托箱:待确认/进行中的委托 ── */}
        {(pendingTasks.length > 0 || runningTasks.length > 0) && (
          <div className="pane-group">
            <div className="pane-group-head">委托箱</div>
            {[...runningTasks, ...pendingTasks].map((task) => {
              const running = taskIsRunning(task);
              const linked = task.linkedMembers || [];
              return (
                <div key={task.id} className="task-row">
                  <span className="convo-badge">{running ? '⏳' : '📮'}</span>
                  <span className="convo-main">
                    <span className="convo-title">{compact(task.title || '未命名委托', 12)}</span>
                    <span className="convo-sub">
                      {linked.length ? linked.map((m) => m.name).join('、') : '还没有选择能力帮手'}
                    </span>
                  </span>
                  <button
                    className={`row-action ${running ? '' : 'primary'}`.trim()}
                    disabled={!bridgeReady || (!running && !linked.length)}
                    onClick={() => (running ? onStopTask(task.id) : onStartTask(task.id))}
                  >
                    {running ? '停止' : '开始'}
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

        {/* ── 能力帮手 ── */}
        <div className="pane-group">
          <div className="pane-group-head">能力帮手</div>
          {shownHelpers.map((helper) => (
            <button
              key={helper.id}
              className={`convo-row helper ${selection?.type === 'helper' && selection.id === helper.id ? 'active' : ''}`.trim()}
              onClick={() => onPickHelper(helper.id)}
            >
              <PetAvatar helper={helper} helpers={helpers} />
              <span className="convo-main">
                <span className="convo-title">{compact(helper.name, 12)}</span>
                <span className="convo-sub">
                  {compact(helper.description || helper.persona || '通用能力帮手', 20)}
                </span>
              </span>
            </button>
          ))}
          {!shownHelpers.length && (
            <div className="empty-copy compact-empty">
              {helpers.length ? '没有匹配的帮手。' : '还没有帮手。先新增一个。'}
            </div>
          )}
        </div>
      </div>

      <div className="pane-footer">
        <button className="composer-launch" onClick={onOpenComposer} disabled={!bridgeReady}>
          ＋ 发起委托
        </button>
      </div>
    </aside>
  );
}
