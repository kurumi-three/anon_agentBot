// 桌宠空间的内部运行契约：持久会话与 runtime 事件统一推导成任务状态。
// phase 是内部编排阶段；用户可见文字由 stageActivityLabel 解释。

export type StageCastMember = { id: string; name: string; tint?: string; charIndex: number };

export type StagePhase =
  | 'idle'
  | 'warmup'
  | 'moderating'
  | 'speaking'
  | 'summarizing'
  | 'pausing'
  | 'paused'
  | 'done'
  | 'failed';

export type StageAgentStatus = 'idle' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled';

export type StageAgentState = {
  status: StageAgentStatus;
  childSessionId?: string;
  targetId?: string;
};

export type StageHandoff = {
  id: string;
  sourceMemberId: string | null;
  targetMemberId: string | null;
  status: string;
};

export type StageResource = { id: string };

export type StageSync = {
  phase: StagePhase;
  round: number;
  maxRound: number;
  moderatorReason: string | null;
  activeSpeakerId: string | null;
  activeThinking: boolean;
  speakerMessageId: string | null;
  speakerText: string;
  spokenIds: string[];
  summaryReady: boolean;
  agentStates: Record<string, StageAgentState>;
  handoffs: StageHandoff[];
  resources: StageResource[];
};

export const phaseLabel: Record<StagePhase, string> = {
  idle: '待命',
  warmup: '理解任务中',
  moderating: '安排能力中',
  speaking: '处理中',
  summarizing: '整理交付中',
  pausing: '暂停中',
  paused: '等待继续',
  done: '已完成',
  failed: '失败',
};

export function stageActivityLabel(kind: string, stage: StageSync): string {
  const singleAgent = kind === 'agent' || kind === 'task' || kind === 'chat';
  const waitingForUser = Object.values(stage.agentStates).some(
    (agent) => agent.status === 'waiting',
  );

  if (stage.phase === 'idle') return '待命';
  if (stage.phase === 'warmup') return '理解任务中';
  if (stage.phase === 'moderating') return '主桌宠调度中';
  if (stage.phase === 'speaking') {
    if (waitingForUser) return '等待确认';
    if (stage.activeThinking) return '思考中';
    return kind === 'chat' ? '回复中' : singleAgent ? '执行中' : '讨论中';
  }
  if (stage.phase === 'summarizing') return '主桌宠整理交付中';
  if (stage.phase === 'pausing') return '正在暂停';
  if (stage.phase === 'paused') return '等待继续';
  if (stage.phase === 'done') return '已完成';
  return '失败';
}

// 收敛进度条:没有确定的 maxRound,按 phase + 轮次给一个演出用百分比。
export function phaseProgress(phase: StagePhase, round: number): number {
  if (phase === 'idle') return 0;
  if (phase === 'warmup') return 12;
  if (phase === 'moderating' || phase === 'speaking' || phase === 'pausing' || phase === 'paused') {
    return Math.min(16 + round * 14, 78);
  }
  if (phase === 'summarizing') return 88;
  return 100; // done / failed
}
