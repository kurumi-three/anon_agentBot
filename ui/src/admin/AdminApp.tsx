import { CaptureStatusPanel } from './PrivacyControls';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AdminClient, type VersionInfo } from './api';
import { UsagePage, LogsPage } from './Reports';
import { ConversationsMemoryPanel, MarkdownMemoryPage, WorkspaceInstructionsPanel } from './MemoryPage';
import { SettingsPage } from './SettingsPage';
import { VectorModelPage } from './VectorModelPage';
import { DecisionModelPage } from './DecisionModelPage';
import { CommunityPluginPage, PluginsPage } from './PluginsPage';
import { ConfigPage } from './ManagementPages';
import { GeneralSettingsPage } from './GeneralSettingsPage';
import { ArchivedSessionsPage } from './ArchivedSessionsPage';
import { Live2DLibrary } from './Live2DLibrary';
import { SoulPage } from './SoulPage';
import { SkillsPage, BackupPage, DiagnosticsPage } from './ResourcePages';
import { prefetchResource } from './common';
import { resolvePage, sectionFor, withPluginPages, type PluginPage } from './navigation';
import { BrandMark, Icon, type IconName } from './icons';
import { useAdminTheme, type AdminTheme } from './appearance';
import { useWheelSelectGuard } from './wheel-guard';
import { ConfirmHost } from '../components/ConfirmDialog';
import './admin.css';

const configPages: Record<string, { title: string; description: string }> = {
  speech: { title: '语音交互', description: '管理语音输入、唤醒词与回复朗读；底层声学参数已折入高级设置。' },
};

function PetAppearancePage({ client, onNavigate }: { client: AdminClient; onNavigate: (page: string) => void }) {
  const [sync, setSync] = useState(0);
  return <>
    <div className="panel-heading">
      <div>
        <h1>桌宠形象</h1>
        <p className="muted">管理本地 Live2D 角色模型、舞台尺寸与换装配件，切换即时生效。</p>
      </div>
    </div>
    <Live2DLibrary client={client} onChanged={() => setSync(n => n + 1)} />
    <div className="subpage-inline-entry">
      <button type="button" onClick={() => onNavigate('soul')}>人格演化与自我成长（SOUL.md）→</button>
    </div>
    <details className="general-advanced-details">
      <summary>渲染模式、帧率与库外模型路径（高级）</summary>
      <ConfigPage
        client={client}
        section="appearance"
        title="渲染与立绘高级参数"
        description="切换工作台 GPU 显卡加速（Direct3D 11）/ CPU 软渲染、调整 Live2D 渲染帧率档位，或直接指定库外的 .model3.json 路径。"
        embedded
        hideLive2D
        hideFields={['uiTheme.presetId', 'uiTheme.mode', 'companionLive2DEnabled']}
        reloadSignal={sync}
      />
    </details>
  </>;
}

export function AdminApp({ token, logout }: { token: string; logout: () => void }) {
  // 滚轮悬停未聚焦的 select 不得改值（详见 wheel-guard.ts）。
  useWheelSelectGuard();
  const client = useMemo(() => new AdminClient(token, logout), [token, logout]);
  // Pages installed official plugins declare (decision 0017); refreshed when
  // extensions are installed or uninstalled so removed pages disappear immediately.
  const [pluginPages, setPluginPages] = useState<PluginPage[]>([]);
  const [versionInfo, setVersionInfo] = useState<VersionInfo | null>(null);
  const nav = useMemo(() => withPluginPages(pluginPages), [pluginPages]);
  const requestedPage = useRef(new URLSearchParams(window.location.search).get('page'));
  const [isEmbedded] = useState(() => new URLSearchParams(window.location.search).get('embed') === '1');
  const [page, setPage] = useState(() => resolvePage(requestedPage.current));
  const [navOpen, setNavOpen] = useState(() => window.innerWidth > 760);
  const [narrow, setNarrow] = useState(() => window.innerWidth <= 760);
  const pagesRequest = useRef(0);
  const reloadPluginPages = useCallback((initial = false, signal?: { active: boolean }) => {
    const revision = ++pagesRequest.current;
    void client.request<{ items: PluginPage[] }>('/pages').then(data => {
      if (revision !== pagesRequest.current || (signal && !signal.active)) return;
      const pages = data.items || [];
      setPluginPages(pages);
      if (initial) {
        // A plugin page asked for in the URL (or by the desktop) before the list arrived.
        const wanted = requestedPage.current;
        if (wanted && pages.some(item => item.id === wanted)) {
          setPage(wanted);
          return;
        }
      }
      setPage(current => {
        const nextNav = withPluginPages(pages);
        return nextNav.some(item => item.pages.some(entry => entry.id === current)) ? current : 'plugins';
      });
    }).catch(() => undefined);
  }, [client]);
  useEffect(() => {
    const signal = { active: true };
    reloadPluginPages(true, signal);
    return () => { signal.active = false; };
  }, [reloadPluginPages]);
  useEffect(() => {
    let active = true;
    void client.request<VersionInfo>('/version/check', 'POST', { force: false })
      .then(data => { if (active) setVersionInfo(data); })
      .catch(() => undefined);
    return () => { active = false; };
  }, [client]);
  const [query, setQuery] = useState('');
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const navRef = useRef<HTMLElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const { theme, changeTheme } = useAdminTheme();
  const section = sectionFor(page, nav);
  const currentPage = section.pages.find(item => item.id === page);
  const parentPage = currentPage?.parent ? section.pages.find(item => item.id === currentPage.parent) : undefined;
  const activeTab = currentPage?.parent || page;
  const tabs = section.pages.filter(item => !item.parent);
  const navDataRef = useRef(nav);
  navDataRef.current = nav;
  const navigate = useCallback((next: string) => {
    requestedPage.current = next;
    const resolved = resolvePage(next, navDataRef.current);
    setPage(resolved); setQuery('');
    if (window.innerWidth <= 760) setNavOpen(false);
  }, []);
  const searchResults = nav.flatMap(group => group.pages
    .filter(item => (group.label + item.label + (item.keywords || '')).toLowerCase().includes(query.trim().toLowerCase()))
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
    let refreshTimer = 0;
    const fromDesktop = (event: Event) => {
      const next = (event as CustomEvent<unknown>).detail;
      if (typeof next === 'string') navigate(next);
    };
    const fromParent = (event: MessageEvent) => {
      if (!isEmbedded || event.source !== window.parent || !event.data || typeof event.data !== 'object') return;
      if (event.data.type === 'personai:settings-visibility') {
        document.documentElement.dataset.settingsVisible = String(event.data.visible === true);
        window.dispatchEvent(new Event('personai:admin-visibility'));
      }
      if (event.data.type === 'personai:focus-settings') {
        const surface = document.querySelector('dialog[open]') || document;
        const controls = Array.from(surface.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex="0"]'))
          .filter(element => element.getClientRects().length > 0 && !element.closest('[inert], [hidden]'));
        const target = event.data.edge === 'last' ? controls[controls.length - 1] : controls[0];
        (target || mainRef.current)?.focus();
      }
      if (event.data.type === 'personai:navigate') {
        const nextPage = typeof event.data.page === 'string' && event.data.page ? event.data.page : '';
        const workspaceId = typeof event.data.workspaceId === 'string' ? event.data.workspaceId : '';
        const url = new URL(window.location.href);
        if (workspaceId) url.searchParams.set('workspaceId', workspaceId);
        else url.searchParams.delete('workspaceId');
        window.history.replaceState({}, '', url.pathname + url.search);
        if (nextPage) navigate(nextPage);
        if (event.data.reopen) {
          window.clearTimeout(refreshTimer);
          refreshTimer = window.setTimeout(() => {
            const active = document.activeElement;
            const editing = active instanceof HTMLInputElement || active instanceof HTMLTextAreaElement || active instanceof HTMLSelectElement;
            if (!editing) window.dispatchEvent(new Event('personai:admin-soft-refresh'));
          }, 180);
        }
      }
    };
    window.addEventListener('personai:admin-navigate', fromDesktop);
    window.addEventListener('message', fromParent);
    return () => {
      window.clearTimeout(refreshTimer);
      window.removeEventListener('personai:admin-navigate', fromDesktop);
      window.removeEventListener('message', fromParent);
    };
  }, [navigate, isEmbedded]);
  useEffect(() => {
    if (!isEmbedded || (typeof window !== 'undefined' && 'happyDOM' in window)) return;
    const timer = window.setTimeout(() => {
      for (const path of ['/config/appearance', '/config/execution', '/config/behavior', '/models', '/models/fallback', '/appearance/live2d']) {
        prefetchResource(client, path);
      }
    }, 600);
    return () => window.clearTimeout(timer);
  }, [client, isEmbedded]);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (isEmbedded && event.key === 'Tab' && !document.querySelector('dialog[open]')) {
        const controls = Array.from(document.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], summary, [tabindex="0"]'))
          .filter(element => element.getClientRects().length > 0 && !element.closest('[inert], [hidden]'));
        const edge = event.shiftKey ? controls[0] : controls[controls.length - 1];
        if (!edge || document.activeElement === edge) {
          event.preventDefault();
          window.parent.postMessage({ type: 'personai:focus-settings-close' }, '*');
          return;
        }
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k' && !document.querySelector('dialog[open]')) {
        event.preventDefault(); setNavOpen(true);
        window.requestAnimationFrame(() => { searchRef.current?.focus(); searchRef.current?.select(); });
      }
      if (event.key === 'Escape' && window.innerWidth <= 760 && navOpen) {
        setNavOpen(false);
        return;
      }
      if (isEmbedded && event.key === 'Escape' && !event.repeat && !document.querySelector('dialog[open]')) {
        event.preventDefault();
        window.parent.postMessage({ type: 'personai:close-settings' }, '*');
      }
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [isEmbedded, navOpen]);
  useEffect(() => {
    const url = new URL(window.location.href);
    url.searchParams.set('page', page);
    if (page !== 'workspace-instructions') url.searchParams.delete('workspaceId');
    window.history.replaceState({}, '', url.pathname + url.search);
    document.title = (sectionFor(page, nav).pages.find(item => item.id === page)?.label || '管理后台') + ' · PersonAI';
  }, [page, nav]);
  useEffect(() => {
    mainRef.current?.scrollTo({ top: 0 });
  }, [page]);

  const config = configPages[page];
  const pluginPage = pluginPages.find(item => item.id === page);
  const body = page === 'general'
    ? <GeneralSettingsPage client={client} onNavigate={navigate} versionInfo={versionInfo} onVersionChecked={setVersionInfo} />
    : page === 'execution' ? <>
      <ConfigPage client={client} section="execution" title="执行与授权" description="管理任务的工作目录和已保存的目录授权。" hideFields={['tools.defaultPermissionPreset']} />
      <div className="subpage-inline-entry">
        <button type="button" onClick={() => navigate('workspace-instructions')}>查看工作区指令 →</button>
      </div>
    </>
    : page === 'workspace-instructions' ? <WorkspaceInstructionsPanel client={client} />
    : page === 'settings' ? <SettingsPage client={client} onNavigate={navigate} />
    : page === 'vector-model' ? <VectorModelPage client={client} />
    : page === 'decision-model' ? <DecisionModelPage client={client} />
    : page === 'usage' ? <UsagePage client={client} />
    : page === 'memories' ? <MarkdownMemoryPage client={client} onNavigate={navigate} />
    : page === 'memory-behavior' ? <ConversationsMemoryPanel client={client} onSettings={() => navigate('recall')} />
    : page === 'conversation-memory' ? <ConfigPage client={client} section={page} title="长对话自动压缩" description="整理当前会话较早的内容，原始对话完整保留。" />
    : page === 'recall' ? <>
      <ConfigPage client={client} section={page} title="保存与召回" description="选择是否保存过往对话，以及是否在回答时引用相关片段。" />
      <div className="subpage-inline-entry">
        <button type="button" onClick={() => navigate('vector-model')}>前往「模型 → 向量模型」配置语义向量检索 →</button>
      </div>
    </>
    : page === 'appearance' ? <PetAppearancePage client={client} onNavigate={navigate} />
    : page === 'soul' ? <SoulPage client={client} onNavigate={navigate} />
    : page === 'vision' ? <>
      <CaptureStatusPanel client={client} />
      <ConfigPage client={client} section="vision" title="视觉与屏幕感知" description="配置看图模型与可选的后台屏幕感知。" />
      <ConfigPage client={client} section="privacy" title="隐私与免打扰" description="设置全屏应用时的桌宠免打扰与截图排除应用。" embedded />
    </>
    : page === 'skills' ? <SkillsPage client={client} />
    : page === 'plugins' ? <PluginsPage client={client} pluginPages={pluginPages} onNavigate={navigate} onPagesChanged={() => reloadPluginPages(false)} />
    : page === 'archived-sessions' ? <ArchivedSessionsPage client={client} />
    : page === 'diagnostics' ? <DiagnosticsPage client={client} />
    : page === 'logs' ? <LogsPage client={client} />
    : page === 'data' ? <BackupPage client={client} />
    : config ? <ConfigPage client={client} section={page} {...config} />
    : pluginPage?.kind === 'community' ? <CommunityPluginPage key={pluginPage.owner} client={client} page={pluginPage} />
    : pluginPage ? <ConfigPage client={client} section={pluginPage.settings} title={pluginPage.title} description={pluginPage.description}
        panels={pluginPage.panels} statusText={pluginPage.statusText} /> : null;

  return <div className={'admin-shell' + (navOpen ? ' nav-open' : '') + (isEmbedded ? ' is-embedded' : '')}>
    <a className="skip-link" href="#admin-content">跳到页面内容</a>
    <aside ref={navRef} className="admin-nav" id="admin-navigation" aria-label="设置导航" role={narrow && navOpen ? 'dialog' : undefined} aria-modal={narrow && navOpen ? true : undefined}>
      {isEmbedded && (
        <div className="admin-back-wrap">
          <button
            type="button"
            className="admin-back-btn"
            onClick={() => window.parent.postMessage({ type: 'personai:close-settings' }, '*')}
          >
            <Icon name="arrowLeft" size={15} />
            <span>返回工作台</span>
          </button>
        </div>
      )}
      <div className="brand">
        {!isEmbedded && <BrandMark />}
        <div>{isEmbedded ? '设置' : <>PersonAI<small>偏好与服务设置</small></>}</div>
        <button className="icon-button mobile-close" aria-label="关闭导航" onClick={() => setNavOpen(false)}><Icon name="close" /></button>
      </div>
      <div className="nav-search" role="search" aria-label="设置页面搜索">
        <Icon name="search" size={15} />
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
        {query.trim() ? <div className="nav-results">{searchResults.map(item => <button key={item.id} className={'nav-result' + (page === item.id ? ' active' : '')} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><Icon name={item.group.id as IconName} /><span>{item.label}<small>{item.group.label}</small></span><Icon name="chevron" size={14} /></button>)}{!searchResults.length && <p className="nav-empty">没有找到相关设置</p>}</div> : (() => {
          const coreNav = nav.filter(item => !item.advanced);
          const advNav = nav.filter(item => item.advanced);
          const showAdv = advancedOpen || advNav.some(item => section.id === item.id);
          const renderItem = (item: typeof nav[number]) => {
            const active = section.id === item.id;
            return <div className="nav-group" key={item.id}>
              <button data-section={item.id} className={'nav-section flat' + (active ? ' active' : '')}
                aria-current={active ? 'page' : undefined}
                onClick={() => navigate(active ? page : item.pages[0].id)}>
                <Icon name={item.id as IconName} size={16} />
                <span>{item.label}</span>
              </button>
            </div>;
          };
          return <>
            {coreNav.map(renderItem)}
            {advNav.length > 0 && <div className="nav-advanced-wrap">
              <button
                type="button"
                className={'nav-section nav-advanced-toggle' + (showAdv ? ' open' : '')}
                aria-expanded={showAdv}
                onClick={() => setAdvancedOpen(open => !open)}
              >
                <span>高级设置</span>
                <Icon name="chevron" size={14} />
              </button>
              {showAdv && advNav.map(renderItem)}
            </div>}
          </>;
        })()}
      </nav>
      {versionInfo?.hasUpdate && versionInfo.latestVersion && (
        <div className="nav-update-wrap">
          <button
            type="button"
            className="nav-update-pill"
            onClick={() => navigate('general')}
            title={`发现新版本 v${versionInfo.latestVersion}，点击查看详情并打开下载页`}
          >
            <span className="nav-update-dot" aria-hidden="true" />
            <span>新版本 v{versionInfo.latestVersion}</span>
            <span className="nav-update-go">查看</span>
          </button>
        </div>
      )}
      {!isEmbedded && <div className="nav-footer">
        <div className="nav-footer-actions">
          <ThemePicker theme={theme} onChange={changeTheme} />
          <button className="icon-button" title="退出登录" aria-label="退出登录" onClick={logout}><Icon name="logout" size={16} /></button>
        </div>
      </div>}
    </aside>
    {navOpen && <button className="nav-scrim" aria-label="关闭导航菜单" onClick={() => setNavOpen(false)} tabIndex={-1} />}
    <div ref={workspaceRef} className="admin-workspace">
      <header className="admin-mobile-bar">
        <button ref={toggleRef} className="icon-button" aria-label={navOpen ? '收起侧栏' : '展开侧栏'} aria-expanded={navOpen} aria-controls="admin-navigation" onClick={() => setNavOpen(value => !value)}><Icon name="sidebar" /></button>
        <strong>{currentPage?.label || section.label}</strong>
        {isEmbedded && (
          <button
            type="button"
            className="admin-mobile-back"
            onClick={() => window.parent.postMessage({ type: 'personai:close-settings' }, '*')}
          >
            <Icon name="arrowLeft" size={14} />
            <span>返回工作台</span>
          </button>
        )}
      </header>
      <main ref={mainRef} className="admin-main" id="admin-content" tabIndex={-1}>
        <div className="admin-content">
          {tabs.length > 1 && <div className="section-tabs" role="tablist" aria-label={section.label + '子页面'}>
            {tabs.map(child => <button key={child.id} type="button" role="tab" data-page={child.id}
              aria-selected={activeTab === child.id}
              className={'section-tab' + (activeTab === child.id ? ' active' : '')}
              onClick={() => navigate(child.id)}>{child.label}</button>)}
          </div>}
          {parentPage && <div className="subpage-back">
            <button type="button" className="subpage-back-btn" onClick={() => navigate(parentPage.id)}>← 返回{parentPage.label}</button>
            {pluginPage && pluginPages.length > 1 && (
              <label className="subpage-plugin-switcher">
                <span className="muted">切换插件</span>
                <select
                  aria-label="切换插件配置页"
                  className="subpage-plugin-select"
                  value={pluginPage.id}
                  onChange={event => navigate(event.target.value)}
                >
                  {pluginPages.map(item => (
                    <option key={item.id} value={item.id}>{item.title || item.label}</option>
                  ))}
                </select>
              </label>
            )}
          </div>}
          <div key={page} id={'panel-' + page} data-admin-page={page}>{body}</div>
        </div>
      </main>
    </div>
    <ConfirmHost />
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
