import type { AgentSessionCard } from '../types';

export type ComposerMode =
  | 'discussion' // 进行中多 Agent 协作：工具行 + 追加要求
  | 'agent-live' // 桌宠执行中：追加要求、暂停与继续
  | 'continue' // 单 Agent 已结束:续问
  | 'archived' // 已归档多 Agent：重新放回委托箱
  | 'blocked' // 进行中但控制器不可用
  | 'none';

// 输入区：按会话运行状态切换操作。
export function Composer(props: {
  mode: ComposerMode;
  card: AgentSessionCard | null;
  // discussion
  discussionDraft: string;
  onDiscussionDraft: (value: string) => void;
  discussionTarget: string;
  onDiscussionTarget: (value: string) => void;
  onSendInstruction: () => void;
  onTogglePause: () => void;
  onReconverge: () => void;
  controlBusy: string | null;
  pendingControlCount: number;
  // continue
  continueDraft: string;
  onContinueDraft: (value: string) => void;
  onContinue: () => void;
  continueBusy: boolean;
  // archived
  onRetryAsTask: () => void;
  retryBusy: boolean;
}) {
  const {
    mode,
    card,
    discussionDraft,
    onDiscussionDraft,
    discussionTarget,
    onDiscussionTarget,
    onSendInstruction,
    onTogglePause,
    onReconverge,
    controlBusy,
    pendingControlCount,
    continueDraft,
    onContinueDraft,
    onContinue,
    continueBusy,
    onRetryAsTask,
    retryBusy,
  } = props;

  if (mode === 'none' || !card) return null;

  if (mode === 'blocked') {
    return (
      <footer className="composer">
        <div className="composer-hint warning">
          当前任务控制暂时不可用，可查看进度或停止执行。
        </div>
      </footer>
    );
  }

  if (mode === 'archived') {
    return (
      <footer className="composer">
        <div className="composer-hint archived">
          <span>这场会话已归档。想基于现有记录重新开始？</span>
          <button className="toolbar-btn tiny" onClick={onRetryAsTask} disabled={retryBusy}>
            {retryBusy ? '放回中…' : '重新放回委托箱'}
          </button>
        </div>
      </footer>
    );
  }

  if (mode === 'continue') {
    return (
      <footer className="composer">
        <form
          className="composer-form"
          onSubmit={(e) => {
            e.preventDefault();
            onContinue();
          }}
        >
          <textarea
            value={continueDraft}
            onChange={(e) => onContinueDraft(e.target.value)}
            placeholder="补充下一步、修正方向，或让桌宠继续处理…(Ctrl+Enter 发送)"
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                onContinue();
              }
            }}
          />
          <button
            className="toolbar-btn primary send-btn"
            type="submit"
            disabled={continueBusy || !continueDraft.trim()}
          >
            {continueBusy ? '发送中…' : '发送'}
          </button>
        </form>
      </footer>
    );
  }

  // Live controls share the same durable Inbox for pet tasks and old discussions.
  const single = mode === 'agent-live';
  const paused = ['pausing', 'paused'].includes(card.status);
  return (
    <footer className="composer">
      <div className="composer-tools">
        <button
          className="tool-chip"
          onClick={onTogglePause}
          disabled={Boolean(controlBusy)}
          title={paused ? '继续执行' : '等待当前模型请求或工具操作结束后暂停'}
        >
          {controlBusy === 'pause'
            ? '⏸ 请求中…'
            : controlBusy === 'resume'
              ? '▶ 请求中…'
              : paused
                ? '▶ 继续执行'
                : '⏸ 暂停'}
        </button>
        {!single && <button
          className="tool-chip"
          onClick={onReconverge}
          disabled={Boolean(controlBusy)}
          title="让主桌宠根据当前内容重新整理交付"
        >
          {controlBusy === 'reconverge' ? '🎯 请求中…' : '🎯 重新整理交付'}
        </button>}
        {!single && <label className="tool-target">
          <span>发送给</span>
          <select
            value={discussionTarget}
            onChange={(e) => onDiscussionTarget(e.target.value)}
            disabled={Boolean(controlBusy)}
          >
            <option value="coordinator">主桌宠（统一交付）</option>
            <option value="all">所有能力帮手</option>
            {card.participants.map((p) => (
              <option key={p.id} value={p.id}>
                @{p.name || p.id}
              </option>
            ))}
          </select>
        </label>}
        {pendingControlCount > 0 && (
          <span className="pending-chip">已收到 {pendingControlCount} 条指令，等待处理</span>
        )}
      </div>
      {single && <div className="composer-hint" role="status">
        {card.status === 'paused'
          ? '已暂停。可以先补充要求，点击继续后处理。'
          : card.status === 'pausing'
            ? '准备暂停：等待当前模型请求或工具操作结束，已执行的操作会保留。'
            : '执行中也可追加要求；当前步骤结束后，会按新要求继续处理。'}
      </div>}
      <form
        className="composer-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSendInstruction();
        }}
      >
        <textarea
          value={discussionDraft}
          onChange={(e) => onDiscussionDraft(e.target.value)}
          placeholder={
            paused
              ? '可先补充要求，继续后生效…(Ctrl+Enter 发送)'
              : '追加要求,会在安全检查点生效…(Ctrl+Enter 发送)'
          }
          disabled={Boolean(controlBusy)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              onSendInstruction();
            }
          }}
        />
        <button
          className="toolbar-btn primary send-btn"
          type="submit"
          disabled={Boolean(controlBusy) || !discussionDraft.trim()}
        >
          {controlBusy === 'append' ? '发送中…' : '发送'}
        </button>
      </form>
    </footer>
  );
}
