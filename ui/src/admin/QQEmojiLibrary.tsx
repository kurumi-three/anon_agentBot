import { useEffect, useId, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { QQEmojiClassifier, QQEmojiReadiness } from './QQEmojiTools';
import { Modal, Notice, Pager, ResourceStatus, useResource } from './common';
import { confirmAction } from '../components/ConfirmDialog';

export type Emoji = { id: string; name: string; mediaType: string; bytes: number; frames: number; emotions: string[]; tags: string[]; enabled: boolean; description?: string; labelSource?: string };
type SyncResult = { total: number; processed: number; imported: number; duplicates: number; failed: number; remaining: number; note: string; errors: string[] };
type SyncJob = { id: string; state: string; error: string; result: SyncResult | null };
type Catalog = { unclassifiedCount?: number; items: Emoji[]; revision: string; emotions: Record<string, string>; maxImportBytes: number; maxItems: number };
const path = '/qq/emojis';
const pageSize = 12;

function Preview({ client, item }: { client: AdminClient; item: Emoji }) {
  const [src, setSrc] = useState('');
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    const reader = new FileReader();
    setSrc(''); setFailed(false);
    void client.download(path + '/' + item.id + '/image').then(blob => {
      if (!active) return;
      reader.onload = () => { if (active) setSrc(String(reader.result || '')); };
      reader.onerror = () => { if (active) setFailed(true); };
      reader.readAsDataURL(blob);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; if (reader.readyState === FileReader.LOADING) reader.abort(); };
  }, [client, item.id]);
  return <div className="qq-emoji-preview">{src ? <img src={src} alt={item.name} /> : <span>{failed ? '预览不可用' : '加载预览…'}</span>}{item.frames > 1 && <small>GIF · {item.frames} 帧</small>}</div>;
}

export function QQEmojiLibrary({ client, settingsRevision = '', settingsDirty = false }: { client: AdminClient; settingsRevision?: string; settingsDirty?: boolean }) {
  const resource = useResource<Catalog>(client, path);
  const input = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  const [localBusy, setBusy] = useState(false);
  const [classifying, setClassifying] = useState(false);
  const [syncJob, setSyncJob] = useState<SyncJob | null>(null);
  const [syncPoll, setSyncPoll] = useState(0);
  const [syncError, setSyncError] = useState('');
  const [cancelling, setCancelling] = useState(false);
  const syncing = syncJob?.state === 'running';
  const busy = localBusy || syncing || classifying;
  const [feedback, setFeedback] = useState('');
  const [failed, setFailed] = useState(false);
  const [page, setPage] = useState(0);
  const [editing, setEditing] = useState<Emoji | null>(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const value = await client.request<{ job: SyncJob | null }>(path + '/sync');
        if (!active) return;
        setSyncError(''); setSyncJob(value.job);
        if (value.job?.state === 'running') {
          timer = setTimeout(() => void poll(), 800);
        } else if (value.job) {
          setCancelling(false); resource.reload();
          const result = value.job.result;
          setFailed(value.job.state === 'failed' || !!result?.failed || !!result?.remaining);
          setFeedback(result
            ? `QQ 收藏：已导入 ${result.imported} 张，重复 ${result.duplicates} 张，失败 ${result.failed} 张` + (result.remaining ? `，未处理 ${result.remaining} 张。` : '。') + result.note + result.errors.join('；')
            : value.job.error || '同步已结束');
        }
      } catch (e) {
        if (active) setSyncError(e instanceof Error ? e.message : '无法读取同步状态');
      }
    };
    void poll();
    return () => { active = false; if (timer) clearTimeout(timer); };
  }, [client, syncPoll]);
  const startSync = async () => {
    if (busy) return;
    setBusy(true); setFailed(false); setFeedback(''); setSyncError(''); setCancelling(false);
    try {
      const job = await client.request<SyncJob>(path + '/sync', 'POST');
      if (mounted.current) { setSyncJob(job); setSyncPoll(value => value + 1); }
    } catch (e) {
      if (mounted.current) { setFailed(true); setFeedback(e instanceof Error ? e.message : '同步失败'); }
    } finally { if (mounted.current) setBusy(false); }
  };
  const cancelSync = async () => {
    if (!syncJob || cancelling) return;
    setCancelling(true);
    try { await client.request(path + '/sync/' + syncJob.id + '/cancel', 'POST'); setSyncPoll(value => value + 1); }
    catch (e) { setCancelling(false); setSyncError(e instanceof Error ? e.message : '停止同步失败'); }
  };
  const data = resource.data;
  const currentPage = Math.min(page, Math.max(0, Math.ceil((data?.items.length || 0) / pageSize) - 1));
  const publish = (saved: Catalog) => { resource.setData(saved); setFailed(false); };
  const importFiles = async (files: File[]) => {
    if (!data || busy) return;
    setBusy(true); setFeedback(''); setFailed(false);
    let imported = 0, duplicates = 0;
    const failures: string[] = [];
    try {
      for (const file of files) {
        if (!mounted.current) break;
        if (!file.size || file.size > data.maxImportBytes) { failures.push(file.name + '：请选择不超过 8 MB 的图片'); continue; }
        try {
          const saved = await client.upload<Catalog & { duplicate: boolean }>(path + '/import?name=' + encodeURIComponent(file.name), file, file.type || 'application/octet-stream');
          if (!mounted.current) break;
          resource.setData(saved);
          if (saved.duplicate) duplicates++; else imported++;
        } catch (e) { failures.push(file.name + '：' + (e instanceof Error ? e.message : '导入失败')); }
      }
      if (mounted.current) {
        setPage(0); setFailed(failures.length > 0);
        setFeedback(`已导入 ${imported} 张，重复 ${duplicates} 张。` + failures.slice(0, 3).join('；') + (failures.length > 3 ? `；另有 ${failures.length - 3} 张失败` : ''));
      }
    } finally { if (mounted.current) setBusy(false); }
  };
  const remove = async (item: Emoji) => {
    if (!data || busy) return;
    const ok = await confirmAction({
      title: `删除表情「${item.name}」？`,
      description: '尚未发送的该表情也会停止发送。',
      confirmLabel: '删除',
      tone: 'danger',
    });
    if (!ok) return;
    setBusy(true); setFeedback('');
    try { publish(await client.request<Catalog>(path + '/' + item.id, 'DELETE', { revision: data.revision })); setFeedback('表情已删除'); }
    catch (e) { setFailed(true); setFeedback(e instanceof Error ? e.message : '删除失败'); }
    finally { setBusy(false); }
  };
  return <section className="panel qq-emoji-library" aria-label="QQ 表情库">
    <div className="settings-section-heading"><div><h2>表情库{data && <span className="count-badge">{data.items.length}</span>}</h2><p className="muted">同步机器人账号的 QQ 收藏，或导入 PNG、JPG、GIF，设置情绪和标签。GIF 预览显示首帧，发送时保留动画。</p></div><div className="row-actions"><button disabled={busy || !!editing} onClick={resource.reload}>刷新表情</button><button disabled={busy || !data || !!editing} onClick={() => void startSync()}>同步 QQ 收藏</button><button className="primary" disabled={busy || !data || !!editing} onClick={() => input.current?.click()}>{busy ? '处理中…' : '导入表情'}</button></div></div>
    <QQEmojiReadiness client={client} refreshKey={settingsRevision + (data?.revision || '')} unsaved={settingsDirty} />
    <QQEmojiClassifier client={client} pending={data?.unclassifiedCount || 0} disabled={localBusy || syncing || !!editing} onBusy={setClassifying} onComplete={resource.reload} />
    <input ref={input} type="file" hidden multiple accept="image/png,image/jpeg,image/gif" aria-label="选择表情图片" onChange={event => { const files = Array.from(event.target.files || []); event.target.value = ''; void importFiles(files); }} />
    <p className="settings-note">需要开启上方“允许发送表情包”；好友和群还需勾选“发送表情”工具。每轮最多一张，同会话冷却 30 秒。</p>
    <p className="settings-note">同步需要 QQ 渠道已连接，读取 NapCat 当前登录账号的收藏；其他 QQ 账号需先让机器人收藏。一批最多读取 200 张，重复同步保留已有标签和停用状态。新表情默认“日常”，可编辑情绪。</p>
    {syncing && <div className="row-actions" role="status"><span>{cancelling ? '正在停止，已导入的表情会保留…' : '正在后台同步 QQ 收藏，可离开此页，稍后回来查看结果…'}</span><button disabled={cancelling} onClick={() => void cancelSync()}>停止同步</button></div>}
    {syncError && <Notice error>{syncError} <button onClick={() => setSyncPoll(value => value + 1)}>重试读取状态</button></Notice>}
    <ResourceStatus {...resource} />{feedback && <Notice error={failed}>{feedback}</Notice>}
    {data && !data.items.length && <p className="qq-emoji-empty">还没有表情。同步 QQ 收藏或导入后可点击“编辑标签”，选择开心、赞同、疑惑等情绪。</p>}
    <div className="qq-emoji-grid">{data?.items.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map(item => <article className={'qq-emoji-card' + (item.enabled ? '' : ' inactive')} key={item.id}>
      <Preview client={client} item={item} /><div className="qq-emoji-copy"><strong title={item.name}>{item.name}</strong><small>{item.emotions.map(value => data.emotions[value] || value).join(' · ')}{!item.enabled && ' · 已停用'}</small><p>{item.description || item.tags.join('、') || '暂无标签'}</p><small>{item.labelSource === 'auto' ? '自动分类 · 可修改' : item.labelSource === 'manual' ? '手工标签' : '待自动分类'}</small></div>
      <div className="row-actions"><button disabled={busy} onClick={() => setEditing(item)}>编辑标签</button><button className="danger" disabled={busy} aria-label={'删除表情 ' + item.name} onClick={() => void remove(item)}>删除</button></div>
    </article>)}</div>
    {!!data?.items.length && <Pager disabled={busy || !!editing} label={`${currentPage + 1} / ${Math.ceil(data.items.length / pageSize)} 页`} previous={currentPage ? () => setPage(currentPage - 1) : undefined} next={(currentPage + 1) * pageSize < data.items.length ? () => setPage(currentPage + 1) : undefined} />}
    {editing && data && <EmojiEditor client={client} item={editing} catalog={data} onClose={() => setEditing(null)} onSaved={saved => { publish(saved); setEditing(null); setFeedback('表情标签已保存'); }} />}
  </section>;
}

function EmojiEditor({ client, item, catalog, onClose, onSaved }: { client: AdminClient; item: Emoji; catalog: Catalog; onClose: () => void; onSaved: (value: Catalog) => void }) {
  const id = useId();
  const [name, setName] = useState(item.name);
  const [emotions, setEmotions] = useState(item.emotions);
  const [tags, setTags] = useState(item.tags.join('、'));
  const [enabled, setEnabled] = useState(item.enabled);
  const [description, setDescription] = useState(item.description || '');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const save = async () => {
    setSaving(true); setError('');
    try { onSaved(await client.request<Catalog>(path + '/' + item.id, 'PATCH', { revision: catalog.revision, name: name.trim(), emotions, tags: [...new Set(tags.split(/[,，、\n]/).map(value => value.trim()).filter(Boolean))], enabled, description })); }
    catch (e) { setError(e instanceof Error ? e.message : '保存失败'); }
    finally { setSaving(false); }
  };
  return <Modal title="编辑表情" onClose={() => { if (!saving) onClose(); }}><form onSubmit={event => { event.preventDefault(); void save(); }}>
    <Preview client={client} item={item} />
    <label htmlFor={id + '-name'}>名称</label><input id={id + '-name'} value={name} maxLength={80} required disabled={saving} onChange={event => setName(event.target.value)} />
    <fieldset disabled={saving}><legend>情绪（至少选择一种）</legend><div className="qq-emoji-emotions">{Object.entries(catalog.emotions).map(([value, label]) => <label className="check" key={value}><input type="checkbox" checked={emotions.includes(value)} onChange={event => setEmotions(previous => event.target.checked ? [...previous, value] : previous.filter(emotion => emotion !== value))} />{label}</label>)}</div></fieldset>
    <label htmlFor={id + '-tags'}>标签（逗号分隔，最多 12 个）</label><input id={id + '-tags'} value={tags} maxLength={371} disabled={saving} placeholder="收到、点头、赞同" onChange={event => setTags(event.target.value)} />
    <label htmlFor={id + '-description'}>画面描述</label><textarea id={id + '-description'} value={description} maxLength={160} disabled={saving} onChange={event => setDescription(event.target.value)} />
    <label className="check"><input type="checkbox" checked={enabled} disabled={saving} onChange={event => setEnabled(event.target.checked)} />允许机器人选择这张表情</label>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" disabled={saving} onClick={onClose}>取消</button><button className="primary" disabled={saving || !name.trim() || !emotions.length}>{saving ? '保存中…' : '保存表情'}</button></div>
  </form></Modal>;
}
