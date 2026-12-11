export type NavPage = { id: string; label: string; parent?: string; keywords?: string };
export type NavSection = { id: string; label: string; advanced?: boolean; pages: NavPage[] };
/** A declarative plugin page rendered by the admin host. */
type PageInfo = {
  id: string; owner: string; group: string; label: string; title: string; description: string;
};
export type OfficialPluginPage = PageInfo & {
  kind?: 'official'; settings: string; panels: string[]; statusText: Record<string, string>;
};
export type CommunityPage = PageInfo & { kind: 'community' };
export type PluginPage = OfficialPluginPage | CommunityPage;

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
    { id: 'settings', label: '语言模型', keywords: '聊天模型 对话模型 模型配置 LLM DeepSeek OpenAI Anthropic Kimi Moonshot Qwen 通义千问 GLM 智谱 SiliconFlow 硅基流动 OpenRouter Ollama 预设 API Key' },
    { id: 'vector-model', label: '向量模型', parent: 'settings', keywords: '向量 模型 embedding BGE 语义检索 向量库' },
    { id: 'decision-model', label: '决策模型', parent: 'settings', keywords: '决策 抉择 模型 Laya 群聊潜水 插话判断 轻量小模型' },
    { id: 'usage', label: '用量与费用', keywords: 'Token 费用 成本 缓存命中率 统计' },
  ] },
  { id: 'plugins', label: '扩展', pages: [
    { id: 'plugins', label: '插件与 MCP', keywords: '官方插件 第三方插件 mcpServers 安装 升级 权限' },
    { id: 'skills', label: '技能 (Skills)', keywords: 'SKILL.md 工作流 方法论 SOP 导入' },
  ] },
  { id: 'pet', label: '桌宠', pages: [
    { id: 'appearance', label: '桌宠形象', keywords: 'Live2D 模型 皮套 换装 渲染 帧率 舞台' },
    { id: 'speech', label: '语音', keywords: 'ASR 唤醒词 语音输入 Edge TTS GPT-SoVITS 朗读 试听' },
    { id: 'vision', label: '视觉与隐私', keywords: '截图 看图 屏幕感知 OCR 免打扰 排除应用' },
    { id: 'soul', label: '人格演化', parent: 'appearance', keywords: 'SOUL.md 性格 白纸 养成 观察手记' },
  ] },
  { id: 'system', label: '高级与系统', advanced: true, pages: [
    { id: 'diagnostics', label: '服务状态', keywords: '诊断 排错 脱敏诊断包 健康检查 自检 导出 反馈 Bug' },
    { id: 'logs', label: '运行日志', keywords: '报错 调试 日志 错误' },
    { id: 'data', label: '数据备份', keywords: '导出 恢复 ZIP 迁移 数据目录' },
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
