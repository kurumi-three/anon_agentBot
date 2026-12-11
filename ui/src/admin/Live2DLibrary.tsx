import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Modal, Notice, ResourceStatus, useResource } from './common';
import { storeZip } from '../lib/zip';

type Status = 'ok' | 'warning' | 'error' | 'default';
type Capabilities = {
  motionGroups: number;
  motions: number;
  expressions: number;
  emotions: number;
  toggles?: number;
  unadapted: string[];
  mouth: boolean;
  gaze: boolean;
  verified: boolean;
};
type Check = { status: Status; message: string; missing: string[]; caps?: Capabilities; iconUrl?: string | null };
type Model = Check & { id: string; name: string; path: string; current: boolean };
type CompanionState = {
  available?: boolean;
  live2d?: boolean;
  model_name?: string;
  emotions?: string[];
  expressions?: string[];
  toggles?: string[];
  active_toggles?: string[];
  scale?: number;
  half_body_dock?: boolean;
};
type Library = {
  current: Check & { path: string };
  items: Model[];
  modelsDir: string;
  maxArchiveBytes: number;
  live2dEnabled?: boolean;
  companion?: CompanionState;
};
type ImportResult = Library & { imported: Model; activated: boolean; profile?: string | null };
type DeleteResult = Library & { deleted: Model; clearedCurrent: boolean };

const path = '/appearance/live2d';
const statusLabel: Record<Status, string> = {
  ok: '正常',
  warning: '部分缺失',
  error: '无法加载',
  default: '默认外观',
};

function StatusTag({ status }: { status: Status }) {
  if (status === 'ok') return null;
  return <span className={'tag live2d-status ' + status}>{statusLabel[status]}</span>;
}

function Missing({ files }: { files: string[] }) {
  if (!files.length) return null;
  return (
    <details className="live2d-missing">
      <summary>缺失 {files.length} 个引用文件</summary>
      <ul>
        {files.slice(0, 20).map(file => (
          <li key={file}><code>{file}</code></li>
        ))}
      </ul>
      {files.length > 20 && <small className="muted">另有 {files.length - 20} 个未列出</small>}
    </details>
  );
}

function AvatarThumb({ name, iconUrl, broken = false }: { name: string; iconUrl?: string | null; broken?: boolean }) {
  if (iconUrl) {
    return (
      <div className={'live2d-avatar' + (broken ? ' broken' : '')}>
        <img src={iconUrl} alt={name} loading="lazy" />
      </div>
    );
  }
  const initial = (name || '宠').trim().slice(0, 1).toUpperCase();
  return (
    <div className={'live2d-avatar placeholder' + (broken ? ' broken' : '')} aria-hidden="true">
      <svg viewBox="0 0 48 48" width="28" height="28" fill="none">
        <path
          d="M12 28L13.5 13L20.5 18.5Q24 17 27.5 18.5L34.5 13L36 28Q36 37 24 37Q12 37 12 28Z"
          fill="currentColor"
          opacity="0.18"
        />
        <path
          d="M12 28L13.5 13L20.5 18.5Q24 17 27.5 18.5L34.5 13L36 28Q36 37 24 37Q12 37 12 28Z"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinejoin="round"
        />
      </svg>
      <span>{initial}</span>
    </div>
  );
}

function CapabilityChips({ caps }: { caps?: Capabilities }) {
  if (!caps || (!caps.motionGroups && !caps.expressions && !caps.mouth && !caps.gaze)) return null;
  const chips: { label: string; tone?: 'accent' | 'warn' }[] = [];
  if (caps.mouth) chips.push({ label: caps.verified ? '口型同步' : '标准口型' });
  if (caps.gaze) chips.push({ label: caps.verified ? '视线跟随' : '标准视线' });
  if (caps.emotions) chips.push({ label: `${caps.emotions} 种情绪`, tone: 'accent' });
  if (caps.toggles) chips.push({ label: `${caps.toggles} 项换装`, tone: 'accent' });
  if (caps.expressions) chips.push({ label: `${caps.expressions} 个表情` });
  chips.push({ label: caps.motionGroups ? `${caps.motionGroups} 组动作` : '参数手势驱动' });
  if (caps.unadapted.includes('idle')) {
    chips.push({ label: '待机动作待映射', tone: 'warn' });
  }
  return (
    <div className="live2d-chip-row">
      {chips.map(chip => (
        <span key={chip.label} className={'live2d-chip' + (chip.tone ? ' ' + chip.tone : '')}>
          {chip.label}
        </span>
      ))}
    </div>
  );
}

function StageControlDrawer({
  companion,
  disabled,
  onCommand,
}: {
  companion?: CompanionState;
  disabled: boolean;
  onCommand: (payload: Record<string, unknown>) => void;
}) {
  if (!companion?.available) return null;
  const curScale = typeof companion.scale === 'number' ? companion.scale : 1;
  const halfDock = Boolean(companion.half_body_dock);
  const toggles = companion.toggles || [];
  const activeSet = new Set(companion.active_toggles || []);

  return (
    <div className="live2d-stage-drawer" aria-label="桌面舞台与换装控制">
      <div className="live2d-stage-row">
        <div className="live2d-stage-group">
          <span className="live2d-stage-label">尺寸</span>
          <div className="live2d-seg">
            {[
              { label: '75%', value: 0.75 },
              { label: '100%', value: 1.0 },
              { label: '125%', value: 1.25 },
              { label: '150%', value: 1.5 },
            ].map(opt => (
              <button
                key={opt.label}
                type="button"
                className={Math.abs(curScale - opt.value) < 0.04 ? 'active' : ''}
                disabled={disabled}
                onClick={() => onCommand({ scale: opt.value })}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        <div className="live2d-stage-group">
          <span className="live2d-stage-label">摆放</span>
          <div className="live2d-seg">
            <button
              type="button"
              className={!halfDock ? 'active' : ''}
              disabled={disabled}
              onClick={() => onCommand({ half_body_dock: false })}
            >
              全身自由
            </button>
            <button
              type="button"
              className={halfDock ? 'active' : ''}
              disabled={disabled}
              onClick={() => onCommand({ half_body_dock: true })}
            >
              半身贴任务栏
            </button>
          </div>
        </div>

        <div className="live2d-stage-group">
          <span className="live2d-stage-label">试播</span>
          <div className="live2d-mini-actions">
            {[
              { label: '挥手', action: 'waving' },
              { label: '点头', action: 'nod' },
              { label: '歪头', action: 'tilt' },
            ].map(item => (
              <button
                key={item.action}
                type="button"
                disabled={disabled}
                onClick={() => onCommand({ action: item.action })}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {companion.live2d && toggles.length > 0 && (
        <div className="live2d-stage-row">
          <span className="live2d-stage-label">装扮配件</span>
          <div className="live2d-toggle-pills">
            {toggles.map(name => {
              const on = activeSet.has(name);
              return (
                <button
                  key={name}
                  type="button"
                  className={'live2d-toggle-pill' + (on ? ' active' : '')}
                  aria-pressed={on}
                  disabled={disabled}
                  onClick={() =>
                    onCommand(on ? { disable_toggles: [name] } : { enable_toggles: [name] })
                  }
                >
                  {name}
                </button>
              );
            })}
            {activeSet.size > 0 && (
              <button
                type="button"
                className="live2d-toggle-reset"
                disabled={disabled}
                onClick={() => onCommand({ reset_toggles: true })}
              >
                恢复默认装扮
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function Live2DLibrary({
  client,
  settingsDirty = false,
  onChanged,
}: {
  client: AdminClient;
  settingsDirty?: boolean;
  onChanged?: () => void;
}) {
  const resource = useResource<Library>(client, path);
  const zipInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  const [busy, setBusy] = useState('');
  const [activate, setActivate] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [failed, setFailed] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<Model | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    folderInput.current?.setAttribute('webkitdirectory', '');
  }, []);

  const data = resource.data;
  const locked = !!busy || !data;

  const report = (message: string, error = false) => {
    setFeedback(message);
    setFailed(error);
  };
  const apply = (value: Library, message: string) => {
    resource.setData(value);
    if (message) report(message);
    onChanged?.();
  };

  const adapted = (caps?: Capabilities) => {
    if (!caps) return '';
    const found = [
      caps.motionGroups && `${caps.motionGroups} 组动作`,
      caps.expressions && `${caps.expressions} 个表情`,
      caps.emotions && `${caps.emotions} 种情绪`,
      caps.toggles && `${caps.toggles} 项装扮`,
    ].filter(Boolean);
    return found.length
      ? '已自动识别 ' + found.join('、') + '。'
      : '已启用基础参数手势与口型驱动。';
  };

  const upload = async (archive: Blob, source: string) => {
    if (!data) return;
    if (archive.size > data.maxArchiveBytes) {
      report(source + '超过 512 MB，无法导入。', true);
      return;
    }
    const activating = activate && !settingsDirty;
    setBusy('正在上传并解析模型…');
    report('');
    try {
      const result = await client.upload<ImportResult>(
        path + '/import?activate=' + activating,
        archive,
        'application/zip',
      );
      if (!mounted.current) return;
      const imported = result.imported;
      apply(
        result,
        `已导入“${imported.name}”。` +
          adapted(imported.caps) +
          (result.activated ? '已即时切换为当前桌宠形象。' : '可在下方列表随时切换。') +
          (result.profile ? `已在模型目录生成可编辑档案 ${result.profile}。` : '') +
          (imported.status === 'warning' ? ' ' + imported.message : ''),
      );
    } catch (error) {
      if (mounted.current) {
        report(source + '导入失败：' + (error instanceof Error ? error.message : '请稍后重试'), true);
      }
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const importFolder = async (files: File[]) => {
    if (!files.length || !data) return;
    setBusy('正在打包所选模型文件夹…');
    report('');
    let archive: Blob;
    try {
      archive = await storeZip(
        files.map(file => ({ path: file.webkitRelativePath || file.name, file })),
      );
    } catch (error) {
      if (mounted.current) {
        setBusy('');
        report('文件夹打包失败：' + (error instanceof Error ? error.message : '请改用 ZIP 导入'), true);
      }
      return;
    }
    if (mounted.current) await upload(archive, '文件夹');
  };

  const change = async (action: 'select' | 'clear', model?: Model) => {
    if (locked || settingsDirty) return;
    setBusy(action === 'select' ? '正在切换形象…' : '正在恢复默认外观…');
    report('');
    try {
      const value = await client.request<Library>(
        path + '/' + action,
        'POST',
        action === 'select' ? { id: model!.id } : undefined,
      );
      if (mounted.current) {
        apply(value, action === 'select' ? `已切换为“${model!.name}”。` : '已恢复默认几何外观。');
      }
    } catch (error) {
      if (mounted.current) report(error instanceof Error ? error.message : '操作失败', true);
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const sendStageCommand = async (payload: Record<string, unknown>) => {
    if (locked) return;
    try {
      const value = await client.request<Library>(path + '/control', 'POST', payload);
      if (mounted.current) resource.setData(value);
    } catch (error) {
      if (mounted.current) report(error instanceof Error ? error.message : '控制失败', true);
    }
  };

  const toggleLive2DRender = async (enabled: boolean) => {
    if (locked || settingsDirty) return;
    setBusy(enabled ? '正在开启桌面桌宠…' : '正在隐藏桌面桌宠…');
    report('');
    try {
      const value = await client.request<Library>(path + '/render', 'POST', { enabled });
      if (mounted.current) {
        apply(
          value,
          enabled ? '已开启桌面悬浮桌宠。' : '已隐藏桌面悬浮桌宠，已选形象仍保留。',
        );
      }
    } catch (error) {
      if (mounted.current) report(error instanceof Error ? error.message : '切换失败', true);
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const remove = async (model: Model) => {
    if (locked || (model.current && settingsDirty)) return;
    setBusy('正在删除模型…');
    report('');
    try {
      const value = await client.request<DeleteResult>(path + '/delete', 'POST', { id: model.id });
      if (!mounted.current) return;
      setConfirmDelete(null);
      apply(
        value,
        value.clearedCurrent
          ? `已删除“${model.name}”，并恢复默认外观。`
          : `已删除“${model.name}”。`,
      );
    } catch (error) {
      if (mounted.current) {
        setConfirmDelete(null);
        report(error instanceof Error ? error.message : '删除失败', true);
      }
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const current = data?.current;
  const live2dEnabled = data?.live2dEnabled !== false;
  const items = data?.items || [];
  const sortedItems = [...items].sort((a, b) => Number(b.current) - Number(a.current));
  const currentInLibrary = Boolean(current?.path && items.some(item => item.current));
  const externalCurrent = Boolean(current?.path && !currentInLibrary);

  return (
    <section
      className={'panel live2d-library' + (dragging ? ' drag-over' : '')}
      aria-label="桌宠形象"
      onDragOver={ev => {
        ev.preventDefault();
        if (!locked) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={ev => {
        ev.preventDefault();
        setDragging(false);
        if (locked) return;
        const file = Array.from(ev.dataTransfer.files || []).find(f =>
          f.name.toLowerCase().endsWith('.zip'),
        );
        if (file) void upload(file, '压缩包');
      }}
    >
      <div className="live2d-render-row">
        <div className="live2d-render-info">
          <div className="live2d-render-title">
            <label htmlFor="live2d-render-switch">桌面悬浮桌宠</label>
            <span className={'live2d-render-pill' + (live2dEnabled ? ' on' : ' off')}>
              {live2dEnabled ? '已开启' : '已隐藏'}
            </span>
          </div>
          <small className="muted">
            {live2dEnabled
              ? '在桌面显示 Live2D 悬浮角色；关闭后可降低内存占用，工作台与渠道照常运行。'
              : '桌面悬浮角色已隐藏，已选形象仍保留；随时打开右侧开关即可恢复。'}
          </small>
        </div>
        <div className="dsh-setting-control">
          <input
            id="live2d-render-switch"
            type="checkbox"
            role="switch"
            className="toggle"
            aria-label="开启桌面悬浮桌宠"
            checked={live2dEnabled}
            disabled={locked || settingsDirty}
            onChange={event => void toggleLive2DRender(event.target.checked)}
          />
        </div>
      </div>

      <div className="live2d-library-head">
        <div className="live2d-import-info">
          <div className="live2d-import-title">
            <strong>角色形象库</strong>
            {data && <span className="count-badge">{items.length}</span>}
          </div>
          <div className="live2d-import-subrow">
            <small className="muted">支持拖入 .zip 压缩包或选择模型文件夹（Cubism 3 / 4 / 5）</small>
            <label className="live2d-auto-use">
              <input
                type="checkbox"
                checked={activate && !settingsDirty}
                disabled={!!busy || settingsDirty}
                onChange={event => setActivate(event.target.checked)}
              />
              导入后立即启用
            </label>
          </div>
        </div>

        <div className="live2d-import-actions">
          <button type="button" className="primary" disabled={locked} onClick={() => zipInput.current?.click()}>
            导入 ZIP
          </button>
          <button type="button" disabled={locked} onClick={() => folderInput.current?.click()}>
            选择文件夹
          </button>
          <button type="button" disabled={!!busy} onClick={resource.reload} title="重新扫描本地形象库">
            刷新
          </button>
        </div>
      </div>

      <input
        ref={zipInput}
        type="file"
        hidden
        accept=".zip,application/zip"
        aria-label="选择 Live2D 模型压缩包"
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) void upload(file, '压缩包');
        }}
      />
      <input
        ref={folderInput}
        type="file"
        hidden
        multiple
        aria-label="选择 Live2D 模型文件夹"
        onChange={event => {
          const files = Array.from(event.target.files || []);
          event.target.value = '';
          void importFolder(files);
        }}
      />

      {settingsDirty && (
        <p className="settings-note">上方设置有未保存的修改，请先保存或刷新后再切换形象。</p>
      )}
      {busy && (
        <div className="resource-loading" role="status">
          <i aria-hidden="true" />
          {busy}
        </div>
      )}
      <ResourceStatus {...resource} />
      {feedback && <Notice error={failed}>{feedback}</Notice>}

      {current && !current.path && (
        <div className="live2d-default-banner">
          <AvatarThumb name="默认" />
          <div className="live2d-card-main">
            <div className="live2d-card-title-row">
              <strong>默认几何桌宠</strong>
              <span className="live2d-active-pill">使用中</span>
            </div>
            <small className="muted">启动时桌宠保持隐藏。可在托盘选择“打开桌宠”显示几何形象，或在此选择 Live2D 模型。</small>
          </div>
          <StageControlDrawer
            companion={data?.companion}
            disabled={locked}
            onCommand={payload => void sendStageCommand(payload)}
          />
        </div>
      )}

      {externalCurrent && current && (
        <article className="live2d-card active">
          <div className="live2d-card-top">
            <AvatarThumb
              name={current.path.split(/[\\/]/).slice(-2, -1)[0] || '外部模型'}
              iconUrl={current.iconUrl}
              broken={current.status === 'error'}
            />
            <div className="live2d-card-main">
              <div className="live2d-card-title-row">
                <strong title={current.path}>
                  {current.path.split(/[\\/]/).slice(-2, -1)[0] || '库外自定义模型'}
                </strong>
                <span className="live2d-active-pill">使用中 · 库外路径</span>
                <StatusTag status={current.status} />
              </div>
              <small className="live2d-subpath" title={current.path}>{current.path}</small>
              <CapabilityChips caps={current.caps} />
              {current.status !== 'ok' && <p className="live2d-issue-text">{current.message}</p>}
              <Missing files={current.missing} />
            </div>
            <div className="live2d-card-actions">
              <button
                type="button"
                disabled={locked || settingsDirty}
                onClick={() => void change('clear')}
              >
                恢复默认外观
              </button>
            </div>
          </div>
          <StageControlDrawer
            companion={data?.companion}
            disabled={locked}
            onCommand={payload => void sendStageCommand(payload)}
          />
        </article>
      )}

      {data && !items.length && (
        <div className="live2d-empty-box">
          <p>形象库中还没有 Live2D 模型</p>
          <small className="muted">把下载好的模型 .zip 直接拖到这里，或点击右上角「导入 ZIP」即可添加。</small>
        </div>
      )}

      {!!sortedItems.length && (
        <div className="live2d-gallery">
          {sortedItems.map(model => (
            <article
              className={
                'live2d-card' +
                (model.current ? ' active' : '') +
                (model.status === 'error' ? ' is-error' : '')
              }
              key={model.id}
            >
              <div className="live2d-card-top">
                <AvatarThumb
                  name={model.name}
                  iconUrl={model.iconUrl}
                  broken={model.status === 'error'}
                />
                <div className="live2d-card-main">
                  <div className="live2d-card-title-row">
                    <strong title={model.path}>{model.name}</strong>
                    {model.current && <span className="live2d-active-pill">使用中</span>}
                    <StatusTag status={model.status} />
                  </div>
                  <CapabilityChips caps={model.caps} />
                  {model.status !== 'ok' && <p className="live2d-issue-text">{model.message}</p>}
                  <Missing files={model.missing} />
                </div>
                <div className="live2d-card-actions">
                  {model.current ? (
                    <button
                      type="button"
                      disabled={locked || settingsDirty}
                      onClick={() => void change('clear')}
                    >
                      恢复默认外观
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="primary"
                      disabled={locked || settingsDirty || model.status === 'error'}
                      onClick={() => void change('select', model)}
                    >
                      设为桌宠形象
                    </button>
                  )}
                  <button
                    type="button"
                    className="danger"
                    disabled={locked || (model.current && settingsDirty)}
                    onClick={() => setConfirmDelete(model)}
                  >
                    删除
                  </button>
                </div>
              </div>

              {model.current && (
                <StageControlDrawer
                  companion={data?.companion}
                  disabled={locked}
                  onCommand={payload => void sendStageCommand(payload)}
                />
              )}
            </article>
          ))}
        </div>
      )}

      {data && (
        <div className="live2d-footer-meta">
          <span>存储目录：<code>{data.modelsDir}</code></span>
          <span>· 备份默认不含模型文件，桌宠上支持 <code>Ctrl + 滚轮</code> 无级缩放</span>
        </div>
      )}

      {confirmDelete && (
        <Modal
          title="删除桌宠形象"
          onClose={() => {
            if (!busy) setConfirmDelete(null);
          }}
        >
          <p>
            {confirmDelete.current
              ? `“${confirmDelete.name}”当前正在使用中。删除后会移除本地模型文件并即时恢复为默认外观。`
              : `确定要删除“${confirmDelete.name}”吗？此操作会永久删除本地模型文件夹，无法撤销。`}
          </p>
          <p className="muted">
            <code>{confirmDelete.path}</code>
          </p>
          <div className="form-actions">
            <button type="button" disabled={!!busy} onClick={() => setConfirmDelete(null)}>
              取消
            </button>
            <button
              type="button"
              className="danger"
              disabled={!!busy}
              onClick={() => void remove(confirmDelete)}
            >
              {busy ? '删除中…' : '确认删除'}
            </button>
          </div>
        </Modal>
      )}
    </section>
  );
}
