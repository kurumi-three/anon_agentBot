export const sections = [
  { id: 'models', label: '模型', pages: [{ id: 'settings', label: '模型配置' }, { id: 'usage', label: '用量与费用' }, { id: 'decision', label: '本地模型' }] },
  { id: 'pet', label: '桌宠', pages: [{ id: 'appearance', label: '外观' }, { id: 'speech', label: '语音' }, { id: 'vision', label: '视觉' }, { id: 'privacy', label: '隐私与免打扰' }, { id: 'behavior', label: '行为与通知' }] },
  { id: 'memory', label: '记忆', pages: [{ id: 'memories', label: '记忆内容' }, { id: 'memory-behavior', label: '自动抽取' }, { id: 'recall', label: '召回设置' }, { id: 'conversation-memory', label: '会话压缩' }, { id: 'packs', label: '参考资料' }, { id: 'learning', label: '学习记录' }] },
  { id: 'plugins', label: '插件市场', pages: [{ id: 'plugins', label: '插件市场' }] },
  { id: 'workspace', label: '工作区', pages: [{ id: 'projects', label: '项目' }, { id: 'deliveries', label: '交付验收' }, { id: 'execution', label: '执行设置' }] },
  { id: 'system', label: '系统', pages: [{ id: 'diagnostics', label: '服务状态' }, { id: 'logs', label: '运行日志' }, { id: 'data', label: '备份' }, { id: 'permissions', label: '工具权限' }, { id: 'qq', label: '外部连接' }] },
];

const aliases: Record<string, string> = { capabilities: 'permissions', workspaces: 'projects', overview: 'settings', coding: 'projects' };
export function resolvePage(requested: string | null): string {
  if (!requested) return 'settings';
  const name = Object.prototype.hasOwnProperty.call(aliases, requested) ? aliases[requested] : requested;
  const group = sections.find(section => section.id === name);
  if (group) return group.pages[0].id;
  return sections.some(section => section.pages.some(page => page.id === name)) ? name : 'settings';
}
export function sectionFor(page: string) {
  return sections.find(section => section.pages.some(item => item.id === page)) || sections[0];
}
