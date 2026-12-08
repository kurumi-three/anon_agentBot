import { useCallback, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Snapshot, TaskContract } from '../types';

interface TaskActionsOptions {
  bridge: TaskBridgeClient | null;
  snapshot: Snapshot;
  applySnapshot: (snapshot: Snapshot) => Snapshot;
  runAction: (action: () => Promise<Snapshot>) => Promise<Snapshot>;
  setMessage: (message: string) => void;
  setView: (page: string) => void;
  onStarted: () => void;
}

export function useTaskActions({ bridge, snapshot, applySnapshot, runAction, setMessage, setView, onStarted }: TaskActionsOptions) {
  const submitLock = useRef(false);
  const planLock = useRef(false);
  const [taskDialogOpen, setTaskDialogOpen] = useState(false);
  const [taskDialogBusy, setTaskDialogBusy] = useState(false);
  const [taskDialogError, setTaskDialogError] = useState('');
  const [planTaskId, setPlanTaskId] = useState<string | null>(null);
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState('');
  const planTask = snapshot.tasks.find((task) => task.id === planTaskId && task.planReview);
  const startTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      const task = snapshot.tasks.find((t) => t.id === taskId);
      if (!task) return;
      if (task.planReview) {
        setPlanError(''); setPlanTaskId(taskId); return;
      }
      try { await runAction(() => bridge.startTask(taskId)); }
      catch { setMessage('启动结果未确认，请查看委托列表后再重试。'); return; }
      onStarted();
      setMessage('桌宠已开始执行委托');
    },
    [bridge, runAction, snapshot.tasks, onStarted, setMessage],
  );

  const stopTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      try { await runAction(() => bridge.stopTask(taskId)); }
      catch { setMessage('停止请求失败，请稍后重试。'); return; }
      setMessage('已请求停止');
    },
    [bridge, runAction, setMessage],
  );

  const removeTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      try { await runAction(() => bridge.removeTask(taskId)); }
      catch { setMessage('删除请求失败，请稍后重试。'); return; }
      setMessage('已删除该委托');
    },
    [bridge, runAction, setMessage],
  );
  // New delegations start directly with the pet, without a helper binding.
  const submitTaskDialog = useCallback(
    async (title: string, desc: string, contract: TaskContract, planFirst: boolean,
      runtimeKind: string, workspaceRoot: string, filePreset: string) => {
      if (!bridge || submitLock.current) return false;
      submitLock.current = true;
      let createdId = '';
      setTaskDialogBusy(true);
      setTaskDialogError('');
      try {
        const response = await (planFirst ? bridge.createPlannedTask(title, desc, contract, runtimeKind, workspaceRoot, filePreset)
          : bridge.createConfirmedTask(title, desc, contract, runtimeKind, workspaceRoot, filePreset));
        applySnapshot(response.snapshot);
        if (!response.result.ok || !response.result.taskId) {
          const error = response.result.error || '委托创建失败，请稍后重试';
          setTaskDialogError(error); setMessage(error);
          return false;
        }
        createdId = response.result.taskId;
        setTaskDialogOpen(false);
        if (planFirst) {
          setPlanTaskId(createdId);
          setPlanError('');
          const planned = await bridge.reviewTaskPlan(createdId, 0, 'generate', '');
          applySnapshot(planned.snapshot);
          if (!planned.result.ok) setPlanError(planned.result.error || '生成结果未确认，请核实委托列表');
          setMessage('委托进入规划阶段，批准前不会执行任务');
          return true;
        }
        const next = await bridge.startTask(response.result.taskId);
        applySnapshot(next);
        if (next.tasks.find(task => task.id === createdId)?.status === 'error') {
          setView('tasks'); setMessage('委托已保存，启动失败，可在委托中查看原因。');
          return true;
        }
        onStarted();
        setMessage('委托已交给桌宠，执行进度会在这里更新');
        return true;
      } catch {
        const error = createdId ? '委托已保存，请到「更多 → 委托」核实进度。' : '创建结果未确认，请在委托列表核实后再试。';
        setMessage(error);
        if (createdId && planFirst) setPlanError(error);
        else setTaskDialogError(error);
        return Boolean(createdId);
      } finally {
        submitLock.current = false;
        setTaskDialogBusy(false);
      }
    },
    [applySnapshot, bridge, onStarted, setMessage, setView],
  );

  const openTaskDialog = useCallback(() => {
    setTaskDialogError('');
    setTaskDialogOpen(true);
    setView('tasks');
  }, [setView]);

  const reviewPlan = async (action: 'generate' | 'approve' | 'cancel', feedback: string) => {
    if (!bridge || !planTask?.planReview || planLock.current) return;
    planLock.current = true;
    setPlanBusy(true); setPlanError('');
    try {
      const response = await bridge.reviewTaskPlan(planTask.id, planTask.planReview.revision, action, feedback);
      applySnapshot(response.snapshot);
      if (!response.result.ok) { setPlanError(response.result.error || '操作失败'); return; }
      if (action === 'approve') {
        setPlanTaskId(null); onStarted();
        setMessage('计划已批准，执行结果请查看工作台；工具授权仍单独确认');
      }
    } catch {
      setPlanError('操作结果未确认，请关闭并重新打开计划核实，不要重复批准。');
    } finally { planLock.current = false; setPlanBusy(false); }
  };
  return { startTask, stopTask, removeTask, openTaskDialog, submitTaskDialog, reviewPlan,
    taskDialogOpen, taskDialogBusy, taskDialogError, setTaskDialogOpen,
    planTask, planBusy, planError, setPlanTaskId, setPlanError };
}
