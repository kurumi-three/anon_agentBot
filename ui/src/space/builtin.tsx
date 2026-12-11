/**
 * 内置功能的页面注册。
 *
 * 内置页面走与将来插件相同的接口：声明 id、标题、侧栏分组与顺序，
 * 页面主体通过 `render(context)` 交给外壳。外壳不再按页面 id 写条件分支。
 *
 * 工作台与全部记录复用外壳组装的会话主体，并声明会话同步生命周期。
 */
import { lazy, Suspense, type ReactNode } from 'react';
import type { AgentSessionCard, Snapshot } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { spacePages } from './pages';
import { createSpaceRegistry, type SpaceRegistry } from './registry';

// 二级页面按需加载，不进工作台首包。
const CompanionLifePage = lazy(() =>
  import('../components/CompanionLifePage').then(m => ({ default: m.CompanionLifePage })));
const TasksPage = lazy(() =>
  import('../components/TasksPage').then(m => ({ default: m.TasksPage })));

const pageFallback = <div className="page-loading" aria-busy="true">加载中…</div>;

/** 外壳交给页面的上下文：只含页面需要的读模型与动作，不含内部状态。 */
export interface SpacePagesContext {
  conversation: ReactNode;
  bridge: TaskBridgeClient | null;
  snapshot: Snapshot;
  sessions: AgentSessionCard[];
  attentionCount: number;
  /** 聚焦主输入框（概览页的「新对话」入口）。 */
  focusComposer: () => void;
  /** 选中并跟随某个会话；由外壳决定是否切到工作台。 */
  openSession: (id: string) => void;
  openAttention: () => void;
  navigate: (page: string) => void;
  startTask: (id: string) => void;
  stopTask: (id: string) => void;
  removeTask: (id: string) => void;
  openTaskDialog: () => void;
  taskComposer?: ReactNode;
  applySnapshot?: (snapshot: Snapshot) => Snapshot;
  setMessage?: (message: string) => void;
  /** 打开管理后台（可选指定目标分区，如 'soul' 或 'models'）。 */
  openSettings: (page?: string) => void;
}

export function registerBuiltinPages(registry: SpaceRegistry<SpacePagesContext>): void {
  registry.registerPage({
    id: 'workspace',
    title: spacePages.workspace.title,
    description: spacePages.workspace.description,
    icon: 'workspace',
    group: 'primary',
    order: 10,
    badge: 'running',
    layout: 'conversation',
    render: context => context.conversation,
  });

  registry.registerPage({
    id: 'tasks',
    title: spacePages.tasks.title,
    description: spacePages.tasks.description,
    icon: 'tasks',
    group: 'secondary',
    order: 10,
    badge: 'tasks',
    render: (context) => context.taskComposer || (
      <Suspense fallback={pageFallback}>
      <TasksPage
        bridge={context.bridge}
        tasks={context.snapshot.tasks}
        ready={Boolean(context.bridge)}
        onStart={context.startTask}
        onStop={context.stopTask}
        onRemove={context.removeTask}
        onCreate={context.openTaskDialog}
        onOpenSession={context.openSession}
        onApplySnapshot={context.applySnapshot}
        onNotice={context.setMessage}
      />
      </Suspense>
    ),
  });

  registry.registerPage({
    id: 'life',
    title: spacePages.life.title,
    description: spacePages.life.description,
    icon: 'life',
    group: 'more',
    order: 10,
    render: (context) => (
      <Suspense fallback={pageFallback}>
      <CompanionLifePage
        bridge={context.bridge}
        assistantName={context.snapshot.assistant?.name || 'anon'}
        ready={Boolean(context.bridge)}
        onOpenSession={context.openSession}
        onOpenSettings={(page) => context.openSettings(page)}
        onApplySnapshot={context.applySnapshot}
        onNotice={context.setMessage}
      />
      </Suspense>
    ),
  });

  registry.registerPage({
    id: 'archive',
    title: spacePages.archive.title,
    description: spacePages.archive.description,
    icon: 'archive',
    group: 'more',
    order: 20,
    layout: 'conversation',
    render: context => context.conversation,
  });

  // 设置分区：第一个注册的成为侧栏「设置」的落点（默认进通用设置）。
  registry.registerSettingsSection({ id: 'general', title: '通用设置', adminPage: 'general' });
  registry.registerSettingsSection({ id: 'models', title: '模型配置', adminPage: 'models' });
  registry.registerSettingsSection({ id: 'speech', title: '语音', adminPage: 'speech' });
  registry.registerSettingsSection({ id: 'vision', title: '视觉', adminPage: 'vision' });
}
/** Each workspace owns its registry; modules register before or after mounting. */
export function createBuiltinSpaceRegistry(): SpaceRegistry<SpacePagesContext> {
  const registry = createSpaceRegistry<SpacePagesContext>();
  registerBuiltinPages(registry);
  return registry;
}
