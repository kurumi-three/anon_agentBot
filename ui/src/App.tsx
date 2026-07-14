import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { connectTaskBridge, TaskBridgeClient } from './bridge';
import type { Helper, LinkedMember, Selection, Snapshot, Task } from './types';
import { setupPhaser, OfficeScene } from './game/office-scene';
import type Phaser from 'phaser';

type TimelineItem = {
  title: string;
  detail: string;
  tone?: 'idle' | 'active' | 'done' | 'error';
};

const emptySnapshot: Snapshot = { helpers: [], tasks: [] };

function compact(text: string | undefined, limit: number): string {
  const value = (text || '').replace(/\s+/g, ' ').trim();
  if (value.length <= limit) return value;
  return value.slice(0, Math.max(0, limit - 3)) + '...';
}

function initial(name: string | undefined): string {
  const value = Array.from((name || '桌宠').trim());
  return (value[0] || '宠').toUpperCase();
}


function taskIsRunning(task: Task): boolean {
  return Boolean(task.running || task.status === 'running');
}

function taskLabel(task: Task): string {
  if (taskIsRunning(task)) return '处理中';
  if (task.status === 'done') return '完成';
  if (task.status === 'error') return '异常';
  return '待处理';
}

function taskTone(task: Task): 'pending' | 'running' | 'done' | 'error' {
  if (taskIsRunning(task)) return 'running';
  if (task.status === 'done') return 'done';
  if (task.status === 'error') return 'error';
  return 'pending';
}

function taskPhase(task: Task): string {
  const linked = task.linkedMembers?.length || 0;
  if (!linked) return '等待桌宠靠近';
  if (taskIsRunning(task)) return linked > 1 ? '协作处理中' : '单独处理中';
  if (task.status === 'done') return '等待查看结果';
  if (task.status === 'error') return '需要重新处理';
  return linked > 1 ? '可协作处理' : '可开始处理';
}

function linkedNames(task: Task): string {
  const linked = task.linkedMembers || [];
  if (!linked.length) return '还没有桌宠接手';
  return linked.map((member) => member.name).join('、');
}

const pixelPetSprites = [
  './room-assets/pixel-pets/char_0.png',
  './room-assets/pixel-pets/char_1.png',
  './room-assets/pixel-pets/char_2.png',
  './room-assets/pixel-pets/char_3.png',
  './room-assets/pixel-pets/char_4.png',
  './room-assets/pixel-pets/char_5.png',
];

function pixelPetForHelper(helper: Helper, allHelpers: Helper[]): string {
  const index = allHelpers.findIndex((h) => h.id === helper.id);
  return pixelPetSprites[(index >= 0 ? index : 0) % pixelPetSprites.length];
}

function helperAvatar(helper: Helper, sizeClass = '', allHelpers: Helper[] = []) {
  const style = { '--pet-color': helper.tint || '#7aa7ff' } as CSSProperties;
  if (helper.avatarUrl) {
    return (
      <span className={`pet-avatar with-image ${sizeClass}`} style={style}>
        <img src={helper.avatarUrl} alt="" />
      </span>
    );
  }
  const sprite = pixelPetForHelper(helper, allHelpers);
  return (
    <span className={`pet-avatar pixel-sprite ${sizeClass}`} style={style}>
      <span className="pixel-sprite-frame" style={{ backgroundImage: `url(${sprite})` }} />
    </span>
  );
}

function timelineForTask(task: Task): TimelineItem[] {
  const linked = task.linkedMembers || [];
  const items: TimelineItem[] = [
    {
      title: '目标已放入房间',
      detail: task.desc ? compact(task.desc, 86) : '等待补充目标、边界和期望结果。',
      tone: 'done',
    },
  ];

  if (linked.length) {
    items.push({
      title: linked.length > 1 ? '桌宠已在同一目标旁协作' : '桌宠已接手',
      detail: linkedNames(task),
      tone: 'done',
    });
  } else {
    items.push({
      title: '等待桌宠接手',
      detail: '先让桌宠进入房间，再选中桌宠和目标进行链接。',
      tone: 'idle',
    });
  }

  if (taskIsRunning(task)) {
    items.push({
      title: '正在处理',
      detail: linked.length > 1 ? '多个桌宠正在围绕同一个目标推进。' : '桌宠正在处理当前目标。',
      tone: 'active',
    });
  } else if (task.status === 'done') {
    items.push({
      title: '结果已生成',
      detail: task.result ? compact(task.result, 110) : '目标完成，但还没有结果摘要。',
      tone: 'done',
    });
  } else if (task.status === 'error') {
    items.push({
      title: '处理异常',
      detail: task.result ? compact(task.result, 110) : '目标处理失败，等待重新处理。',
      tone: 'error',
    });
  } else {
    items.push({
      title: '等待开始',
      detail: linked.length ? '点击开始后，桌宠会在房间里围绕这个目标工作。' : '先让至少一个桌宠接手这个目标。',
      tone: 'idle',
    });
  }

  return items;
}

function linkedMemberChip(member: LinkedMember) {
  const style = { '--pet-color': member.tint || '#7aa7ff' } as CSSProperties;
  return (
    <span key={member.id} className="linked-chip" style={style}>
      <span className="linked-dot" />
      {compact(member.name, 10)}
    </span>
  );
}

export function App() {
  const phaserHostRef = useRef<HTMLDivElement | null>(null);
  const gameRef = useRef<Phaser.Game | null>(null);
  const sceneRef = useRef<OfficeScene | null>(null);
  const [bridge, setBridge] = useState<TaskBridgeClient | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot>(emptySnapshot);
  const [selection, setSelection] = useState<Selection>(null);
  const [selectedHelperId, setSelectedHelperId] = useState<string | null>(null);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState('');
  const [draftDesc, setDraftDesc] = useState('');
  const [message, setMessage] = useState('连接中...');

  const applySnapshot = useCallback((next: Snapshot) => {
    setSnapshot(next);
    return next;
  }, []);

  const runAction = useCallback(
    async (action: () => Promise<Snapshot>) => {
      const next = await action();
      applySnapshot(next);
      return next;
    },
    [applySnapshot],
  );

  const refresh = useCallback(async () => {
    if (!bridge) return;
    const next = await bridge.snapshot();
    applySnapshot(next);
    setMessage('房间状态已刷新');
  }, [applySnapshot, bridge]);

  useEffect(() => {
    let disposed = false;
    connectTaskBridge().then(async (client) => {
      if (disposed) return;
      setBridge(client);
      setMessage(client.native ? '已连接 Python' : '浏览器预览模式');
      const next = await client.snapshot();
      if (!disposed) applySnapshot(next);
    });
    return () => {
      disposed = true;
    };
  }, [applySnapshot]);

  useEffect(() => {
    if (!bridge || !snapshot.tasks.some((task) => taskIsRunning(task))) return;
    const timer = window.setInterval(() => {
      void bridge.snapshot().then((next) => applySnapshot(next));
    }, 1500);
    return () => window.clearInterval(timer);
  }, [applySnapshot, bridge, snapshot.tasks]);

  const selectedHelper = useMemo(
    () => snapshot.helpers.find((helper) => helper.id === selectedHelperId) || null,
    [selectedHelperId, snapshot.helpers],
  );

  const selectedTask = useMemo(
    () => snapshot.tasks.find((task) => task.id === selectedTaskId) || null,
    [selectedTaskId, snapshot.tasks],
  );

  const activeTask =
    selectedTask || snapshot.tasks.find((task) => taskIsRunning(task)) || snapshot.tasks[0] || null;
  const placedHelpers = snapshot.helpers.filter((helper) => helper.canvasPos).length;
  const runningTasks = snapshot.tasks.filter((task) => taskIsRunning(task)).length;
  const linkedTotal = snapshot.tasks.reduce((total, task) => total + (task.linkedMembers?.length || 0), 0);

  const selectHelper = useCallback((id: string) => {
    setSelectedHelperId(id);
    setSelection({ type: 'helper', id });
  }, []);

  const selectTask = useCallback((id: string) => {
    setSelectedTaskId(id);
    setSelection({ type: 'task', id });
  }, []);

  const ensureHelperInRoom = useCallback(
    async (id: string) => {
      if (!bridge) return null;
      const helper = snapshot.helpers.find((item) => item.id === id);
      if (!helper) return null;
      if (helper.canvasPos) return snapshot;
      const index = snapshot.helpers.findIndex((item) => item.id === id);
      const next = await bridge.saveNodePosition(`helper:${id}`, 20 + index * 8, 52);
      applySnapshot(next);
      return next;
    },
    [applySnapshot, bridge, snapshot],
  );

  const placeHelperInRoom = useCallback(
    async (id: string) => {
      await ensureHelperInRoom(id);
      selectHelper(id);
      setMessage('桌宠已进入房间');
    },
    [ensureHelperInRoom, selectHelper],
  );

  const removeHelperFromRoom = useCallback(
    async (id: string) => {
      if (!bridge) return;
      await runAction(() => bridge.removeNodePosition(`helper:${id}`));
      if (selectedHelperId === id) {
        setSelectedHelperId(null);
        setSelection(null);
      }
      setMessage('桌宠已离开房间，已有目标关系仍保留');
    },
    [bridge, runAction, selectedHelperId],
  );

  const attachHelperToTask = useCallback(
    async (helperId: string, taskId: string) => {
      if (!bridge) return;
      await ensureHelperInRoom(helperId);
      const next = await bridge.attachHelperToTask(helperId, taskId);
      applySnapshot(next);
      setSelectedHelperId(helperId);
      setSelectedTaskId(taskId);
      setSelection({ type: 'task', id: taskId });
      setMessage('桌宠已接手目标');
    },
    [applySnapshot, bridge, ensureHelperInRoom],
  );

  const attachSelected = useCallback(async () => {
    if (!selectedHelperId || !selectedTaskId) {
      setMessage('需要先选择一个桌宠和一个目标');
      return;
    }
    await attachHelperToTask(selectedHelperId, selectedTaskId);
  }, [attachHelperToTask, selectedHelperId, selectedTaskId]);

  const createTask = useCallback(async () => {
    if (!bridge) return;
    const title = draftTitle.trim();
    const desc = draftDesc.trim();
    if (!title && !desc) {
      setMessage('先写一个目标');
      return;
    }
    const oldIds = new Set(snapshot.tasks.map((task) => task.id));
    const next = await bridge.createTask(title, desc);
    applySnapshot(next);
    const created = next.tasks.find((task) => !oldIds.has(task.id)) || next.tasks[next.tasks.length - 1];
    if (created) {
      setSelectedTaskId(created.id);
      setSelection({ type: 'task', id: created.id });
    }
    setDraftTitle('');
    setDraftDesc('');
    setMessage('目标已放入房间');
  }, [applySnapshot, bridge, draftDesc, draftTitle, snapshot.tasks]);

  const startTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      const task = snapshot.tasks.find((item) => item.id === taskId);
      if (!task?.linkedMembers?.length) {
        setMessage('先让至少一个桌宠接手这个目标');
        return;
      }
      await runAction(() => bridge.startTask(taskId));
      setMessage('目标开始处理');
    },
    [bridge, runAction, snapshot.tasks],
  );

  const stopTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      await runAction(() => bridge.stopTask(taskId));
      setMessage('已请求暂停处理');
    },
    [bridge, runAction],
  );

  const editHelper = useCallback(
    async (id: string) => {
      if (!bridge) return;
      await runAction(() => bridge.editHelper(id));
      setMessage('桌宠配置已更新');
    },
    [bridge, runAction],
  );

  const addHelper = useCallback(async () => {
    if (!bridge) return;
    await runAction(() => bridge.addHelper());
    setMessage('桌宠列表已更新');
  }, [bridge, runAction]);

  const placedHelperList = snapshot.helpers.filter((helper) => helper.canvasPos);

  // —— Phaser 办公室:挂载一次,snapshot 变化时把状态喂给场景 ——
  const selectHelperRef = useRef(selectHelper);
  selectHelperRef.current = selectHelper;

  useEffect(() => {
    const host = phaserHostRef.current;
    if (!host || gameRef.current) return;
    const { game, scene } = setupPhaser(host, {
      onAgentSelect: (helperId) => {
        if (helperId) {
          selectHelperRef.current(helperId);
        } else {
          setSelection(null);
          setSelectedHelperId(null);
        }
      },
    });
    gameRef.current = game;
    sceneRef.current = scene;
    return () => {
      game.destroy(true);
      gameRef.current = null;
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => {
    const placed = snapshot.helpers.filter((helper) => helper.canvasPos);
    sceneRef.current?.syncAgents(placed, snapshot.tasks);
  }, [snapshot]);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <div className="brand">桌宠房间</div>
          <div className="brand-sub">把桌宠放进场景，再给它们一个目标</div>
        </div>
        <div className="summary">
          {message} · {placedHelpers} 个桌宠在房间 · {snapshot.tasks.length} 个目标
        </div>
        <div className="topbar-spacer" />
        <button className="toolbar-btn" onClick={refresh} disabled={!bridge}>
          刷新
        </button>
        <button className="toolbar-btn" onClick={addHelper} disabled={!bridge}>
          新增桌宠
        </button>
      </header>

      <aside className="left-panel">
        <section className="panel-section hero-section">
          <div className="room-label">Agent Office</div>
          <h1>像素办公室,桌宠按状态走位。</h1>
          <p>接手任务的桌宠会走到工位开工,多人任务进会议室讨论,空闲的在咖啡区晃悠。滚轮缩放,WASD/方向键平移,点小人跟随。</p>
        </section>

        <section className="panel-section">
          <div className="section-head">
            <span>桌宠入口</span>
            <span className="section-count">{snapshot.helpers.length}</span>
          </div>
          <div className="helper-list">
            {snapshot.helpers.map((helper) => (
              <div
                key={helper.id}
                className={`helper-row ${selectedHelperId === helper.id ? 'active' : ''}`}
                onClick={() => selectHelper(helper.id)}
              >
                {helperAvatar(helper, '', snapshot.helpers)}
                <span className="helper-text">
                  <span className="helper-name">{compact(helper.name, 20)}</span>
                  <span className="helper-sub">{compact(helper.persona || '通用任务助手', 32)}</span>
                </span>
                <button
                  className="row-action"
                  onClick={(event) => {
                    event.stopPropagation();
                    void placeHelperInRoom(helper.id);
                  }}
                >
                  入房间
                </button>
              </div>
            ))}
            {!snapshot.helpers.length && <div className="empty-copy">还没有桌宠。先新增一个桌宠能力。</div>}
          </div>
        </section>

        <section className="panel-section">
          <div className="section-head">下达目标</div>
          <div className="task-form">
            <input
              value={draftTitle}
              onChange={(event) => setDraftTitle(event.target.value)}
              placeholder="目标标题，例如：整理本地模型接入方案"
            />
            <textarea
              value={draftDesc}
              onChange={(event) => setDraftDesc(event.target.value)}
              placeholder="目标、边界、期望结果。这里写给桌宠看。"
            />
            <button className="toolbar-btn primary full" onClick={createTask} disabled={!bridge}>
              放进房间
            </button>
          </div>
        </section>

        <section className="panel-section">
          <div className="section-head">
            <span>目标列表</span>
            <span className="section-count">{snapshot.tasks.length}</span>
          </div>
          <div className="task-list">
            {snapshot.tasks.map((task) => (
              <div
                key={task.id}
                className={`task-row ${selectedTaskId === task.id ? 'active' : ''}`}
                onClick={() => selectTask(task.id)}
              >
                <span className={`state-pill ${taskTone(task)}`}>{taskLabel(task)}</span>
                <span className="task-row-text">
                  <span className="task-row-title">{compact(task.title || '未命名目标', 18)}</span>
                  <span className="task-row-sub">{linkedNames(task)}</span>
                </span>
              </div>
            ))}
            {!snapshot.tasks.length && <div className="empty-copy">还没有目标。在上面写一个。</div>}
          </div>
        </section>

        <section className="panel-section">
          <div className="section-head">接手方式</div>
          <button
            className="toolbar-btn primary full"
            onClick={attachSelected}
            disabled={!bridge || !selectedHelperId || !selectedTaskId}
          >
            让选中桌宠接手目标
          </button>
          <div className="hint">先选一只桌宠和一个目标,让它接手;开始处理后它会走到工位开工,多人任务会进会议室。</div>
        </section>
      </aside>

      <main className="room-panel">
        <div className="scene-toolbar">
          <span>办公室</span>
          <strong>
            {runningTasks
              ? `${runningTasks} 个目标处理中`
              : placedHelperList.length
                ? `${placedHelperList.length} 只桌宠在办公室`
                : '等待桌宠入驻'}
          </strong>
        </div>
        <div className="office-phaser" ref={phaserHostRef} />
      </main>

      <aside className="right-panel">
        <section className="panel-section">
          <div className="section-head">观察台</div>
          {!selection && (
            <div className="empty-copy">选中房间里的桌宠或目标提示，右侧会显示当前状态。</div>
          )}

          {selection?.type === 'helper' && selectedHelper && (
            <div className="inspect">
              <div className="inspect-pet-head">
                {helperAvatar(selectedHelper, 'large', snapshot.helpers)}
                <div>
                  <div className="inspect-title">{selectedHelper.name}</div>
                  <div className="inspect-sub">桌宠能力</div>
                </div>
              </div>
              <div className="inspect-body">{selectedHelper.persona || '通用任务助手'}</div>
              <div className="inspect-actions">
                <button className="toolbar-btn" onClick={() => void placeHelperInRoom(selectedHelper.id)}>
                  入房间
                </button>
                <button
                  className="toolbar-btn primary"
                  onClick={() => selectedTaskId && void attachHelperToTask(selectedHelper.id, selectedTaskId)}
                  disabled={!selectedTaskId}
                >
                  接手选中目标
                </button>
                <button className="toolbar-btn" onClick={() => void editHelper(selectedHelper.id)}>
                  编辑
                </button>
                <button className="toolbar-btn" onClick={() => void removeHelperFromRoom(selectedHelper.id)}>
                  离开房间
                </button>
              </div>
            </div>
          )}

          {selection?.type === 'task' && selectedTask && (
            <div className="inspect">
              <div className="task-inspect-head">
                <span className={`state-pill ${taskTone(selectedTask)}`}>{taskLabel(selectedTask)}</span>
                <span>{taskPhase(selectedTask)}</span>
              </div>
              <div className="inspect-title">{selectedTask.title || '未命名目标'}</div>
              <div className="inspect-body">{selectedTask.desc || selectedTask.result || '还没有目标说明。'}</div>
              <div className="linked-strip inspector-linked">
                {(selectedTask.linkedMembers || []).length ? (
                  selectedTask.linkedMembers!.map((member) => linkedMemberChip(member))
                ) : (
                  <span className="empty-chip">未接手</span>
                )}
              </div>
              <div className="inspect-actions">
                <button
                  className="toolbar-btn primary"
                  onClick={() =>
                    selectedTask.running || selectedTask.status === 'running'
                      ? void stopTask(selectedTask.id)
                      : void startTask(selectedTask.id)
                  }
                >
                  {taskIsRunning(selectedTask) ? '暂停处理' : '开始处理'}
                </button>
                <button
                  className="toolbar-btn"
                  onClick={() => selectedHelperId && void attachHelperToTask(selectedHelperId, selectedTask.id)}
                  disabled={!selectedHelperId}
                >
                  让选中桌宠接手
                </button>
              </div>
            </div>
          )}
        </section>

        <section className="panel-section">
          <div className="section-head">执行记录</div>
          {activeTask ? (
            <div className="timeline">
              {timelineForTask(activeTask).map((item, index) => (
                <div key={`${item.title}-${index}`} className={`timeline-item ${item.tone || 'idle'}`}>
                  <span className="timeline-dot" />
                  <div>
                    <div className="timeline-title">{item.title}</div>
                    <div className="timeline-detail">{item.detail}</div>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="empty-copy">下达目标后，这里显示执行过程，不把内容堆成聊天记录。</div>
          )}
        </section>

        <section className="panel-section">
          <div className="section-head">结果</div>
          {activeTask?.result ? (
            <div className={`artifact-card ${activeTask.status === 'error' ? 'error' : ''}`}>
              <div className="artifact-title">{activeTask.status === 'error' ? '异常信息' : '最终结果'}</div>
              <div className="artifact-body">{compact(activeTask.result, 320)}</div>
            </div>
          ) : (
            <div className="empty-copy">目标完成后，结果会显示在这里。</div>
          )}
        </section>

        <section className="panel-section">
          <div className="section-head">房间状态</div>
          <div className="metrics">
            <div>
              <span className="metric-value">{runningTasks}</span>
              <span className="metric-label">处理中</span>
            </div>
            <div>
              <span className="metric-value">{linkedTotal}</span>
              <span className="metric-label">接手</span>
            </div>
            <div>
              <span className="metric-value">{snapshot.tasks.filter((task) => task.status === 'done').length}</span>
              <span className="metric-label">完成</span>
            </div>
          </div>
        </section>
      </aside>
    </div>
  );
}
