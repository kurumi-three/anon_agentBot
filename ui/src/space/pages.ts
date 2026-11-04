/**
 * 内置页面的文案与图标。
 *
 * 单独放在这里而不是组件文件里：外壳（侧栏、顶栏）只需要这份纯数据，
 * 而页面实现要导入组件——放在一起会形成组件层的循环依赖。
 */
export type SpacePage = 'dashboard' | 'workspace' | 'tasks' | 'archive' | 'usage';

export const spacePages: Record<SpacePage, { title: string; description: string }> = {
  dashboard: { title: '概览', description: '看看最近的工作，也给桌宠一个新委托。' },
  workspace: { title: '工作台', description: '跟进执行过程，继续讨论与交付。' },
  tasks: { title: '任务计划', description: '安排新工作，查看计划与待办。' },
  archive: { title: '全部记录', description: '查找历史会话、交付与验收记录。' },
  usage: { title: '用量统计', description: '看模型调用的 token 消耗与估算花费。' },
};