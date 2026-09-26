import { useEffect, useState } from 'react';
import type {
  AgentPendingInteraction,
  AgentSessionCard,
  AgentSharedResource,
  AgentTarget,
  Helper,
  KnowledgeCard,
  InteractionDecision,
  SessionEvaluation,
} from '../types';
import {
  compact,
  sessionKindLabel,
  sessionStatusLabel,
  sessionTime,
  sessionTone,
} from '../lib/derive';
import { phaseProgress, stageActivityLabel, type StageSync } from '../lib/stage';
import { BubbleAvatar, PetAvatar } from './PetAvatar';
import { SessionDiagnostics } from './SessionDiagnostics';
import { EvaluationPanel, type EvaluationVerdict } from './EvaluationPanel';

type MemberView = {
  id: string;
  name: string;
  tint?: string;
  isCoordinator?: boolean;
};

function memberStatus(
  member: MemberView,
  stage: StageSync,
): { label: string; tone: string } {
  if (member.isCoordinator) {
    if (stage.phase === 'moderating') return { label: '调度中', tone: 'speaking' };
    if (stage.phase === 'summarizing') return { label: '整理交付', tone: 'speaking' };
    if (stage.phase === 'done') return { label: '已交付', tone: 'spoke' };
    return { label: '在场', tone: 'idle' };
  }
  const agent = stage.agentStates[member.id];
  if (stage.activeSpeakerId === member.id) {
    return stage.activeThinking
      ? { label: '思考中', tone: 'speaking' }
      : { label: '● 处理中', tone: 'speaking' };
  }
  if (agent?.status === 'failed') return { label: '出错', tone: 'failed' };
  if (agent?.status === 'cancelled') return { label: '已取消', tone: 'failed' };
  if (agent?.status === 'waiting') return { label: '等待确认', tone: 'waiting' };
  if (agent?.status === 'running') return { label: '处理中', tone: 'speaking' };
  if (agent?.status === 'completed') return { label: '已完成', tone: 'spoke' };
  if (stage.spokenIds.includes(member.id)) return { label: '✓ 已完成本轮', tone: 'spoke' };
  return { label: '待命', tone: 'idle' };
}

// 右栏：主桌宠、参与能力、任务状态、共享资源和决策卡。
export function MemberRail(props: {
  taskContract?: import('../types').TaskContract;
  artifacts?: import('../types').Artifact[];
  card: AgentSessionCard | null;
  stage: StageSync;
  coordinator: MemberView;
  members: MemberView[];
  helpers: Helper[];
  agentTargets: AgentTarget[];
  resources: AgentSharedResource[];
  knowledge: KnowledgeCard[];
  openKnowledgeId: string | null;
  onToggleKnowledge: (id: string) => void;
  onRemoveKnowledge: (id: string) => void;
  knowledgeBusyId: string | null;
  // 警告
  latestErrorMessage: string;
  rawError: string;
  onDeleteSession: (id: string) => void;
  deleteBusy: boolean;
  controllerUnavailable: boolean;
  waitingInteraction: AgentPendingInteraction | null;
  interactionBusy: InteractionDecision | null;
  onRespondInteraction: (decision: InteractionDecision, content: string) => void;
  onRetryAsTask: () => void;
  retryBusy: boolean;
  // 验收
  evaluation: SessionEvaluation | null;
  evaluationHistory: SessionEvaluation[];
  deliverable: string;
  evaluationBusy: string | null;
  onBeginEvaluation: (criteria: string[]) => void;
  onSubmitEvaluation: (
    verdict: EvaluationVerdict,
    results: Array<Record<string, unknown>>,
    summary: string,
  ) => void;
  onRework: (note: string) => void;
  onAutoReview: () => void;
  // 成员操作
  canControl: boolean;
  controlBusy: string | null;
  onRetryAgent: (agentId: string) => void;
  onPickMember: (helperId: string) => void;
  // 帮手资料卡
  profileHelper: Helper | null;
  profileSessions: AgentSessionCard[];
  onCloseProfile: () => void;
  onPickSession: (id: string) => void;
  bridgeReady: boolean;
}) {
  const {
    card,
    stage,
    coordinator,
    members,
    helpers,
    agentTargets,
    resources,
    knowledge,
    openKnowledgeId,
    onToggleKnowledge,
    onRemoveKnowledge,
    knowledgeBusyId,
    latestErrorMessage,
    controllerUnavailable,
    waitingInteraction,
    interactionBusy,
    onRespondInteraction,
    onRetryAsTask,
    retryBusy,
    evaluation,
    evaluationHistory,
    deliverable,
    evaluationBusy,
    onBeginEvaluation,
    onSubmitEvaluation,
    onRework,
    onAutoReview,
    canControl,
    controlBusy,
    onRetryAgent,
    onPickMember,
    profileHelper,
    profileSessions,
    onCloseProfile,
    onPickSession,
    bridgeReady,
  } = props;

  const helperById = new Map(helpers.map((h) => [h.id, h]));
  const [interactionNote, setInteractionNote] = useState('');
  useEffect(() => {
    setInteractionNote('');
  }, [waitingInteraction?.interactionId]);
  const singleAgentSession = Boolean(card && ['agent', 'task', 'chat'].includes(card.kind));
  const activityLabel = card ? stageActivityLabel(card.kind, stage) : '待命';
  const interactionArguments =
    waitingInteraction?.action.arguments &&
    typeof waitingInteraction.action.arguments === 'object'
      ? (waitingInteraction.action.arguments as Record<string, unknown>)
      : {};
  const interactionTarget = ['filename', 'path', 'task', 'uri', 'command']
    .map((key) => interactionArguments[key])
    .find((value) => typeof value === 'string' && value.trim());

  // ── 能力帮手资料卡 ──
  if (profileHelper) {
    const target = agentTargets.find((t) => t.memberId === profileHelper.id);
    const description = profileHelper.description || profileHelper.persona || '通用能力帮手';
    const instructions = profileHelper.instructions || '';
    const callConditions = profileHelper.callConditions || [];
    return (
      <aside className="member-rail">
        <section className="rail-section profile">
          <div className="rail-head">
            <span>历史参与者</span>
            <button className="row-action" onClick={onCloseProfile}>
              关闭
            </button>
          </div>
          <div className="profile-head">
            <PetAvatar helper={profileHelper} helpers={helpers} large />
            <div>
              <div className="profile-name">{profileHelper.name}</div>
              <div className="profile-sub">
                {target ? `${target.runtimeKind} · ${target.defaultModel || target.providerId}` : '能力帮手'}
              </div>
            </div>
          </div>
          <div className="profile-config">
            <div className="profile-config-row">
              <span className="profile-config-label">职责</span>
              <span className="profile-config-copy">{description}</span>
            </div>
            {instructions && (
              <div className="profile-config-row">
                <span className="profile-config-label">工作方式</span>
                <span className="profile-config-copy">{instructions}</span>
              </div>
            )}
            {callConditions.length > 0 && (
              <div className="profile-config-row">
                <span className="profile-config-label">适合介入</span>
                <ul className="profile-condition-list">
                  {callConditions.map((condition) => (
                    <li key={condition}>{condition}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
          <div className="profile-actions">
            {canControl && card?.participants.some((p) => p.id === profileHelper.id) && (
              <button
                className="toolbar-btn tiny primary"
                onClick={() => onRetryAgent(profileHelper.id)}
                disabled={Boolean(controlBusy)}
              >
                {controlBusy === `retry:${profileHelper.id}` ? '安排中…' : '让它补充一轮'}
              </button>
            )}
          </div>
          <div className="rail-head sub">参与记录</div>
          <div className="profile-history">
            {profileSessions.slice(0, 8).map((s) => (
              <button key={s.id} className="history-row" onClick={() => onPickSession(s.id)}>
                <span className={`state-pill ${sessionTone(s.status)}`}>
                  {sessionStatusLabel(s.status, s.kind)}
                </span>
                <span className="history-main">
                  <strong>{compact(s.title || s.topic || '未命名讨论', 14)}</strong>
                  <small>{sessionTime(s.updated_at)}</small>
                </span>
              </button>
            ))}
            {!profileSessions.length && (
              <div className="empty-copy compact-empty">还没有参与过已记录的任务。</div>
            )}
          </div>
        </section>
      </aside>
    );
  }

  return (
    <aside className="member-rail">
      {/* ── 警告卡置顶 ── */}
      <SessionDiagnostics card={card} rawError={props.rawError}
        onDelete={props.onDeleteSession} deleteBusy={props.deleteBusy} bridgeReady={bridgeReady} />
      {card?.status === 'failed' && (
        <section className="rail-section warn-card failed">
          <div className="warn-title">重新发起</div>
          <div className="warn-copy">检查上方诊断后，可将这份要求重新放回委托箱。</div>
          <button className="toolbar-btn tiny danger" onClick={onRetryAsTask} disabled={retryBusy}>
            {retryBusy ? '放回中…' : '重新放回委托箱'}
          </button>
        </section>
      )}
      {card?.status === 'cancelled' && (
        <section className="rail-section warn-card">
          <div className="warn-title">任务已取消</div>
          <div className="warn-copy">可以基于这份记录重新放回委托箱再来一次。</div>
          <button className="toolbar-btn tiny" onClick={onRetryAsTask} disabled={retryBusy}>
            {retryBusy ? '放回中…' : '重新放回委托箱'}
          </button>
        </section>
      )}
      {controllerUnavailable && card?.cancellable !== false && (
        <section className="rail-section warn-card">
          <div className="warn-title">实时控制器不可用</div>
          <div className="warn-copy">这场协作仍在运行，但暂时无法暂停或追加要求。</div>
        </section>
      )}
      {/* ── 验收：执行完成后才出现，与执行状态分开 ── */}
      {card && card.kind !== 'chat' && card.status === 'completed' && (
        <EvaluationPanel
          taskContract={props.taskContract}
          artifacts={props.artifacts}
          card={card}
          evaluation={evaluation}
          history={evaluationHistory}
          deliverable={deliverable}
          busy={evaluationBusy}
          bridgeReady={bridgeReady}
          onBegin={onBeginEvaluation}
          onSubmit={onSubmitEvaluation}
          onRework={onRework}
          onAutoReview={onAutoReview}
        />
      )}
      {waitingInteraction && (
        <section className="rail-section warn-card waiting">
          <div className="warn-title">
            {waitingInteraction.title || 'Agent 正在等待你的确认'}
          </div>
          <div className="warn-copy">
            {waitingInteraction.message || '当前运行需要你确认后才能继续。'}
          </div>
          <div className="interaction-facts">
            <span className={`risk-chip ${waitingInteraction.risk || 'medium'}`}>
              {waitingInteraction.risk === 'high'
                ? '高风险'
                : waitingInteraction.risk === 'low'
                  ? '低风险'
                  : '需审查'}
            </span>
            <span className="interaction-action">
              {String(waitingInteraction.action.name || '受控操作')}
              {interactionTarget ? ` · ${String(interactionTarget)}` : ''}
            </span>
          </div>
          {waitingInteraction.action.name === 'save_document' && <details className="eval-artifact-links">
            <summary>查看待保存文档（deliverables 目录，仅新建）</summary>
            <pre className="document-approval-preview">{String(interactionArguments.content || '').slice(0, 4000)}</pre>
            {String(interactionArguments.content || '').length > 4000 && <small>这里只预览前 4000 字；授权将保存完整正文。不符合要求可点“要求修改”。</small>}
          </details>}
          <textarea
            className="interaction-note"
            value={interactionNote}
            onChange={(event) => setInteractionNote(event.target.value)}
            placeholder="需要调整时，在这里写下修改要求"
            disabled={Boolean(interactionBusy)}
          />
          <div className="interaction-actions">
            <button
              className="toolbar-btn tiny primary"
              onClick={() => onRespondInteraction('approve', '')}
              disabled={Boolean(interactionBusy) || !bridgeReady}
            >
              {interactionBusy === 'approve' ? '允许中…' : '允许'}
            </button>
            <button
              className="toolbar-btn tiny"
              onClick={() => onRespondInteraction('revise', interactionNote.trim())}
              disabled={Boolean(interactionBusy) || !interactionNote.trim() || !bridgeReady}
            >
              {interactionBusy === 'revise' ? '发送中…' : '要求修改'}
            </button>
            <button
              className="toolbar-btn tiny danger"
              onClick={() => onRespondInteraction('reject', interactionNote.trim())}
              disabled={Boolean(interactionBusy) || !bridgeReady}
            >
              {interactionBusy === 'reject' ? '拒绝中…' : '拒绝'}
            </button>
          </div>
        </section>
      )}

      {/* ── 主桌宠与参与能力 ── */}
      <section className="rail-section">
        <div className="rail-head">
          <span>我的桌宠</span>
        </div>
        <div className="member-list">
          <div className="member-row coordinator">
            <BubbleAvatar id={coordinator.id} tint={coordinator.tint} emoji="🎀" />
            <span className="member-main">
              <span className="member-name">{coordinator.name}</span>
              <span className="member-sub">执行委托 · 按需调用工具</span>
            </span>
            <span className={`member-state ${memberStatus(coordinator, stage).tone}`}>
              {card?.participants.some((p) => p.id === coordinator.id) ? activityLabel : '待命'}
            </span>
          </div>
          {members.filter((m) => m.id !== coordinator.id).length > 0 && (
            <div className="rail-head sub">本条记录的历史参与者</div>
          )}
          {members.filter((m) => m.id !== coordinator.id).map((m) => {
            const helper = helperById.get(m.id);
            const st = memberStatus(m, stage);
            return (
              <div
                key={m.id}
                className="member-row clickable"
                onClick={() => onPickMember(m.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') onPickMember(m.id);
                }}
              >
                <BubbleAvatar id={m.id} tint={m.tint} avatarUrl={helper?.avatarUrl} />
                <span className="member-main">
                  <span className="member-name">{m.name}</span>
                  <span className="member-sub">
                    {compact(helper?.description || helper?.persona || '能力帮手', 14)}
                  </span>
                </span>
                <span className={`member-state ${st.tone}`}>{st.label}</span>
              </div>
            );
          })}
        </div>
      </section>

      {/* ── 任务运行状态 ── */}
      {card && (
        <section className="rail-section">
          <div className="rail-head">
            <span>任务状态</span>
            <span className={`phase-chip ${stage.phase}`}>{activityLabel}</span>
          </div>
          <div className="progress-track">
            <div
              className={`progress-fill ${stage.phase}`}
              style={{ width: `${phaseProgress(stage.phase, stage.round)}%` }}
            />
          </div>
          <div className="progress-meta">
            {singleAgentSession
              ? `${sessionKindLabel(card?.kind || 'agent')} · ${activityLabel}`
              : `第 ${stage.round} 轮${stage.moderatorReason ? ` · ${compact(stage.moderatorReason, 30)}` : ''}`}
          </div>
        </section>
      )}

      {/* ── 共享资源 ── */}
      {resources.length > 0 && (
        <section className="rail-section">
          <div className="rail-head">
            <span>共享资源</span>
            <span className="rail-count">{resources.length}</span>
          </div>
          <div className="file-list">
            {resources.map((r) => (
              <div key={r.id} className="file-row" title={r.uri}>
                <span className="file-icon">📎</span>
                <span className="file-main">
                  <span className="file-name">{compact(r.label || r.uri, 22)}</span>
                  <span className="file-sub">{r.kind || '资源'}</span>
                </span>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* ── 决策卡(知识库) ── */}
      <section className="rail-section">
        <div className="rail-head">
          <span>📚 知识库</span>
          <span className="rail-count">{knowledge.length} 张</span>
        </div>
        <div className="knowledge-list">
          {knowledge.map((k) => {
            const open = openKnowledgeId === k.id;
            const sections = [
              { label: '结论', body: k.conclusion },
              { label: '关键依据', body: k.evidence },
              { label: '风险 / 取舍', body: k.risks },
              { label: '下一步', body: k.next },
            ].filter((s) => s.body);
            return (
              <div key={k.id} className="knowledge-card">
                <button className="knowledge-row" onClick={() => onToggleKnowledge(k.id)}>
                  <span className="knowledge-title">{compact(k.title, 16)}</span>
                  <span className="knowledge-meta">
                    {k.usedCount > 0 ? `被引用 ${k.usedCount} 次 · ` : ''}
                    {sessionTime(k.createdAt)} {open ? '▾' : '▸'}
                  </span>
                </button>
                {open && (
                  <div className="knowledge-body">
                    {sections.map((s, i) => (
                      <div key={s.label} className={`summary-msg-section sc-${i % 4}`}>
                        <span className="summary-msg-label">{s.label}</span>
                        <span className="summary-msg-body">{s.body}</span>
                      </div>
                    ))}
                    {k.participants.length > 0 && (
                      <div className="knowledge-participants">
                        参与:{k.participants.join('、')}
                      </div>
                    )}
                    <button
                      className="toolbar-btn tiny danger"
                      disabled={knowledgeBusyId === k.id || !bridgeReady}
                      onClick={() => onRemoveKnowledge(k.id)}
                    >
                      {knowledgeBusyId === k.id ? '删除中…' : '删除这张卡'}
                    </button>
                  </div>
                )}
              </div>
            );
          })}
          {!knowledge.length && (
            <div className="empty-copy compact-empty">
              已保存的结论和决策卡会显示在这里。
            </div>
          )}
        </div>
      </section>
    </aside>
  );
}
