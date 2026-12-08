import { useState } from 'react';
import type { AdminClient } from './api';
import { Modal, Notice } from './common';

type Preview = {
  generation: string; digest: string; previousVersion: string; version: string;
  permissionsBefore: string[]; permissionsAfter: string[]; subscriptionsBefore: string[]; subscriptionsAfter: string[];
  runtimeBefore: string; runtimeAfter: string; runtimeFields: string[]; configFields: string[];
  skillFiles: string[]; skillMetadataChanged: boolean; toolStatus: 'pending_enable';
};

export function LocalUpgrade({ client, id, name, onClose, onCommit }: {
  client: AdminClient; id: string; name: string; onClose: () => void;
  onCommit: (body: Record<string, unknown>) => Promise<boolean>;
}) {
  const [path, setPath] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  async function submit() {
    setLoading(true); setError('');
    try {
      if (preview) {
        if (await onCommit({ action: 'plugin.upgrade_local', id, path: path.trim(), digest: preview.digest,
          generation: preview.generation, confirmed: true })) onClose();
        else setPreview(null);
      } else {
        setPreview(await client.request<Preview>('/plugins/' + encodeURIComponent(id) + '/upgrade-preview',
          'POST', { path: path.trim() }));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '读取升级预览失败');
    } finally { setLoading(false); }
  }
  const names = (items: string[]) => items.join('、') || '无';
  return <Modal title={'本地升级 · ' + name} onClose={onClose}>
    <form className="form-stack" onSubmit={e => { e.preventDefault(); void submit(); }}>
      <label>新版插件文件夹或 ZIP 路径<input required disabled={loading} value={path}
        onChange={e => { setPath(e.target.value); setPreview(null); setError(''); }} /></label>
      {error && <Notice error>{error}</Notice>}
      {preview && <section aria-label="升级预览">
        <h3>版本 {preview.previousVersion} → {preview.version}</h3>
        <p>权限用途　{names(preview.permissionsBefore)} → {names(preview.permissionsAfter)}</p>
        <p>事件订阅　{names(preview.subscriptionsBefore)} → {names(preview.subscriptionsAfter)}</p>
        <p>运行方式　{preview.runtimeBefore} → {preview.runtimeAfter}</p>
        <p>运行参数变更　{names(preview.runtimeFields)}</p>
        <p>配置字段变更　{names(preview.configFields)}</p>
        <p>Skill 文件变更　{names(preview.skillFiles)}{preview.skillMetadataChanged && '（声明已变更）'}</p>
        <p>动态工具待核验。升级后请在插件列表确认启用，届时获取新版工具。</p>
      </section>}
      <div className="form-actions"><button type="button" onClick={onClose}>取消</button>
        <button className="primary" disabled={loading || !path.trim()}>{preview ? '确认升级' : '预览升级'}</button></div>
    </form>
  </Modal>;
}
