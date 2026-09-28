import { useEffect, useState } from 'react';
import type { AdminClient } from './api';
import { Notice } from './common';

type RestoreStatus = {
  state: string; id?: string; fileCount?: number; bytes?: number;
  files?: string[]; skippedCount?: number; legacy?: boolean; message?: string; rollbackId?: string;
};

export function BackupRestore({ client }: { client: AdminClient }) {
  const [status, setStatus] = useState<RestoreStatus>({ state: 'none' });
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(true);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    client.request<RestoreStatus>('/restore').then(value => { if (active) setStatus(value); })
      .catch(reason => { if (active) setError(String(reason)); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [client]);

  const run = async (action: () => Promise<RestoreStatus>) => {
    setBusy(true); setError('');
    try { setStatus(await action()); setConfirmed(false); }
    catch (reason) { setError(reason instanceof Error ? reason.message : '恢复操作失败'); }
    finally { setBusy(false); }
  };
  const pending = status.state === 'pending' || status.state === 'applying';
  const downloadPrevious = async () => {
    setBusy(true); setError('');
    try {
      const blob = await client.download('/restore/rollback/download');
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a'); link.href = url; link.download = 'personai-before-restore.zip';
      link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) { setError(reason instanceof Error ? reason.message : '下载失败'); }
    finally { setBusy(false); }
  };
  return <section className="panel" data-resource="restore">
    <h2>从备份恢复</h2>
    <p>先检查备份内容，确认后在下次启动时恢复。覆盖同名配置、记忆和运行记录，备份中没有的文件保留。</p>
    <p className="muted">本机连接令牌保留；插件恢复后需要重新启用。其他 Windows 用户的加密模型凭据可能需要重新填写。恢复前会自动保留一份备份。</p>
    <label>选择备份 ZIP（最多 256 MB）<input type="file" accept=".zip,application/zip" disabled={busy || pending}
      onChange={event => {
        const selected = event.target.files?.[0] || null;
        const tooLarge = selected !== null && selected.size > 256 * 1024 * 1024;
        setFile(tooLarge ? null : selected); setConfirmed(false);
        setError(tooLarge ? '备份压缩包不能超过 256 MB' : '');
        setStatus({ state: 'none', rollbackId: status.rollbackId });
      }} /></label>
    <button disabled={!file || busy || pending} onClick={() => file && void run(() => client.upload<RestoreStatus>('/restore/preview', file))}>
      {busy ? '正在处理…' : '检查备份'}</button>
    {error && <Notice>{error}</Notice>}
    {status.message && <Notice>{status.message}</Notice>}
    {status.state === 'preview' && <>
      <p>可恢复 {status.fileCount} 个文件，共 {((status.bytes || 0) / 1024 / 1024).toFixed(1)} MB。跳过 {status.skippedCount || 0} 个缓存或运行文件。</p>
      <details><summary>查看文件清单（最多显示 100 项）</summary><ul>{status.files?.map(name => <li key={name}>{name}</li>)}</ul></details>
      <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我确认覆盖上述同名数据，并在退出后重新启动恢复</label>
      <button className="primary" disabled={!confirmed || busy} onClick={() => void run(() => client.request<RestoreStatus>(`/restore/${status.id}/schedule`, 'POST', { confirmed: true }))}>安排下次启动恢复</button>
    </>}
    {(status.state === 'preview' || status.state === 'pending') && <button disabled={busy} onClick={() => void run(() => client.request<RestoreStatus>(`/restore/${status.id}`, 'DELETE'))}>取消恢复</button>}
    {status.rollbackId && <button disabled={busy} onClick={() => void downloadPrevious()}>下载恢复前备份</button>}
  </section>;
}
