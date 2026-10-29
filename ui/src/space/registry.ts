/**
 * 桌宠空间的扩展点注册表。
 *
 * 目标：新增一个页面/侧栏入口/设置分区时，只注册一条定义，不去改外壳里的
 * 条件分支。内置功能与将来的插件走同一套接口，所以内置功能必须先注册。
 *
 * 边界：这里只负责"声明 + 排序 + 查重 + 生命周期"，不持有任何业务状态。页面渲染函数
 * 由调用方在渲染时传入上下文，注册表本身不认识 bridge、快照或会话。
 */
import type { ReactNode } from 'react';

export type SpaceNavGroup = 'primary' | 'more' | 'secondary';

/** 侧栏徽标的计数来源。页面只声明要哪种计数，不自己算总数。 */
export type SpaceCountSource = 'running' | 'tasks' | 'archived';

/** 侧栏渲染只需要这些字段，与页面的渲染上下文无关。 */
export interface SpaceNavEntry {
  id: string;
  title: string;
  icon: string;
  group: SpaceNavGroup;
  order: number;
  badge?: SpaceCountSource;
}

export interface SpacePageDefinition<Context> extends SpaceNavEntry {
  description: string;
  /** 会话页面激活详情同步；普通页面只渲染自身主体。 */
  layout?: 'conversation';
  /** 返回 null 时保留空主体，不隐式渲染工作台。 */
  render?: (context: Context) => ReactNode;
}

export interface SpaceSettingsSection {
  id: string;
  title: string;
  /** 管理后台的页面键，与 `personai/admin/desktop.py::PAGES` 对应。 */
  adminPage: string;
}

const GROUPS: readonly SpaceNavGroup[] = ['primary', 'more', 'secondary'];

export class SpaceRegistry<Context> {
  private readonly _pages = new Map<string, SpacePageDefinition<Context>>();
  private readonly _sections = new Map<string, SpaceSettingsSection>();
  private readonly _listeners = new Set<() => void>();
  private _revision = 0;

  /** React subscribes to a stable primitive snapshot. */
  readonly revision = (): number => this._revision;
  readonly subscribe = (listener: () => void): (() => void) => {
    this._listeners.add(listener);
    return () => { this._listeners.delete(listener); };
  };

  private changed(): void {
    this._revision += 1;
    for (const listener of [...this._listeners]) listener();
  }

  /** Removed pages fall back to workspace, then the first remaining page. */
  resolvePage(id: string): string {
    if (this.has(id)) return id;
    if (this.has('workspace')) return 'workspace';
    return this.pages()[0]?.id ?? '';
  }

  registerPage(definition: SpacePageDefinition<Context>): () => void {
    const id = String(definition?.id ?? '').trim();
    if (!id) throw new Error('页面必须提供稳定的 id');
    if (this._pages.has(id)) throw new Error(`页面 id 重复：${id}`);
    if (!GROUPS.includes(definition.group)) {
      throw new Error(`页面 ${id} 的侧栏分组无效：${definition.group}`);
    }
    if (!Number.isFinite(definition.order)) throw new Error(`页面 ${id} 的排序无效`);
    const page = Object.freeze({ ...definition, id });
    this._pages.set(id, page);
    this.changed();
    return () => {
      if (this._pages.get(id) !== page) return;
      this._pages.delete(id);
      this.changed();
    };
  }

  /** 注册设置分区；第一个注册的分区成为侧栏「设置」的默认落点。 */
  registerSettingsSection(section: SpaceSettingsSection): () => void {
    const id = String(section?.id ?? '').trim();
    if (!id) throw new Error('设置分区必须提供稳定的 id');
    if (this._sections.has(id)) throw new Error(`设置分区 id 重复：${id}`);
    const adminPage = String(section.adminPage ?? '').trim();
    if (!adminPage) throw new Error(`设置分区 ${id} 缺少后台页面键`);
    const entry = Object.freeze({ ...section, id, adminPage });
    this._sections.set(id, entry);
    this.changed();
    return () => {
      if (this._sections.get(id) !== entry) return;
      this._sections.delete(id);
      this.changed();
    };
  }

  /** 按分组与 order 排好序的全部页面。 */
  pages(): SpacePageDefinition<Context>[] {
    return [...this._pages.values()].sort(byOrder);
  }

  pagesInGroup(group: SpaceNavGroup): SpacePageDefinition<Context>[] {
    return this.pages().filter((page) => page.group === group);
  }

  page(id: string): SpacePageDefinition<Context> | undefined {
    return this._pages.get(id);
  }

  /** 桌面端发来的导航目标是否合法；未注册的页面一律忽略。 */
  has(id: string): boolean {
    return this._pages.has(id);
  }

  settingsSections(): SpaceSettingsSection[] {
    return [...this._sections.values()];
  }

  /** 侧栏「设置」按钮的落点，未注册任何分区时为空字符串。 */
  defaultSettingsPage(): string {
    return this._sections.values().next().value?.adminPage ?? '';
  }
}

function byOrder(a: { order: number }, b: { order: number }): number {
  return a.order - b.order;
}

export function createSpaceRegistry<Context>(): SpaceRegistry<Context> {
  return new SpaceRegistry<Context>();
}