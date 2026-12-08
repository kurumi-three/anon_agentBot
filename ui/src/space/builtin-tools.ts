/**
 * 内置工具的展示规则注册。
 *
 * 这里的内容以前写死在 `lib/tool-evidence.ts` 的 `toolActivityLabel()` 里。
 * 搬到注册表后，后端加一个工具只需要在这里加一条，插件则用同一个
 * `registerToolDisplay()` 自行注册，核心文件不用再动。
 */
import { registerToolDisplay } from './tool-display';

let registered = false;

/** 幂等：多次 import / 多个入口调用都只注册一遍。 */
export function registerBuiltinToolDisplays(): void {
  if (registered) return;
  registered = true;

  registerToolDisplay({ name: 'read_file', label: '读取文件', kind: 'read' });
  registerToolDisplay({ name: 'list_files', label: '浏览目录' });
  registerToolDisplay({ name: 'search_workspace', label: '检索项目', kind: 'search' });
  registerToolDisplay({ name: 'search_knowledge', label: '检索知识', kind: 'search' });
  registerToolDisplay({ name: 'search_study', label: '检索资料', kind: 'search' });
  registerToolDisplay({ name: 'recall_memory', label: '查找记忆' });
  registerToolDisplay({ name: 'web_search', label: '搜索网页', kind: 'search' });
  registerToolDisplay({ name: 'web_fetch', label: '阅读网页' });
  registerToolDisplay({ name: 'show_widget', label: '生成可视化卡片', subjectKeys: ['title'] });
  registerToolDisplay({
    name: 'present',
    label: '交付文件',
    subject: (item) => {
      const files = (item.arguments as Record<string, unknown> | null)?.files;
      if (!Array.isArray(files)) return '';
      return files
        .map((entry) => (entry && typeof entry === 'object' ? (entry as { path?: unknown }).path : ''))
        .filter((value): value is string => typeof value === 'string' && Boolean(value.trim()))
        .slice(0, 3)
        .join(', ');
    },
  });
  registerToolDisplay({ name: 'save_document', label: '保存文档' });
  // 0019: the pet changes project files itself.
  registerToolDisplay({ name: 'write_file', label: '写入文件', kind: 'change' });
  registerToolDisplay({ name: 'edit_file', label: '修改文件', kind: 'change' });
  registerToolDisplay({ name: 'spawn_subagent', label: '委派子任务' });
  registerToolDisplay({ name: 'get_code_context', label: '查看代码' });
  registerToolDisplay({ name: 'get_screen_summary', label: '查看屏幕' });
  registerToolDisplay({ name: 'external_command', label: '运行命令', kind: 'command' });
  registerToolDisplay({ name: 'run_command', label: 'PowerShell 命令', kind: 'command' });
  registerToolDisplay({
    name: 'external_file_change',
    label: '修改项目文件',
    kind: 'change',
    // 改文件记录里没有单一路径，取变更列表前几项做副标题。
    subject: (item) => {
      const changes = (item.arguments as Record<string, unknown> | null)?.changes;
      if (!Array.isArray(changes)) return '';
      return changes.filter((value) => typeof value === 'string').slice(0, 3).join(', ');
    },
  });
  registerToolDisplay({ name: 'external_tool', label: '调用外部工具' });
  registerToolDisplay({ name: 'external_web_search', label: '搜索网页', kind: 'search' });
  registerToolDisplay({ name: 'external_plan', label: '更新计划' });
  registerToolDisplay({ name: 'get_friend_messages', label: '查看好友消息', kind: 'read' });
  registerToolDisplay({ name: 'send_friend_message', label: '发好友消息' });
  registerToolDisplay({ name: 'get_group_messages', label: '查看群聊记录', kind: 'read' });
  registerToolDisplay({ name: 'send_group_message', label: '发群消息' });
}