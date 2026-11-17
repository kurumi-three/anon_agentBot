export type NavPage = { id: string; label: string };
export type NavSection = { id: string; label: string; pages: NavPage[] };
/** A page an installed official plugin declares (decision 0017); drawn by the core. */
export type PluginPage = {
  id: string; owner: string; group: string; label: string; title: string; description: string;
  settings: string; panels: string[]; statusText: Record<string, string>;
};

export const sections: NavSection[] = [
  { id: 'models', label: '模型', pages: [{ id: 'settings', label: '模型配置' }, { id: 'usage', label: '用量与费用' }] },
  { id: 'pet', label: '桌宠', pages: [{ id: 'appearance', label: '外观' }, { id: 'speech', label: '语音' }, { id: 'vision', label: '视觉' }, { id: 'privacy', label: '隐私与免打扰' }, { id: 'behavior', label: '行为与通知' }] },
  { id: 'memory', label: '记忆', pages: [{ id: 'memories', label: '记忆内容' }, { id: 'memory-behavior', label: '自动抽取' }, { id: 'recall', label: '召回设置' }, { id: 'conversation-memory', label: '会话压缩' }, { id: 'packs', label: '参考资料' }, { id: 'learning', label: '学习记录' }] },
  { id: 'plugins', label: '插件市场', pages: [{ id: 'plugins', label: '插件市场' }] },
  { id: 'workspace', label: '工作区', pages: [{ id: 'projects', label: '项目' }, { id: 'deliveries', label: '交付验收' }, { id: 'execution', label: '执行设置' }] },
  { id: 'system', label: '系统', pages: [{ id: 'diagnostics', label: '服务状态' }, { id: 'logs', label: '运行日志' }, { id: 'data', label: '备份' }] },
];

/**
 * The core sections with the installed plugins' pages added to the groups they
 * name (decision 0017). A page naming an unknown group or taking a core page's
 * id is left out; the backend refuses both already.
 */
export function withPluginPages(pluginPages: PluginPage[], base: NavSection[] = sections): NavSection[] {
  const taken = new Set(base.flatMap(section => [section.id, ...section.pages.map(page => page.id)]));
  return base.map(section => ({
    ...section,
    pages: [...section.pages, ...pluginPages
      .filter(page => page.group === section.id && !taken.has(page.id))
      .map(page => ({ id: page.id, label: page.label }))],
  }));
}

// 0020: the "工具权限" page is gone; its old links open the system section.
const aliases: Record<string, string> = { capabilities: 'system', permissions: 'system', workspaces: 'projects', overview: 'settings', coding: 'projects' };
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
