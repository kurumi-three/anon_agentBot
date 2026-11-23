import { useState } from 'react';
import type { AdminClient } from './api';
import { Notice, useResource } from './common';

type TrustPolicy = 'ask' | 'auto-read' | 'auto-all';
type ProjectItem = { id: string; name: string; path: string; is_active: boolean };
type PluginItem = {
  id: string;
  enabled: boolean;
  generation: string;
  trustPolicy?: TrustPolicy;
  manifest: { name: string; version: string };
};
type ConfigSnap = { revision: string; values: Record<string, unknown> };

const trustLabels: Record<TrustPolicy, string> = {
  ask: '每次确认',
  'auto-read': '只读自动允许',
  'auto-all': '全部自动允许',
};

export function AutomationOverview({ client, onNavigate, onPresetApplied }: {
  client: AdminClient;
  onNavigate?: (page: string) => void;
  onPresetApplied?: () => void;
}) {
  const projects = useResource<{ items: ProjectItem[] }>(client, '/resources/projects');
  const plugins = useResource<{ items: PluginItem[] }>(client, '/resources/plugins');
  const memoryCfg = useResource<ConfigSnap>(client, '/config/memory');
  const compactCfg = useResource<ConfigSnap>(client, '/config/conversation-memory');
  const behaviorCfg = useResource<ConfigSnap>(client, '/config/behavior');

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [failed, setFailed] = useState(false);

  const activeProject = projects.data?.items.find(item => item.is_active) || null;
  const enabledPlugins = (plugins.data?.items || []).filter(item => item.enabled);
  const autoPluginsCount = enabledPlugins.filter(item => item.trustPolicy && item.trustPolicy !== 'ask').length;

  const autoMemoryOn = Boolean(memoryCfg.data?.values?.autoMemoryEnabled)
    && Boolean(memoryCfg.data?.values?.conversationHabitsEnabled)
    && Boolean(memoryCfg.data?.values?.autoCommitMemory);
  const autoCommitOn = Boolean(memoryCfg.data?.values?.autoCommitMemory);
  const autoCompactOn = Boolean(compactCfg.data?.values?.summaryEnabled);
  const memoryAllOn = autoMemoryOn && autoCompactOn;

  const deskNotesOn = Boolean(behaviorCfg.data?.values?.['deskNotes.enabled']);
  const notificationsOn = Boolean(behaviorCfg.data?.values?.['notifications.enabled']);
  const behaviorAllOn = deskNotesOn && notificationsOn;

  const allRecommendedReady = Boolean(memoryCfg.data && compactCfg.data && behaviorCfg.data)
    && memoryAllOn && behaviorAllOn;

  const applyDailyPreset = async () => {
    if (busy) return;
    setBusy(true);
    setNotice('');
    setFailed(false);
    const updated: string[] = [];
    try {
      if (memoryCfg.data && !autoMemoryOn) {
        await client.request('/config/memory', 'PUT', {
          revision: memoryCfg.data.revision,
          values: {
            ...memoryCfg.data.values,
            autoMemoryEnabled: true,
            conversationHabitsEnabled: true,
            autoCommitMemory: true,
          },
        });
        updated.push('自动记忆与高置信度入库');
      }
      if (compactCfg.data && !autoCompactOn) {
        await client.request('/config/conversation-memory', 'PUT', {
          revision: compactCfg.data.revision,
          values: { ...compactCfg.data.values, summaryEnabled: true },
        });
        updated.push('长对话自动压缩');
      }
      if (behaviorCfg.data && !behaviorAllOn) {
        await client.request('/config/behavior', 'PUT', {
          revision: behaviorCfg.data.revision,
          values: { ...behaviorCfg.data.values, 'deskNotes.enabled': true, 'notifications.enabled': true },
        });
        updated.push('书桌笺巡检与系统通知');
      }
      memoryCfg.reload();
      compactCfg.reload();
      behaviorCfg.reload();
      if (updated.length) onPresetApplied?.();
      setNotice(updated.length
        ? '已一键开启「日常自动」推荐项：' + updated.join('、') + '。'
        : '所有日常自动推荐开关已经处于开启状态。');
    } catch (error) {
      setFailed(true);
      setNotice(error instanceof Error ? error.message : '应用自动化预设失败');
    } finally {
      setBusy(false);
    }
  };

  const changePluginTrust = async (plugin: PluginItem, nextPolicy: TrustPolicy) => {
    if (busy || (plugin.trustPolicy || 'ask') === nextPolicy) return;
    setBusy(true);
    setNotice('');
    setFailed(false);
    try {
      const job = await client.request<{ state?: string; error?: string }>('/actions', 'POST', {
        action: 'plugin.trust',
        id: plugin.id,
        trustPolicy: nextPolicy,
        revision: plugin.generation,
        confirmed: true,
      });
      if (job?.state && job.state !== 'completed') {
        throw new Error(job.error || '更新插件策略失败');
      }
      plugins.reload();
      setNotice(`已将「${plugin.manifest.name}」的调用策略调整为「${trustLabels[nextPolicy]}」。`);
    } catch (error) {
      setFailed(true);
      setNotice(error instanceof Error ? error.message : '更新插件策略失败');
    } finally {
      setBusy(false);
    }
  };

  const jump = (page: string) => {
    if (onNavigate) onNavigate(page);
    else window.dispatchEvent(new CustomEvent('personai:admin-navigate', { detail: page }));
  };

  return <div className="automation-deck">
    <div className="panel-heading">
      <div>
        <h1>自动化与执行</h1>
        <p className="muted">一眼查看工作区、记忆压缩、主动巡检和插件放行状态，减少日常手动干预。</p>
      </div>
      <div className="row-actions">
        <button type="button" className="primary" disabled={busy || allRecommendedReady || !memoryCfg.data}
          onClick={() => void applyDailyPreset()}>
          {allRecommendedReady ? '日常自动已就绪' : '一键开启日常自动'}
        </button>
      </div>
    </div>
    {notice && <Notice error={failed}>{notice}</Notice>}
    <section className="panel automation-overview" aria-label="自动化总览">
      <div className="automation-grid">
        <div className="automation-tile">
          <span className="automation-tile-label">当前关注项目</span>
          <strong>{activeProject ? activeProject.name : '未登记项目'}</strong>
          <small className="muted">{activeProject ? activeProject.path : '登记项目目录后可跟随上下文'}</small>
          <button type="button" className="automation-link" onClick={() => jump('projects')}>管理项目</button>
        </div>
        <div className="automation-tile">
          <span className="automation-tile-label">记忆与长对话压缩</span>
          <strong>{memoryAllOn ? '自动运行中' : '部分未开启'}</strong>
          <small className="muted">长期记忆 {autoMemoryOn ? '开' : '关'} · 自动入库 {autoCommitOn ? '开' : '关'} · 自动压缩 {autoCompactOn ? '开' : '关'}</small>
          <button type="button" className="automation-link" onClick={() => jump('memory-behavior')}>调整策略</button>
        </div>
        <div className="automation-tile">
          <span className="automation-tile-label">主动巡检与通知</span>
          <strong>{behaviorAllOn ? '已开启' : '部分关闭'}</strong>
          <small className="muted">书桌笺 {deskNotesOn ? '开' : '关'} · 系统通知 {notificationsOn ? '开' : '关'}</small>
        </div>
        <div className="automation-tile">
          <span className="automation-tile-label">第三方插件放行</span>
          <strong>{enabledPlugins.length ? `${autoPluginsCount} / ${enabledPlugins.length} 自动` : '暂无启用插件'}</strong>
          <small className="muted">{enabledPlugins.length ? '只读或受信任插件可免弹窗自动执行' : '可在扩展与连接中安装 MCP 插件'}</small>
          <button type="button" className="automation-link" onClick={() => jump('plugins')}>管理插件</button>
        </div>
      </div>
      {enabledPlugins.length > 0 && <div className="automation-plugins">
        <div className="automation-plugins-head">
          <strong>已启用插件快捷授权</strong>
          <small className="muted">直接在这里切换各插件的自动放行级别，无需跳转插件市场。</small>
        </div>
        {enabledPlugins.map(plugin => <div className="automation-plugin-row" key={plugin.id}>
          <div>
            <strong>{plugin.manifest.name}</strong>
            <small className="muted">v{plugin.manifest.version}</small>
          </div>
          <select aria-label={`${plugin.manifest.name} 信任策略`} disabled={busy}
            value={plugin.trustPolicy || 'ask'}
            onChange={e => void changePluginTrust(plugin, e.target.value as TrustPolicy)}>
            {(Object.keys(trustLabels) as TrustPolicy[]).map(key =>
              <option key={key} value={key}>{trustLabels[key]}</option>)}
          </select>
        </div>)}
      </div>}
    </section>
  </div>;
}
