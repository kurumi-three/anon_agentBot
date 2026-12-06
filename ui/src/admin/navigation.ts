export type NavPage = { id: string; label: string; parent?: string; keywords?: string };
export type NavSection = { id: string; label: string; advanced?: boolean; pages: NavPage[] };
/** A page an installed official plugin declares (decision 0017); drawn by the core. */
export type PluginPage = {
  id: string; owner: string; group: string; label: string; title: string; description: string;
  settings: string; panels: string[]; statusText: Record<string, string>;
};

export const sections: NavSection[] = [
  { id: 'general', label: '通用设置', pages: [
    { id: 'general', label: '日常偏好' },
    { id: 'memories', label: '管理已记住的内容', parent: 'general', keywords: '个人长期记忆 MEMORY.md' },
    { id: 'execution', label: '执行与授权', parent: 'general', keywords: '工作目录 已保存的目录授权 权限规则 Codex Runner' },
    { id: 'memory-behavior', label: '过往对话', parent: 'general' },
    { id: 'recall', label: '保存与召回', parent: 'general', keywords: '过往对话 自动摘要 记忆召回' },
    { id: 'conversation-memory', label: '长对话自动压缩', parent: 'general' },
    { id: 'workspace-instructions', label: '工作区指令', parent: 'general', keywords: '项目规则 AGENTS.md CLAUDE.md' },
  ] },
  { id: 'models', label: '模型', pages: [
    { id: 'settings', label: '语言模型', keywords: '聊天模型 对话模型 模型配置 LLM DeepSeek OpenAI' },
    { id: 'vector-model', label: '向量模型', parent: 'settings', keywords: '向量 模型 embedding BGE 语义检索 向量库' },
    { id: 'decision-model', label: '决策模型', parent: 'settings', keywords: '决策 抉择 模型 Laya 群聊潜水 插话判断 轻量小模型' },
    { id: 'usage', label: '用量与费用' },
  ] },
  { id: 'plugins', label: '扩展', pages: [
    { id: 'plugins', label: '插件与 MCP' },
    { id: 'skills', label: '技能 (Skills)' },
  ] },
  { id: 'pet', label: '桌宠', pages: [
    { id: 'appearance', label: '桌宠形象' },
    { id: 'speech', label: '语音' },
    { id: 'vision', label: '视觉与隐私' },
    { id: 'soul', label: '人格演化', parent: 'appearance', keywords: 'SOUL.md 性格 白纸 养成 观察手记' },
  ] },
  { id: 'system', label: '高级与系统', advanced: true, pages: [
    { id: 'diagnostics', label: '服务状态' },
    { id: 'logs', label: '运行日志' },
    { id: 'data', label: '数据备份' },
  ] },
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
  return base.map(section => {
    const defaultParent = section.pages[0]?.id;
    return {
      ...section,
      pages: [...section.pages, ...pluginPages
        .filter(page => {
          if (taken.has(page.id) || page.id === 'memory') return false;
          const target = ['system', 'memory'].includes(page.group) && sectionIds.has('plugins') ? 'plugins' : page.group;
          return target === section.id;
        })
        .map(page => {
          const keywords = [page.title, page.description].filter(Boolean).join(' ').trim();
          return {
            id: page.id,
            label: page.label,
            ...(defaultParent ? { parent: defaultParent } : {}),
            ...(keywords ? { keywords } : {}),
          };
        })],
    };
  });
}

// 0020: the "工具权限" page is gone; its old links open the system section.
// Workspace picking lives in the chat composer workspace picker.
const aliases: Record<string, string> = {
  capabilities: 'diagnostics',
  permissions: 'diagnostics',
  'archived-sessions': 'diagnostics',
  projects: 'general',
  workspace: 'general',
  workspaces: 'general',
  coding: 'general',
  overview: 'settings',
  learning: 'memories',
  deliveries: 'execution',
  'approval-rules': 'execution',
  behavior: 'general',
  memory: 'memories',
  embedding: 'vector-model',
  vector: 'vector-model',
  decision: 'decision-model',
  privacy: 'vision',
  packs: 'skills',
};

export function resolvePage(requested: string | null, nav: NavSection[] = sections): string {
  if (!requested) return 'general';
  const name = Object.prototype.hasOwnProperty.call(aliases, requested) ? aliases[requested] : requested;
  const group = nav.find(section => section.id === name);
  if (group) return group.pages[0].id;
  return nav.some(section => section.pages.some(page => page.id === name)) ? name : 'general';
}

export function sectionFor(page: string, nav: NavSection[] = sections) {
  return nav.find(section => section.pages.some(item => item.id === page)) || nav[0];
}
