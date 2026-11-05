import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Notice, ResourceStatus, useResource } from './common';
import { storeZip } from '../lib/zip';

type Status = 'ok' | 'warning' | 'error' | 'default';
type Check = { status: Status; message: string; missing: string[] };
type Model = Check & { id: string; name: string; path: string; current: boolean };
type Library = { current: Check & { path: string }; items: Model[]; modelsDir: string; maxArchiveBytes: number };
type ImportResult = Library & { imported: Model; activated: boolean };

const path = '/appearance/live2d';
const statusLabel: Record<Status, string> = { ok: '可用', warning: '有提醒', error: '无法加载', default: '默认外观' };
const restartHint = '重启桌宠后生效。';

function StatusTag({ status }: { status: Status }) {
  return <span className={'tag live2d-status ' + status}>{statusLabel[status]}</span>;
}

function Missing({ files }: { files: string[] }) {
  if (!files.length) return null;
  return <details className="live2d-missing"><summary>缺失 {files.length} 个文件</summary>
    <ul>{files.slice(0, 20).map(file => <li key={file}><code>{file}</code></li>)}</ul>
    {files.length > 20 && <small className="muted">另有 {files.length - 20} 个未列出</small>}
  </details>;
}

export function Live2DLibrary({ client, settingsDirty = false, onChanged }: { client: AdminClient; settingsDirty?: boolean; onChanged?: () => void }) {
  const resource = useResource<Library>(client, path);
  const zipInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  const [busy, setBusy] = useState('');
  const [activate, setActivate] = useState(true);
  const [feedback, setFeedback] = useState('');
  const [failed, setFailed] = useState(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  // React does not type the directory picker attribute; Chromium and QtWebEngine support it.
  useEffect(() => { folderInput.current?.setAttribute('webkitdirectory', ''); }, []);
  const data = resource.data;
  const locked = !!busy || !data;

  const report = (message: string, error = false) => { setFeedback(message); setFailed(error); };
  const apply = (value: Library, message: string) => { resource.setData(value); report(message); onChanged?.(); };

  const upload = async (archive: Blob, source: string) => {
    if (!data) return;
    if (archive.size > data.maxArchiveBytes) { report(source + '超过 512 MB，无法导入。', true); return; }
    const activating = activate && !settingsDirty;
    setBusy('正在上传并检查模型…'); report('');
    try {
      const result = await client.upload<ImportResult>(path + '/import?activate=' + activating, archive, 'application/zip');
      if (!mounted.current) return;
      const imported = result.imported;
      apply(result, `已导入“${imported.name}”。` + (result.activated ? '已设为桌宠形象，' + restartHint : '可在下方列表切换。')
        + (imported.status === 'warning' ? ' ' + imported.message : ''));
    } catch (error) {
      if (mounted.current) report(source + '导入失败：' + (error instanceof Error ? error.message : '请稍后重试'), true);
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const importFolder = async (files: File[]) => {
    if (!files.length || !data) return;
    setBusy('正在打包所选文件夹…'); report('');
    let archive: Blob;
    try {
      archive = await storeZip(files.map(file => ({ path: file.webkitRelativePath || file.name, file })));
    } catch (error) {
      if (mounted.current) { setBusy(''); report('文件夹打包失败：' + (error instanceof Error ? error.message : '请改用 ZIP 导入'), true); }
      return;
    }
    if (mounted.current) await upload(archive, '文件夹');
  };

  const change = async (action: 'select' | 'clear', model?: Model) => {
    if (locked || settingsDirty) return;
    setBusy(action === 'select' ? '正在切换形象…' : '正在恢复默认外观…'); report('');
    try {
      const value = await client.request<Library>(path + '/' + action, 'POST', action === 'select' ? { id: model!.id } : undefined);
      if (mounted.current) apply(value, (action === 'select' ? `已切换到“${model!.name}”，` : '已恢复默认外观，') + restartHint);
    } catch (error) {
      if (mounted.current) report(error instanceof Error ? error.message : '操作失败', true);
    } finally {
      if (mounted.current) setBusy('');
    }
  };

  const current = data?.current;
  return <section className="panel live2d-library" aria-label="桌宠形象">
    <div className="settings-section-heading">
      <div><h2>桌宠形象{data && <span className="count-badge">{data.items.length}</span>}</h2>
        <p className="muted">导入 Live2D 模型（Cubism 3 及以上，含 .model3.json）的 ZIP 压缩包或模型文件夹，导入后可直接切换。</p></div>
      <div className="row-actions">
        <button disabled={locked} onClick={() => zipInput.current?.click()}>导入 ZIP</button>
        <button disabled={locked} onClick={() => folderInput.current?.click()}>选择模型文件夹</button>
        <button disabled={!!busy} onClick={resource.reload}>检查</button>
      </div>
    </div>
    <input ref={zipInput} type="file" hidden accept=".zip,application/zip" aria-label="选择 Live2D 模型压缩包"
      onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void upload(file, '压缩包'); }} />
    <input ref={folderInput} type="file" hidden multiple aria-label="选择 Live2D 模型文件夹"
      onChange={event => { const files = Array.from(event.target.files || []); event.target.value = ''; void importFolder(files); }} />
    <label className="check"><input type="checkbox" checked={activate && !settingsDirty} disabled={!!busy || settingsDirty}
      onChange={event => setActivate(event.target.checked)} />导入后设为桌宠形象</label>
    {settingsDirty && <p className="settings-note">上方外观设置有未保存的修改，请先保存或刷新，再切换形象。</p>}
    {current && <div className="live2d-current">
      <div className="live2d-copy"><strong>当前形象</strong><small title={current.path}>{current.path || '未设置'}</small><p>{current.message}</p><Missing files={current.missing} /></div>
      <div className="row-actions"><StatusTag status={current.status} />
        {current.path && <button disabled={locked || settingsDirty} onClick={() => void change('clear')}>恢复默认外观</button>}</div>
    </div>}
    {busy && <div className="resource-loading" role="status"><i aria-hidden="true" />{busy}</div>}
    <ResourceStatus {...resource} />{feedback && <Notice error={failed}>{feedback}</Notice>}
    {data && !data.items.length && <p className="live2d-empty">形象库还是空的。导入一个 Live2D 模型后会出现在这里。</p>}
    {!!data?.items.length && <div className="live2d-list">{data.items.map(model => <article className={'live2d-model' + (model.current ? ' current' : '')} key={model.id}>
      <div className="live2d-copy"><strong title={model.path}>{model.name}</strong><p>{model.message}</p><Missing files={model.missing} /></div>
      <div className="row-actions"><StatusTag status={model.status} />
        {model.current ? <span className="muted">使用中</span>
          : <button disabled={locked || settingsDirty || model.status === 'error'} onClick={() => void change('select', model)}>设为桌宠形象</button>}</div>
    </article>)}</div>}
    {data && <p className="settings-note">模型保存在 <code>{data.modelsDir}</code>；备份默认不包含模型文件。更换形象需重启桌宠才会生效。</p>}
  </section>;
}
