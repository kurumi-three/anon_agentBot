export type NavPage = { id: string; label: string };
export type NavSection = { id: string; label: string; pages: NavPage[] };
/** A page an installed official plugin declares (decision 0017); drawn by the core. */
export type PluginPage = {
  id: string; owner: string; group: string; label: string; title: string; description: string;
  settings: string; panels: string[]; statusText: Record<string, string>;
};

export const sections: NavSection[] = [
  { id: 'models', label: '模型', pages: [{ id: 'settings', label: '模型配置' }, { id: 'usage', label: '用量与费用' }] },
  { id: 'workspace', label: '自动化与工作区', pages: [{ id: 'execution', label: '自动化与执行' }, { id: 'projects', label: '项目目录' }] },
  { id: 'memory', label: '记忆', pages: [{ id: 'memories', label: '记忆库' }, { id: 'memory-behavior', label: '自动策略' }] },
  { id: 'plugins', label: '扩展与连接', pages: [{ id: 'plugins', label: '插件与 MCP' }, { id: 'packs', label: '知识包' }] },
  { id: 'pet', label: '桌宠与交互', pages: [{ id: 'appearance', label: '外观' }, { id: 'speech', label: '语音' }, { id: 'vision', label: '视觉与隐私' }] },
  { id: 'system', label: '系统', pages: [{ id: 'diagnostics', label: '服务状态' }, { id: 'logs', label: '运行日志' }, { id: 'data', label: '数据备份' }] },
];

/**
 * The core sections with the installed plugins' pages added to the groups they
 * name (decision 0017). A page naming an unknown group or taking a core page's
 * id is left out; the backend refuses both already. Plugin pages targeting the
 * system ops group are grouped under plugins so "系统" stays strictly ops-only.
 */
export function withPluginPages(pluginPages: PluginPage[], base: NavSection[] = sections): NavSection[] {
  const sectionIds = new Set(base.map(section => section.id));
  const taken = new Set(base.flatMap(section => [section.id, ...section.pages.map(page => page.id)]));
  return base.map(section => ({
    ...section,
    pages: [...section.pages, ...pluginPages
      .filter(page => {
        if (!sectionIds.has(page.group) || taken.has(page.id)) return false;
        const target = page.group === 'system' && sectionIds.has('plugins') ? 'plugins' : page.group;
        return target === section.id;
      })
      .map(page => ({ id: page.id, label: page.label }))],
  }));
}

// 0020: the "工具权限" page is gone; its old links open the system section.
// Legacy manual deliveries and standalone approval-rules routes redirect to execution.
const aliases: Record<string, string> = {
  capabilities: 'system',
  permissions: 'system',
  workspaces: 'projects',
  overview: 'settings',
  coding: 'projects',
  learning: 'memories',
  deliveries: 'execution',
  'approval-rules': 'execution',
  behavior: 'execution',
  recall: 'memory-behavior',
  'conversation-memory': 'memory-behavior',
  privacy: 'vision',
};
export function resolvePage(requested: string | null, nav: NavSection[] = sections): string {
  if (!requested) return 'settings';
  const name = Object.prototype.hasOwnProperty.call(aliases, requested) ? aliases[requested] : requested;
  const group = nav.find(section => section.id === name);
  if (group) return group.pages[0].id;
  return nav.some(section => section.pages.some(page => page.id === name)) ? name : 'settings';
}
export function sectionFor(page: string, nav: NavSection[] = sections) {
  return nav.find(section => section.pages.some(item => item.id === page)) || nav[0];
}
