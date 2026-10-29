/**
 * 工具结果的展示扩展点。
 *
 * 后端每新增一个工具（内置工具、MCP 插件工具、外部工具），执行记录面板都要
 * 认识它的中文名、副标题取哪个参数、以及它算「读 / 检索 / 命令 / 改文件」里的
 * 哪一类。以前这些全写死在 `lib/tool-evidence.ts` 的一个对象字面量里，加一个
 * 工具就要改前端核心文件。
 *
 * 现在改成注册：内置工具在 `builtin-tools.ts` 里注册，插件将来用同一个
 * `registerToolDisplay()` 注册。未注册的工具仍然能显示——名称原样输出、
 * 副标题按通用参数键挑，不会因为后端先上、前端没更新就变成空白。
 */
import type { ToolExecution } from '../types';

/** 统计口径：决定「已读取 N 个文件」「检索 N 次」这类摘要怎么计数。 */
export type ToolActivityKind = 'read' | 'search' | 'command' | 'change';

export interface ToolDisplaySpec {
  /** 与后端 `tool_name` 一致。 */
  name: string;
  /** 执行记录里的中文名。 */
  label: string;
  kind?: ToolActivityKind;
  /** 副标题取哪个参数；按顺序取第一个非空字符串。 */
  subjectKeys?: string[];
  /** 需要复杂提取时自行实现，优先于 subjectKeys。 */
  subject?: (item: ToolExecution) => string;
}

/** 通用副标题键位顺序：未注册的工具也按这个顺序挑。 */
const DEFAULT_SUBJECT_KEYS = ['path', 'directory', 'query', 'q', 'url', 'filename', 'command', 'cwd', 'tool_name'];

export class ToolDisplayRegistry {
  private readonly _specs = new Map<string, ToolDisplaySpec>();

  /** 注册或覆盖一个工具的展示规则；重复注册以最后一次为准（插件可覆盖内置）。 */
  register(spec: ToolDisplaySpec): void {
    const name = String(spec?.name ?? '').trim();
    if (!name) throw new Error('工具展示规则必须提供 tool_name');
    if (!String(spec.label ?? '').trim()) throw new Error(`工具 ${name} 缺少显示名`);
    this._specs.set(name, { ...spec, name });
  }

  spec(name: string): ToolDisplaySpec | undefined {
    return this._specs.get(name);
  }

  names(): string[] {
    return [...this._specs.keys()];
  }

  /** 中文名；未注册时退回原始 tool_name。 */
  label(name: string): string {
    return this._specs.get(name)?.label || name || '使用工具';
  }

  kind(name: string): ToolActivityKind | undefined {
    return this._specs.get(name)?.kind;
  }

  /** 副标题：优先自定义提取，其次按键位顺序，最后空串。 */
  subject(item: ToolExecution): string {
    const spec = this._specs.get(item.tool_name);
    if (spec?.subject) return spec.subject(item);
    const args = item.arguments;
    if (!args || typeof args !== 'object' || Array.isArray(args)) return '';
    const record = args as Record<string, unknown>;
    for (const key of spec?.subjectKeys ?? DEFAULT_SUBJECT_KEYS) {
      const value = record[key];
      if (typeof value === 'string' && value.trim()) return value;
    }
    return '';
  }
}

/** 全局注册表：内置工具在模块加载时注册，插件运行时可追加。 */
export const toolDisplays = new ToolDisplayRegistry();

export function registerToolDisplay(spec: ToolDisplaySpec): void {
  toolDisplays.register(spec);
}