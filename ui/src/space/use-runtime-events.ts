import { useEffect, useReducer } from 'react';
import type { TaskBridgeClient } from '../bridge';
import { emptyLiveRuns, runtimeEventReducer } from '../lib/derive';

const controlMessages: Record<string, string> = {
  'discussion.paused': '协作已在安全检查点暂停',
  'discussion.resumed': '协作已继续',
  'discussion.instruction.applied': '新要求已进入当前协作',
  'discussion.agent.retrying': '正在让指定能力帮手补充一轮',
  'discussion.reconverging': '主桌宠正在重新整理交付',
  'agent.evaluation.started': '已开始验收',
  'agent.evaluation.updated': '验收结论已更新',
};

/** Runtime events animate the UI; persisted session details remain authoritative. */
export function useRuntimeEvents(bridge: TaskBridgeClient | null, onNotice: (message: string) => void) {
  const [liveRuns, dispatchLiveRun] = useReducer(runtimeEventReducer, emptyLiveRuns);
  useEffect(() => {
    if (!bridge) return;
    return bridge.subscribeAgentEvents(event => {
      if (event.type.startsWith('agent.runtime.')) dispatchLiveRun(event);
      if (controlMessages[event.type]) onNotice(controlMessages[event.type]);
    });
  }, [bridge, onNotice]);
  return liveRuns;
}
