/**
 * 内置功能的页面注册。
 *
 * 内置页面走与将来插件相同的接口：声明 id、标题、侧栏分组与顺序，
 * 页面主体通过 `render(context)` 交给外壳。外壳不再按页面 id 写条件分支。
 *
 * 工作台与全部记录复用外壳组装的会话主体，并声明会话同步生命周期。
 */
import type { ReactNode } from 'react';
import type { AgentSessionCard, Snapshot } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { Dashboard } from '../components/Dashboard';
import { TasksPage } from '../components/TasksPage';
import { UsagePage } from '../components/UsagePage';
import { spacePages } from './pages';
import { createSpaceRegistry, type SpaceRegistry } from './registry';

/** 外壳交给页面的上下文：只含页面需要的读模型与动作，不含内部状态。 */
export interface SpacePagesContext {
  conversation: ReactNode;
  bridge: TaskBridgeClient | null;
  snapshot: Snapshot;
  sessions: AgentSessionCard[];
  attentionCount: number;
  reviewCount: number;
  /** 聚焦主输入框（概览页的「新对话」入口）。 */
  focusComposer: () => void;
  /** 选中并跟随某个会话；由外壳决定是否切到工作台。 */
  openSession: (id: string) => void;
  openAttention: () => void;
  openReview: () => void;
  navigate: (page: string) => void;
  startTask: (id: string) => void;
  stopTask: (id: string) => void;
  removeTask: (id: string) => void;
  openTaskDialog: () => void;
  /** 打开管理后台（默认分区）。 */
  openSettings: () => void;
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
    group: 'primary',
    order: 20,
    badge: 'tasks',
    render: (context) => (
      <TasksPage
        tasks={context.snapshot.tasks}
        ready={Boolean(context.bridge)}
        onStart={context.startTask}
        onStop={context.stopTask}
        onRemove={context.removeTask}
        onCreate={context.openTaskDialog}
      />
    ),
  });

  registry.registerPage({
    id: 'archive',
    title: spacePages.archive.title,
    description: spacePages.archive.description,
    icon: 'archive',
    group: 'secondary',
    order: 10,
    layout: 'conversation',
    render: context => context.conversation,
  });

  registry.registerPage({
    id: 'dashboard',
    title: spacePages.dashboard.title,
    description: spacePages.dashboard.description,
    icon: 'dashboard',
    group: 'more',
    order: 10,
    render: (context) => (
      <Dashboard
        bridge={context.bridge}
        snapshot={context.snapshot}
        sessions={context.sessions}
        attentionCount={context.attentionCount}
        reviewCount={context.reviewCount}
        onCreate={context.focusComposer}
        onSession={context.openSession}
        onAttention={context.openAttention}
        onReview={context.openReview}
        onTasks={() => context.navigate('tasks')}
        onArchive={() => context.navigate('archive')}
      />
    ),
  });

  registry.registerPage({
    id: 'usage',
    title: spacePages.usage.title,
    description: spacePages.usage.description,
    icon: 'usage',
    group: 'more',
    order: 20,
    render: (context) => (
      <UsagePage bridge={context.bridge} onOpenSettings={context.openSettings} />
    ),
  });

  // 设置分区：第一个注册的成为侧栏「设置」的落点，与改造前一致。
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
