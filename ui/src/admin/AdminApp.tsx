import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AdminClient } from './api';
import { UsagePage, LogsPage } from './Reports';
import { MemoryPage } from './MemoryPage';
import { SettingsPage } from './SettingsPage';
import { PluginsPage } from './PluginsPage';
import { ConfigPage } from './ManagementPages';
import { ProjectsPage, PacksPage, BackupPage, DiagnosticsPage } from './ResourcePages';
import { resolvePage, sectionFor, sections } from './navigation';
import './admin.css';

const configPages: Record<string, { title: string; description: string }> = {
  appearance: { title: '外观', description: '选择桌宠形象和窗口配色。' },
  speech: { title: '语音', description: '设置语音输入、唤醒和回复朗读。' },
  vision: { title: '视觉', description: '选择看图模型，设置屏幕感知频率。' },
  behavior: { title: '行为与通知', description: '调整桌宠巡检、系统通知和游戏时的显示方式。' },
  decision: { title: '本地模型', description: '保留本地模型与显式调用接口，当前聊天和任务不自动使用。' },
  execution: { title: '执行设置', description: '管理定时任务、自动验收和会话保留时间。任务过程在 Harness 中查看。' },
  permissions: { title: '工具权限', description: '选择桌宠可以申请使用的工具能力。' },
  qq: { title: '外部连接 · QQ', description: '配置 QQ 私聊接入，连接同一个桌宠。' },
};

export function AdminApp({ token, logout }: { token: string; logout: () => void }) {
  const client = useMemo(() => new AdminClient(token, logout), [token, logout]);
  const [page, setPage] = useState(() => resolvePage(new URLSearchParams(window.location.search).get('page')));
  const lastPages = useRef<Record<string, string>>({});
  const section = sectionFor(page);
  lastPages.current[section.id] = page;
  const navigate = useCallback((next: string) => setPage(resolvePage(next)), []);

  useEffect(() => {
    const fromDesktop = (event: Event) => {
      const next = (event as CustomEvent<unknown>).detail;
      if (typeof next === 'string') navigate(next);
    };
    window.addEventListener('personai:admin-navigate', fromDesktop);
    return () => window.removeEventListener('personai:admin-navigate', fromDesktop);
  }, [navigate]);
  useEffect(() => {
    const url = new URL(window.location.href);
    url.searchParams.set('page', page);
    window.history.replaceState({}, '', url.pathname + url.search);
  }, [page]);

  const config = configPages[page];
  const body = page === 'settings' ? <SettingsPage client={client} />
    : page === 'usage' ? <UsagePage client={client} />
    : page === 'memories' ? <MemoryPage client={client} />
    : page === 'recall' ? <><ConfigPage client={client} section="memory" title="自动记忆" description="控制桌宠是否记住事实和学习对话习惯。" /><ConfigPage client={client} section="recall" title="召回与摘要" description="管理过往对话检索、长对话摘要和可选的向量服务。" /></>
    : page === 'packs' ? <PacksPage client={client} />
    : page === 'plugins' ? <PluginsPage client={client} />
    : page === 'projects' ? <ProjectsPage client={client} />
    : page === 'diagnostics' ? <DiagnosticsPage client={client} />
    : page === 'logs' ? <LogsPage client={client} />
    : page === 'data' ? <BackupPage client={client} />
    : config ? <ConfigPage client={client} section={page} {...config} /> : null;

  return <div className="admin-shell">
    <aside className="admin-nav">
      <div className="brand">PersonAI <small>管理后台</small></div>
      <nav aria-label="主要功能">{sections.map(item => <button key={item.id} data-section={item.id} className={section.id === item.id ? 'active' : ''} aria-current={section.id === item.id ? 'page' : undefined} onClick={() => navigate(lastPages.current[item.id] || item.pages[0].id)}>{item.label}</button>)}</nav>
      <div className="nav-footer"><span>本机管理</span><button onClick={logout}>退出</button></div>
    </aside>
    <main className="admin-main">
      {section.pages.length > 1 && <div className="section-navigation"><span className="section-label">{section.label}</span><div className="tabs section-tabs" role="tablist" aria-label={section.label + '分类'}>{section.pages.map((item, index) => <button key={item.id} id={'tab-' + item.id} data-page={item.id} role="tab" aria-selected={page === item.id} aria-controls={'panel-' + item.id} tabIndex={page === item.id ? 0 : -1} className={page === item.id ? 'active' : ''} onClick={() => navigate(item.id)} onKeyDown={event => {
        const next = event.key === 'ArrowRight' ? (index + 1) % section.pages.length : event.key === 'ArrowLeft' ? (index + section.pages.length - 1) % section.pages.length : event.key === 'Home' ? 0 : event.key === 'End' ? section.pages.length - 1 : -1;
        if (next >= 0) { event.preventDefault(); navigate(section.pages[next].id); document.getElementById('tab-' + section.pages[next].id)?.focus(); }
      }}>{item.label}</button>)}</div></div>}
      <div key={page} id={'panel-' + page} data-admin-page={page} role={section.pages.length > 1 ? 'tabpanel' : undefined} aria-labelledby={section.pages.length > 1 ? 'tab-' + page : undefined}>{body}</div>
    </main>
  </div>;
}

export function Login({ onLogin }: { onLogin: (token: string) => void }) { const [value, setValue] = useState(''); return <main className="login"><div className="login-card"><div className="brand">PersonAI <small>管理后台</small></div><h1>登录管理后台</h1><p>请输入本机 .personai/agent-api-token 文件中的令牌，或从托盘重新打开管理后台。</p><form onSubmit={e => { e.preventDefault(); if (value.trim()) onLogin(value.trim()); }}><input type="password" value={value} onChange={e => setValue(e.target.value)} placeholder="Bearer token" autoFocus /><button className="primary">进入后台</button></form><p className="muted">后台默认只监听 127.0.0.1，令牌不会上传到第三方服务。</p></div></main>; }
