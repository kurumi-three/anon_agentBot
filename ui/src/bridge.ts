import type { Helper, Snapshot, Task } from './types';

type NativeCallback = (payload: string) => void;

type NativeBridge = {
  snapshot(callback: NativeCallback): void;
  createTask(title: string, desc: string, callback: NativeCallback): void;
  showTask(taskId: string, callback: NativeCallback): void;
  hideTask(taskId: string, callback: NativeCallback): void;
  startTask(taskId: string, callback: NativeCallback): void;
  stopTask(taskId: string, callback: NativeCallback): void;
  spawnHelper(memberId: string, callback: NativeCallback): void;
  attachHelperToTask(memberId: string, taskId: string, callback: NativeCallback): void;
  saveNodePosition(nodeId: string, x: number, y: number, callback: NativeCallback): void;
  removeNodePosition(nodeId: string, callback: NativeCallback): void;
  addHelper(callback: NativeCallback): void;
  editHelper(memberId: string, callback: NativeCallback): void;
};

declare global {
  interface Window {
    qt?: { webChannelTransport: unknown };
    QWebChannel?: new (
      transport: unknown,
      callback: (channel: { objects: { taskBridge: NativeBridge } }) => void,
    ) => void;
  }
}

const sampleHelpers: Helper[] = [
  {
    id: 'helper-general',
    name: '通用桌宠',
    persona: '处理没有明确专业归属的目标，负责把问题拆清楚。',
    tint: '#86b7ff',
    canvasPos: [24, 46],
  },
  {
    id: 'helper-research',
    name: '资料桌宠',
    persona: '查找、整理和对比资料，适合先做上下文收集。',
    tint: '#f2c96b',
    canvasPos: [50, 60],
  },
  {
    id: 'helper-execute',
    name: '执行桌宠',
    persona: '推进明确目标，并在完成后反馈结果和风险。',
    tint: '#74c69d',
    canvasPos: [72, 40],
  },
];

let sampleTasks: Task[] = [];

function parseSnapshot(payload: string): Snapshot {
  try {
    const parsed = JSON.parse(payload || '{}') as Snapshot;
    return {
      helpers: Array.isArray(parsed.helpers) ? parsed.helpers : [],
      tasks: Array.isArray(parsed.tasks) ? parsed.tasks : [],
    };
  } catch {
    return { helpers: [], tasks: [] };
  }
}

function asJson(snapshot: Snapshot): string {
  return JSON.stringify(snapshot);
}

function createMockBridge(): NativeBridge {
  const snapshot = () => asJson({ helpers: sampleHelpers, tasks: sampleTasks });

  return {
    snapshot(callback) {
      callback(snapshot());
    },
    createTask(title, desc, callback) {
      sampleTasks = [
        ...sampleTasks,
        {
          id: `task-${Date.now()}`,
          title: title || '未命名目标',
          desc,
          status: 'pending',
          linkedCount: 0,
          linkedMembers: [],
          onDesktop: false,
          loaded: false,
          running: false,
        },
      ];
      callback(snapshot());
    },
    showTask(_taskId, callback) {
      callback(snapshot());
    },
    hideTask(taskId, callback) {
      sampleTasks = sampleTasks.map((task) =>
        task.id === taskId ? { ...task, onDesktop: false } : task,
      );
      callback(snapshot());
    },
    startTask(taskId, callback) {
      sampleTasks = sampleTasks.map((task) =>
        task.id === taskId ? { ...task, running: true, status: 'running' } : task,
      );
      callback(snapshot());
    },
    stopTask(taskId, callback) {
      sampleTasks = sampleTasks.map((task) =>
        task.id === taskId ? { ...task, running: false, status: 'pending' } : task,
      );
      callback(snapshot());
    },
    spawnHelper(memberId, callback) {
      const helper = sampleHelpers.find((item) => item.id === memberId);
      if (helper && !helper.canvasPos) {
        const index = sampleHelpers.findIndex((item) => item.id === memberId);
        helper.canvasPos = [20 + index * 8, 52];
      }
      callback(snapshot());
    },
    attachHelperToTask(memberId, taskId, callback) {
      const helper = sampleHelpers.find((item) => item.id === memberId);
      if (helper) {
        sampleTasks = sampleTasks.map((task) => {
          if (task.id !== taskId) return task;
          const existing = task.linkedMembers ?? [];
          if (existing.some((item) => item.id === memberId)) return task;
          const linkedMembers = [
            ...existing,
            { id: helper.id, name: helper.name, tint: helper.tint },
          ];
          return { ...task, linkedMembers, linkedCount: linkedMembers.length };
        });
      }
      callback(snapshot());
    },
    saveNodePosition(nodeId, x, y, callback) {
      const [type, id] = nodeId.split(':');
      if (type === 'helper') {
        const helper = sampleHelpers.find((item) => item.id === id);
        if (helper) helper.canvasPos = [x, y];
      }
      if (type === 'task') {
        sampleTasks = sampleTasks.map((task) =>
          task.id === id ? { ...task, canvasPos: [x, y] } : task,
        );
      }
      callback(snapshot());
    },
    removeNodePosition(nodeId, callback) {
      const [type, id] = nodeId.split(':');
      if (type === 'helper') {
        const helper = sampleHelpers.find((item) => item.id === id);
        if (helper) helper.canvasPos = null;
      }
      if (type === 'task') {
        sampleTasks = sampleTasks.map((task) =>
          task.id === id ? { ...task, canvasPos: null } : task,
        );
      }
      callback(snapshot());
    },
    addHelper(callback) {
      callback(snapshot());
    },
    editHelper(_memberId, callback) {
      callback(snapshot());
    },
  };
}

export type TaskBridgeClient = {
  native: boolean;
  snapshot(): Promise<Snapshot>;
  createTask(title: string, desc: string): Promise<Snapshot>;
  showTask(taskId: string): Promise<Snapshot>;
  hideTask(taskId: string): Promise<Snapshot>;
  startTask(taskId: string): Promise<Snapshot>;
  stopTask(taskId: string): Promise<Snapshot>;
  spawnHelper(memberId: string): Promise<Snapshot>;
  attachHelperToTask(memberId: string, taskId: string): Promise<Snapshot>;
  saveNodePosition(nodeId: string, x: number, y: number): Promise<Snapshot>;
  removeNodePosition(nodeId: string): Promise<Snapshot>;
  addHelper(): Promise<Snapshot>;
  editHelper(memberId: string): Promise<Snapshot>;
};

function wrapBridge(nativeBridge: NativeBridge, native: boolean): TaskBridgeClient {
  const call = (
    method: keyof NativeBridge,
    ...args: Array<string | number>
  ): Promise<Snapshot> =>
    new Promise((resolve) => {
      const callback = (payload: string) => resolve(parseSnapshot(payload));
      (nativeBridge[method] as (...values: Array<string | number | NativeCallback>) => void)(
        ...args,
        callback,
      );
    });

  return {
    native,
    snapshot: () => call('snapshot'),
    createTask: (title, desc) => call('createTask', title, desc),
    showTask: (taskId) => call('showTask', taskId),
    hideTask: (taskId) => call('hideTask', taskId),
    startTask: (taskId) => call('startTask', taskId),
    stopTask: (taskId) => call('stopTask', taskId),
    spawnHelper: (memberId) => call('spawnHelper', memberId),
    attachHelperToTask: (memberId, taskId) => call('attachHelperToTask', memberId, taskId),
    saveNodePosition: (nodeId, x, y) => call('saveNodePosition', nodeId, x, y),
    removeNodePosition: (nodeId) => call('removeNodePosition', nodeId),
    addHelper: () => call('addHelper'),
    editHelper: (memberId) => call('editHelper', memberId),
  };
}

export function connectTaskBridge(): Promise<TaskBridgeClient> {
  return new Promise((resolve) => {
    if (window.qt?.webChannelTransport && window.QWebChannel) {
      new window.QWebChannel(window.qt.webChannelTransport, (channel) => {
        resolve(wrapBridge(channel.objects.taskBridge, true));
      });
      return;
    }
    resolve(wrapBridge(createMockBridge(), false));
  });
}
