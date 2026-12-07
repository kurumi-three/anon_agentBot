import { useRef, useState } from 'react';
import { PopoverSelect } from '../components/PopoverSelect';
import { updateConfig } from './resources';
import type { AdminClient, VersionInfo } from './api';
import { Modal, Notice, useResource } from './common';
import { Icon } from './icons';

type Choice = string | { id: string; label: string };
type FieldMeta = { key: string; label: string; choices?: Choice[] };
type ConfigSnap = { revision: string; fields: FieldMeta[]; values: Record<string, unknown>; applyHint?: string };
type ResourceHandle<T> = { data?: T; reload: () => void; setData: (value: T) => void };

const FULL_ACCESS_PRESET = 'danger-full-access';

const fallbackModeOptions = [
  { id: 'Auto', label: '跟随系统' },
  { id: 'Light', label: '浅色' },
  { id: 'Dark', label: '深色' },
];

const permissionOptions = [
  { id: 'read-only', label: '仅可查看（只读）' },
  { id: 'workspace-write', label: '工作区内修改（默认）' },
  { id: FULL_ACCESS_PRESET, label: '完全访问' },
];

const busySendOptions = [
  { id: 'queue', label: '排队发送' },
  { id: 'steer', label: '插话发送' },
];

export function isLoopbackHost(hostname?: string): boolean {
  const host = (hostname ?? (typeof window !== 'undefined' ? window.location.hostname : '')).trim().toLowerCase();
  return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
}

function fieldChoices(snap: ConfigSnap | undefined, key: string): Array<{ id: string; label: string }> {
  const raw = snap?.fields.find(item => item.key === key)?.choices || [];
  return raw.map(choice => (typeof choice === 'string' ? { id: choice, label: choice } : choice));
}

export function GeneralSettingsPage({
  client,
  onNavigate,
  versionInfo: initialVersionInfo,
  onVersionChecked,
}: {
  client: AdminClient;
  onNavigate?: (page: string) => void;
  versionInfo?: VersionInfo | null;
  onVersionChecked?: (info: VersionInfo) => void;
}) {
  const appearanceCfg = useResource<ConfigSnap>(client, '/config/appearance');
  const executionCfg = useResource<ConfigSnap>(client, '/config/execution');
  const behaviorCfg = useResource<ConfigSnap>(client, '/config/behavior');
  const versionRes = useResource<VersionInfo>(client, '/version');

  const pendingKeys = useRef(new Set<string>());
  const [pending, setPending] = useState<Record<string, Record<string, unknown>>>({});
  const [openingFile, setOpeningFile] = useState(false);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [openingRelease, setOpeningRelease] = useState(false);
  const [liveVersion, setLiveVersion] = useState<VersionInfo | null>(null);
  const [notices, setNotices] = useState<Record<string, { message: string; error: boolean }>>({});

  const [confirmingFullAccess, setConfirmingFullAccess] = useState(false);
  const [riskAcknowledged, setRiskAcknowledged] = useState(false);

  const showNotice = (message: string, error = false, key = 'file') => {
    setNotices(previous => {
      const next = { ...previous };
      delete next[key];
      return { ...next, [key]: { message, error } };
    });
  };

  const patchSection = async (
    key: string,
    section: 'appearance' | 'execution' | 'behavior',
    resource: ResourceHandle<ConfigSnap>,
    patch: Record<string, unknown>,
    successText: string,
  ) => {
    if (!resource.data || pendingKeys.current.has(key)) return;
    pendingKeys.current.add(key);
    setPending(previous => ({ ...previous, [key]: patch }));
    showNotice('', false, key);
    try {
      await updateConfig<ConfigSnap>(client, '/config/' + section, patch);
      showNotice(successText, false, key);
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '保存设置失败，请重试。', true, key);
    } finally {
      pendingKeys.current.delete(key);
      setPending(previous => { const next = { ...previous }; delete next[key]; return next; });
    }
  };

  const handlePermissionChange = (nextPreset: string) => {
    const current = String((pendingValues['tools.defaultPermissionPreset'] ?? executionCfg.data?.values?.['tools.defaultPermissionPreset']) || 'workspace-write');
    if (nextPreset === current) return;
    if (nextPreset === FULL_ACCESS_PRESET) {
      setRiskAcknowledged(false);
      setConfirmingFullAccess(true);
      return;
    }
    const label = permissionOptions.find(item => item.id === nextPreset)?.label || nextPreset;
    void patchSection(
      'permission',
      'execution',
      executionCfg,
      { 'tools.defaultPermissionPreset': nextPreset },
      `新会话默认权限已设为「${label}」。`,
    );
  };

  const confirmFullAccess = async () => {
    if (!riskAcknowledged) return;
    setConfirmingFullAccess(false);
    setRiskAcknowledged(false);
    await patchSection(
      'permission',
      'execution',
      executionCfg,
      {
        'tools.defaultPermissionPreset': FULL_ACCESS_PRESET,
        'tools.allowFullAccess': true,
      },
      '已启用完全访问作为新会话默认权限。',
    );
  };

  const openConfigFile = async () => {
    if (openingFile) return;
    setOpeningFile(true);
    showNotice('');
    try {
      const result = await client.request<{ opened: boolean; path?: string }>('/config/open-file', 'POST');
      showNotice(result.path ? `已在本地编辑器打开配置文件：${result.path}` : '已在本地编辑器打开配置文件。');
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '无法打开配置文件。', true);
    } finally {
      setOpeningFile(false);
    }
  };

  const checkUpdates = async () => {
    if (checkingUpdate) return;
    setCheckingUpdate(true);
    showNotice('', false, 'updates');
    try {
      const result = await client.request<VersionInfo>('/version/check', 'POST', { force: true });
      setLiveVersion(result);
      versionRes.setData(result);
      onVersionChecked?.(result);
      if (result.status === 'error') {
        showNotice(result.message || '检查更新失败，请稍后重试。', true, 'updates');
      } else if (result.message) {
        showNotice(result.message, false, 'updates');
      }
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '检查更新失败，请稍后重试。', true, 'updates');
    } finally {
      setCheckingUpdate(false);
    }
  };

  const openReleasePage = async (url?: string) => {
    if (openingRelease) return;
    setOpeningRelease(true);
    showNotice('', false, 'updates');
    try {
      const targetUrl = url || activeVersion?.releaseUrl || activeVersion?.releasesPageUrl || '';
      if (canOpenConfig) {
        await client.request<{ opened: boolean; url?: string }>('/version/open-release', 'POST', { url: targetUrl });
        showNotice('已在默认浏览器打开 GitHub 下载页。', false, 'updates');
      } else if (targetUrl) {
        window.open(targetUrl, '_blank', 'noopener,noreferrer');
      }
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '无法打开下载页，请稍后重试。', true, 'updates');
    } finally {
      setOpeningRelease(false);
    }
  };

  const pendingValues = Object.assign({}, ...Object.values(pending));
  const modeChoices = fieldChoices(appearanceCfg.data, 'uiTheme.mode');
  const presetChoices = fieldChoices(appearanceCfg.data, 'uiTheme.presetId');
  const currentMode = String((pendingValues['uiTheme.mode'] ?? appearanceCfg.data?.values?.['uiTheme.mode']) || 'Auto');
  const currentPreset = String((pendingValues['uiTheme.presetId'] ?? appearanceCfg.data?.values?.['uiTheme.presetId']) || 'personai');
  const currentPermission = String((pendingValues['tools.defaultPermissionPreset'] ?? executionCfg.data?.values?.['tools.defaultPermissionPreset']) || 'workspace-write');
  const currentBusySendMode = String((pendingValues['composer.busySendMode'] ?? behaviorCfg.data?.values?.['composer.busySendMode']) || 'queue');
  const deskNotesOn = Boolean((pendingValues['deskNotes.enabled'] ?? behaviorCfg.data?.values?.['deskNotes.enabled']));
  const notificationsOn = Boolean((pendingValues['notifications.enabled'] ?? behaviorCfg.data?.values?.['notifications.enabled']));
  const rawAutoCheck = pendingValues['updates.checkEnabled'] ?? behaviorCfg.data?.values?.['updates.checkEnabled'];
  const autoCheckUpdatesOn = rawAutoCheck === undefined ? true : Boolean(rawAutoCheck);
  const activeVersion = liveVersion ?? initialVersionInfo ?? versionRes.data ?? null;
  const publishedDate = activeVersion?.publishedAt ? activeVersion.publishedAt.slice(0, 10) : '';
  const canOpenConfig = isLoopbackHost();
  const errors = Object.values(notices).filter(notice => notice.error && notice.message);
  const feedback = errors.length ? errors.map(notice => notice.message).join('；')
    : Object.keys(pending).length ? '正在保存设置…'
    : Object.values(notices).filter(notice => notice.message).slice(-1)[0]?.message || '';

  return <div className="general-settings-page">
    <div className="panel-heading">
      <h1>日常偏好</h1>
      {canOpenConfig && <div className="row-actions">
        <button type="button" disabled={openingFile} onClick={() => void openConfigFile()}>
          <Icon name="file" size={15} />
          {openingFile ? '打开中…' : '打开配置文件'}
        </button>
      </div>}
    </div>

    <div className="general-settings-feedback" role={errors.length ? 'alert' : 'status'} aria-atomic="true">
      {feedback && <Notice error={errors.length > 0}>{feedback}</Notice>}
    </div>

    <section className="panel dsh-general-panel" aria-label="通用偏好">
      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-permission-preset">新会话默认权限</label>
          <small className="muted">新建会话时使用。当前会话的权限可在聊天框切换。</small>
        </div>
        <div className="dsh-setting-control">
          <PopoverSelect
            id="general-permission-preset"
            ariaLabel="新会话默认权限"
            className="dsh-select-box"
            searchable={false}
            value={currentPermission}
            disabled={!executionCfg.data || !!pending['permission']}
            options={permissionOptions.map(option => ({ value: option.id, label: option.label }))}
            onChange={next => handlePermissionChange(next)}
          />
        </div>
      </div>

      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-busy-send-mode">繁忙时的发送行为</label>
          <small className="muted">智能体运行时 Enter 键和发送按钮的行为；Ctrl/Cmd + Enter 使用另一行为</small>
        </div>
        <div className="dsh-setting-control">
          <PopoverSelect
            id="general-busy-send-mode"
            ariaLabel="繁忙时的发送行为"
            className="dsh-select-box"
            searchable={false}
            value={currentBusySendMode}
            disabled={!behaviorCfg.data || !!pending['busy-send-mode']}
            options={busySendOptions.map(option => ({ value: option.id, label: option.label }))}
            onChange={next => {
              const label = busySendOptions.find(item => item.id === next)?.label || next;
              void patchSection(
                'busy-send-mode',
                'behavior',
                behaviorCfg,
                { 'composer.busySendMode': next },
                `繁忙时的发送行为已设为「${label}」。`,
              );
            }}
          />
        </div>
      </div>

      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-theme-mode">外观</label>
          <small className="muted">控制桌宠空间的明暗显示模式</small>
        </div>
        <div className="dsh-setting-control">
          <PopoverSelect
            id="general-theme-mode"
            ariaLabel="外观"
            className="dsh-select-box"
            searchable={false}
            value={currentMode}
            disabled={!appearanceCfg.data || !!pending['theme-mode']}
            options={(modeChoices.length ? modeChoices : fallbackModeOptions).map(option => ({
              value: option.id,
              label: option.label,
            }))}
            onChange={next => void patchSection(
              'theme-mode',
              'appearance',
              appearanceCfg,
              { 'uiTheme.mode': next },
              '外观模式已更新。',
            )}
          />
        </div>
      </div>
    </section>

    <details className="general-advanced-details">
      <summary>桌宠配色、便签与通知</summary>
      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-theme-preset">主题配色</label>
          <small className="muted">选择桌宠空间的界面强调色</small>
        </div>
        <div className="dsh-setting-control">
          <PopoverSelect
            id="general-theme-preset"
            ariaLabel="主题配色"
            className="dsh-select-box"
            searchable={false}
            value={currentPreset}
            disabled={!appearanceCfg.data || !!pending['theme-preset'] || !presetChoices.length}
            options={(presetChoices.length ? presetChoices : [{ id: currentPreset, label: currentPreset }]).map(option => ({
              value: option.id,
              label: option.label,
            }))}
            onChange={next => void patchSection(
              'theme-preset',
              'appearance',
              appearanceCfg,
              { 'uiTheme.presetId': next },
              '主题配色已更新。',
            )}
          />
        </div>
      </div>

      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-desk-notes">书桌笺巡检</label>
          <small className="muted">把便签放入 .personai/desk/ 后，桌宠会自动创建并启动任务。</small>
        </div>
        <div className="dsh-setting-control">
          <input
            id="general-desk-notes"
            className="toggle"
            type="checkbox"
            role="switch"
            checked={deskNotesOn}
            disabled={!behaviorCfg.data || !!pending['desk-notes']}
            onChange={event => void patchSection(
              'desk-notes',
              'behavior',
              behaviorCfg,
              { 'deskNotes.enabled': event.target.checked },
              event.target.checked ? '已开启书桌笺巡检。' : '已关闭书桌笺巡检。',
            )}
          />
        </div>
      </div>

      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-notifications">系统通知</label>
          <small className="muted">接收定时任务和自动验收的桌面提醒。</small>
        </div>
        <div className="dsh-setting-control">
          <input
            id="general-notifications"
            className="toggle"
            type="checkbox"
            role="switch"
            checked={notificationsOn}
            disabled={!behaviorCfg.data || !!pending['notifications']}
            onChange={event => void patchSection(
              'notifications',
              'behavior',
              behaviorCfg,
              { 'notifications.enabled': event.target.checked },
              event.target.checked ? '已开启系统通知。' : '已关闭系统通知。',
            )}
          />
        </div>
      </div>
      {onNavigate && (
        <div className="subpage-inline-entry">
          <button type="button" onClick={() => onNavigate('execution')}>
            高级运行环境与工作目录设置 →
          </button>
        </div>
      )}
    </details>

    <section className="panel dsh-general-panel version-update-panel" aria-label="版本与更新">
      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <div className="version-title-line">
            <span className="version-heading">应用版本</span>
            <span className="version-tag">v{activeVersion?.currentVersion || '0.3.0'}</span>
            {activeVersion?.hasUpdate && activeVersion.latestVersion && (
              <span className="version-badge-new">新版本 v{activeVersion.latestVersion}</span>
            )}
            {activeVersion?.status === 'up_to_date' && (
              <span className="version-badge-ok">已是最新</span>
            )}
          </div>
          <small className="muted">
            {activeVersion?.message || '与 GitHub Releases 最新版本比对，发现新版本后可一键打开下载页。'}
          </small>
        </div>
        <div className="dsh-setting-control version-actions">
          <button type="button" disabled={checkingUpdate} onClick={() => void checkUpdates()}>
            {checkingUpdate ? '检查中…' : '检查更新'}
          </button>
          {activeVersion?.hasUpdate && (
            canOpenConfig ? (
              <button
                type="button"
                className="primary"
                disabled={openingRelease}
                onClick={() => void openReleasePage(activeVersion.releaseUrl)}
              >
                {openingRelease ? '打开中…' : '打开下载页'}
              </button>
            ) : (
              <a
                className="button-link primary"
                href={activeVersion.releaseUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                打开下载页
              </a>
            )
          )}
        </div>
      </div>

      {activeVersion?.hasUpdate && (
        <div className="version-update-banner" role="status">
          <div className="version-update-meta">
            <strong>{activeVersion.releaseName || `v${activeVersion.latestVersion}`}</strong>
            {publishedDate && <span className="muted">发布于 {publishedDate}</span>}
          </div>
          {activeVersion.notesPreview && <p className="version-notes">{activeVersion.notesPreview}</p>}
        </div>
      )}

      <div className="dsh-setting-row">
        <div className="dsh-setting-copy">
          <label htmlFor="general-auto-check-updates">自动检查新版本</label>
          <small className="muted">打开管理后台时比对 GitHub Releases 最新版本号，仅读取公开信息，不上传任何本机数据。</small>
        </div>
        <div className="dsh-setting-control">
          <input
            id="general-auto-check-updates"
            className="toggle"
            type="checkbox"
            role="switch"
            checked={autoCheckUpdatesOn}
            disabled={!behaviorCfg.data || !!pending['auto-updates']}
            onChange={event => void patchSection(
              'auto-updates',
              'behavior',
              behaviorCfg,
              { 'updates.checkEnabled': event.target.checked },
              event.target.checked ? '已开启自动检查新版本。' : '已关闭自动检查新版本。',
            )}
          />
        </div>
      </div>
    </section>

    {confirmingFullAccess && <Modal
      title="确认启用完全访问？"
      onClose={() => { setConfirmingFullAccess(false); setRiskAcknowledged(false); }}
    >
      <p className="risk-modal-copy">
        启用完全访问后，会话将免除逐次人工确认，允许读写工作区外的文件并直接执行命令（仍过滤敏感凭据与 PersonAI 自身数据目录），联网与 MCP 工具保持可用。仅建议在你信任自动化任务时使用。
      </p>
      <label className="check risk-acknowledge">
        <input
          type="checkbox"
          checked={riskAcknowledged}
          onChange={event => setRiskAcknowledged(event.target.checked)}
        />
        <span>我已了解风险，并愿意继续</span>
      </label>
      <div className="form-actions">
        <button type="button" onClick={() => { setConfirmingFullAccess(false); setRiskAcknowledged(false); }}>取消</button>
        <button
          type="button"
          className="danger"
          disabled={!riskAcknowledged || !!pending['permission']}
          onClick={() => void confirmFullAccess()}
        >
          启用完全访问
        </button>
      </div>
    </Modal>}
  </div>;
}
