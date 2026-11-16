import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AdminClient } from './api';
import { UsagePage, LogsPage } from './Reports';
import { MemoryPage, PendingMemoryPanel } from './MemoryPage';
import { LearningPage } from './LearningPage';
import { SettingsPage } from './SettingsPage';
import { DeliveryPage } from './DeliveryPage';
import { PluginsPage } from './PluginsPage';
import { ConfigPage } from './ManagementPages';
import { ProjectsPage, PacksPage, BackupPage, DiagnosticsPage } from './ResourcePages';
import { resolvePage, sectionFor, withPluginPages, type PluginPage } from './navigation';
import { BrandMark, Icon, type IconName } from './icons';
import { useAdminTheme, type AdminTheme } from './appearance';
import { useWheelSelectGuard } from './wheel-guard';
import './admin.css';

const configPages: Record<string, { title: string; description: string }> = {
  appearance: { title: '外观', description: '选择桌宠形象和窗口配色。' },
  speech: { title: '语音', description: '设置语音输入、唤醒和回复朗读。' },
  vision: { title: '视觉', description: '选择看图模型，设置屏幕感知频率。' },
  privacy: { title: '隐私与免打扰', description: '设置全屏时的桌宠显示和截图排除应用。' },
  behavior: { title: '行为与通知', description: '调整桌宠巡检和系统通知。' },
  decision: { title: '本地模型', description: '保留本地模型与显式调用接口，当前聊天和任务不自动使用。' },
  execution: { title: '执行设置', description: '管理定时任务、自动验收和会话保留时间。任务过程在 Harness 中查看。' },
  permissions: { title: '工具权限', description: '选择桌宠可以申请使用的工具能力。' },
};

export function AdminApp({ token, logout }: { token: string; logout: () => void }) {
  // 滚轮悬停未聚焦的 select 不得改值（详见 wheel-guard.ts）。
  useWheelSelectGuard();
  const client = useMemo(() => new AdminClient(token, logout), [token, logout]);
  // Pages installed official plugins declare (decision 0017), read once: an
  // install or uninstall takes effect after a restart (0014).
  const [pluginPages, setPluginPages] = useState<PluginPage[]>([]);
  const nav = useMemo(() => withPluginPages(pluginPages), [pluginPages]);
  const requestedPage = useRef(new URLSearchParams(window.location.search).get('page'));
  const [page, setPage] = useState(() => resolvePage(requestedPage.current));
  const [navOpen, setNavOpen] = useState(() => window.innerWidth > 760);
  const [narrow, setNarrow] = useState(() => window.innerWidth <= 760);
  const [expandedGroup, setExpandedGroup] = useState(() => sectionFor(page).id);
  useEffect(() => {
    let active = true;
    client.request<{ items: PluginPage[] }>('/pages').then(data => {
      if (!active) return;
      const pages = data.items || [];
      setPluginPages(pages);
      // A plugin page asked for in the URL (or by the desktop) before the list arrived.
      const wanted = requestedPage.current;
      if (wanted && pages.some(item => item.id === wanted)) {
        setPage(wanted); setExpandedGroup(sectionFor(wanted, withPluginPages(pages)).id);
      }
    }).catch(() => undefined);
    return () => { active = false; };
  }, [client]);
  const [query, setQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const navRef = useRef<HTMLElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const { theme, changeTheme } = useAdminTheme();
  const section = sectionFor(page, nav);
  const navigate = useCallback((next: string) => {
    requestedPage.current = next;
    const resolved = resolvePage(next, nav);
    setPage(resolved); setExpandedGroup(sectionFor(resolved, nav).id); setQuery('');
    if (window.innerWidth <= 760) setNavOpen(false);
  }, [nav]);
  const searchResults = nav.flatMap(group => group.pages
    .filter(item => (group.label + item.label).includes(query.trim()))
    .map(item => ({ ...item, group })));

  useEffect(() => {
    const media = window.matchMedia('(max-width: 760px)');
    const resize = () => { setNarrow(media.matches); setNavOpen(!media.matches); };
    media.addEventListener('change', resize);
    return () => media.removeEventListener('change', resize);
  }, []);
  useEffect(() => {
    const nav = navRef.current;
    const workspace = workspaceRef.current;
    if (!narrow || !navOpen || !nav || !workspace) return;
    const previousFocus = document.activeElement;
    workspace.inert = true;
    nav.querySelector<HTMLButtonElement>('.mobile-close')?.focus();
    const trapFocus = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return;
      const controls = Array.from(nav.querySelectorAll<HTMLElement>('button:not(:disabled), input, [tabindex="0"]'));
      const first = controls[0]; const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    nav.addEventListener('keydown', trapFocus);
    return () => {
      workspace.inert = false;
      nav.removeEventListener('keydown', trapFocus);
      if (previousFocus instanceof HTMLElement && previousFocus !== document.body && previousFocus.isConnected && !nav.contains(previousFocus)) previousFocus.focus();
      else toggleRef.current?.focus();
    };
  }, [narrow, navOpen]);
  useEffect(() => {
    const fromDesktop = (event: Event) => {
      const next = (event as CustomEvent<unknown>).detail;
      if (typeof next === 'string') navigate(next);
    };
    window.addEventListener('personai:admin-navigate', fromDesktop);
    return () => window.removeEventListener('personai:admin-navigate', fromDesktop);
  }, [navigate]);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        event.preventDefault(); setNavOpen(true);
        window.requestAnimationFrame(() => { searchRef.current?.focus(); searchRef.current?.select(); });
      }
      if (event.key === 'Escape' && window.innerWidth <= 760) setNavOpen(false);
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, []);
  useEffect(() => {
    const url = new URL(window.location.href);
    url.searchParams.set('page', page);
    window.history.replaceState({}, '', url.pathname + url.search);
    document.title = (sectionFor(page, nav).pages.find(item => item.id === page)?.label || '管理后台') + ' · PersonAI';
    mainRef.current?.scrollTo({ top: 0 });
  }, [page, nav]);

  const config = configPages[page];
  const pluginPage = pluginPages.find(item => item.id === page);
  const body = page === 'settings' ? <SettingsPage client={client} />
    : page === 'usage' ? <UsagePage client={client} />
    : page === 'memories' ? <><PendingMemoryPanel client={client} /><MemoryPage client={client} /></>
    : page === 'memory-behavior' ? <ConfigPage client={client} section="memory" title="自动抽取" description="控制模型提出长期事实候选，以及桌宠是否学习对话习惯。" />
    : page === 'learning' ? <LearningPage client={client} />
    : page === 'recall' ? <ConfigPage client={client} section="recall" title="过往对话召回" description="控制历史片段是否保存、召回，以及可选的语义检索。" />
    : page === 'conversation-memory' ? <ConfigPage client={client} section="conversation-memory" title="会话压缩" description="整理当前会话较早内容，减少上下文压力；原始对话仍保留。" />
    : page === 'packs' ? <PacksPage client={client} />
    : page === 'plugins' ? <PluginsPage client={client} />
    : page === 'projects' ? <ProjectsPage client={client} />
    : page === 'deliveries' ? <DeliveryPage client={client} />
    : page === 'diagnostics' ? <DiagnosticsPage client={client} />
    : page === 'logs' ? <LogsPage client={client} />
    : page === 'data' ? <BackupPage client={client} />
    : config ? <ConfigPage client={client} section={page} {...config} />
    : pluginPage ? <ConfigPage client={client} section={pluginPage.settings} title={pluginPage.title} description={pluginPage.description}
        panels={pluginPage.panels} statusText={pluginPage.statusText} /> : null;

  return <div className={'admin-shell' + (navOpen ? ' nav-open' : '')}>
    <a className="skip-link" href="#admin-content">跳到页面内容</a>
    <aside ref={navRef} className="admin-nav" id="admin-navigation" aria-label="后台导航" role={narrow && navOpen ? 'dialog' : undefined} aria-modal={narrow && navOpen ? true : undefined}>
      <div className="brand"><BrandMark /><div>PersonAI<small>个人助手 · 管理后台</small></div><button className="icon-button mobile-close" aria-label="关闭导航" onClick={() => setNavOpen(false)}><Icon name="close" /></button></div>
      <div className="nav-search" role="search" aria-label="设置页面搜索">
        <Icon name="search" size={16} />
        <input ref={searchRef} aria-label="查找设置" aria-keyshortcuts="Control+k Meta+k" placeholder="查找设置…" autoComplete="off" spellCheck={false} value={query}
          onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === 'Enter' && query.trim() && searchResults[0]) {
              event.preventDefault(); navigate(searchResults[0].id);
              window.requestAnimationFrame(() => mainRef.current?.focus({ preventScroll: true }));
            }
            if (event.key === 'Escape' && query) { event.stopPropagation(); setQuery(''); }
          }} />
        <span className="nav-search-action">{query
          ? <button type="button" className="icon-button" aria-label="清空查找" onClick={() => { setQuery(''); searchRef.current?.focus(); }}><Icon name="close" size={14} /></button>
          : <kbd aria-hidden="true">Ctrl K</kbd>}
        </span>
      </div>
      <nav aria-label="主要功能">
        <div className="nav-caption">{query.trim() ? '查找结果' : '管理空间'}</div>
        {query.trim() ? <div className="nav-results">{searchResults.map(item => <button key={item.id} className={'nav-result' + (page === item.id ? ' active' : '')} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><Icon name={item.group.id as IconName} /><span>{item.label}<small>{item.group.label}</small></span><Icon name="chevron" size={14} /></button>)}{!searchResults.length && <p className="nav-empty">没有找到相关设置</p>}</div> : nav.map(item => <div className="nav-group" key={item.id}>
          <button data-section={item.id} className={'nav-section' + (section.id === item.id ? ' active' : '')} aria-expanded={item.pages.length > 1 ? expandedGroup === item.id : undefined} aria-controls={item.pages.length > 1 ? 'nav-group-' + item.id : undefined} aria-current={item.pages.length === 1 && section.id === item.id ? 'page' : undefined} onClick={() => { if (item.pages.length > 1) setExpandedGroup(value => value === item.id ? '' : item.id); else navigate(item.pages[0].id); }}><Icon name={item.id as IconName} /><span>{item.label}</span>{item.pages.length > 1 && <span className={'nav-chevron' + (expandedGroup === item.id ? ' expanded' : '')}><Icon name="chevron" size={14} /></span>}</button>
          {item.pages.length > 1 && <div className="nav-children" id={'nav-group-' + item.id} hidden={expandedGroup !== item.id}>{item.pages.map(child => <button key={child.id} data-page={child.id} className={page === child.id ? 'active' : ''} aria-current={page === child.id ? 'page' : undefined} onClick={() => navigate(child.id)}>{child.label}{page === child.id && <span className="nav-current-dot" />}</button>)}</div>}
        </div>)}
      </nav>
      <div className="nav-footer"><div className="nav-environment"><Icon name="monitor" size={16} /><span>本机管理空间<small>配置你的日常工作伙伴</small></span></div><div className="nav-footer-actions"><ThemePicker theme={theme} onChange={changeTheme} /><button className="icon-button" title="退出登录" aria-label="退出登录" onClick={logout}><Icon name="logout" size={17} /></button></div></div>
    </aside>
    {navOpen && <button className="nav-scrim" aria-label="关闭导航菜单" onClick={() => setNavOpen(false)} tabIndex={-1} />}
    <div ref={workspaceRef} className="admin-workspace"><header className="admin-topbar"><button ref={toggleRef} className="icon-button" aria-label={navOpen ? '收起侧栏' : '展开侧栏'} aria-expanded={navOpen} aria-controls="admin-navigation" onClick={() => setNavOpen(value => !value)}><Icon name="sidebar" /></button><div className="breadcrumb"><span>管理后台</span><Icon name="chevron" size={13} />{section.pages.length > 1 && <><span>{section.label}</span><Icon name="chevron" size={13} /></>}<strong>{section.pages.find(item => item.id === page)?.label}</strong></div><span className="topbar-caption">PERSONAL WORKSPACE</span></header>
      <main ref={mainRef} className="admin-main" id="admin-content" tabIndex={-1}><div className="admin-content"><div key={page} id={'panel-' + page} data-admin-page={page}>{body}</div><footer className="content-footer"><BrandMark /><span>PersonAI · 让工作与生活，井然有序。</span></footer></div></main>
    </div>
  </div>;
}

function ThemePicker({ theme, onChange }: { theme: AdminTheme; onChange: (theme: AdminTheme) => void }) {
  return <div className="theme-picker" role="group" aria-label="后台主题">{([{ id: 'light', icon: 'sun', label: '浅色主题' }, { id: 'dark', icon: 'moon', label: '深色主题' }, { id: 'system', icon: 'monitor', label: '跟随系统' }] as const).map(item => <button key={item.id} className="icon-button" aria-label={item.label} title={item.label} aria-pressed={theme === item.id} onClick={() => onChange(item.id)}><Icon name={item.icon} size={16} /></button>)}</div>;
}

export function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [value, setValue] = useState('');
  const { theme, changeTheme } = useAdminTheme();
  return <main className="login"><div className="login-theme"><ThemePicker theme={theme} onChange={changeTheme} /></div><div className="login-card"><div className="brand"><BrandMark /><div>PersonAI<small>你的个人助手</small></div></div><span className="eyebrow">欢迎回来</span><h1>进入你的管理空间</h1><p className="muted">管理模型、记忆与工具，让桌宠更懂你的工作方式。</p><form onSubmit={e => { e.preventDefault(); if (value.trim()) onLogin(value.trim()); }}><label htmlFor="admin-token">访问令牌</label><input id="admin-token" type="password" value={value} onChange={e => setValue(e.target.value)} placeholder="输入本机访问令牌" autoFocus required /><button className="primary">进入后台<Icon name="arrow" size={16} /></button></form><p className="login-help">从桌宠托盘打开后台可自动登录。手动登录时，请使用本机 <code>.personai/agent-api-token</code> 文件中的令牌。</p></div></main>;
}
