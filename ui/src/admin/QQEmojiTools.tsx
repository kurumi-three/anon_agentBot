import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Notice } from './common';

const path = '/qq/emojis';
type Delivery = { state: string; created: number; detail: string; receiptReceived: boolean; channel: string };
type Readiness = { channelEnabled: boolean; sendingEnabled: boolean; groupAllowed: boolean; friendAllowed: boolean; atOnly: boolean; connection: { state: string }; enabledCount: number; emotions: Record<string, number>; recent: Delivery[] };
const deliveryLabels: Record<string, string> = { pending: '等待发送', sending: '正在发送', sent: 'QQ 已确认发送成功', revoked: '已停止发送', uncertain: '发送结果待确认' };

export function QQEmojiReadiness({ client, refreshKey, unsaved }: { client: AdminClient; refreshKey: string; unsaved: boolean }) {
  const [data, setData] = useState<Readiness | null>(null);
  const [error, setError] = useState('');
  const lastJsonRef = useRef('');
  useEffect(() => {
    let active = true;
    const load = async () => {
      if (document.visibilityState === 'hidden' || document.documentElement.dataset.settingsVisible === 'false') return;
      try {
        const value = await client.request<Readiness>(path + '/status');
        if (!active) return;
        const nextJson = JSON.stringify(value);
        if (nextJson !== lastJsonRef.current) {
          lastJsonRef.current = nextJson;
          setData(value);
        }
        setError(prev => (prev ? '' : prev));
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : '无法读取表情发送状态');
      }
    };
    void load();
    const timer = setInterval(() => void load(), 10000);
    document.addEventListener('visibilitychange', load);
    window.addEventListener('personai:admin-visibility', load);
    return () => {
      active = false;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', load);
      window.removeEventListener('personai:admin-visibility', load);
    };
  }, [client, refreshKey]);
  return <div className="qq-emoji-readiness" aria-label="表情发送状态">
    {unsaved && <Notice>上方设置尚未保存。这里显示的是已保存并实际生效的配置。</Notice>}
    {error && <Notice error>{error}</Notice>}
    {data && <>
      <p><strong>{data.sendingEnabled ? '表情发送总开关：已开启' : '表情发送总开关：已关闭'}</strong> · QQ {data.channelEnabled && data.connection.state === 'connected' ? '已连接' : '未连接'} · 可用素材 {data.enabledCount} 张</p>
      {!data.sendingEnabled && <Notice error>请打开上方“允许发送表情包”并保存；同步收藏或勾选群工具后，仍需要开启这个总开关。</Notice>}
      <p className="settings-note">群聊工具：{data.groupAllowed ? '已授权' : '未授权或未设置群白名单'}；好友工具：{data.friendAllowed ? '已授权' : '未授权或未设置好友白名单'}。{data.atOnly && '群聊需在 QQ 输入 @ 后从成员列表点选机器人，手打 @昵称 不会触发。'}</p>
      <p className="settings-note">可用情绪：{Object.entries(data.emotions).filter(([, count]) => count > 0).map(([label, count]) => `${label} ${count} 张`).join(' · ') || '暂无'}</p>
      <details><summary>最近表情发送记录{data.recent.length ? `（${data.recent.length}）` : ''}</summary>
        {!data.recent.length && <p className="settings-note">还没有表情进入发送队列。请先确认总开关、会话工具授权和对应情绪的素材。</p>}
        {data.recent.map((item, index) => <p className="settings-note" key={`${item.created}-${index}`}><time>{new Date(item.created * 1000).toLocaleString()}</time> · {item.channel === 'group' ? '群聊' : '私聊'} · <strong>{deliveryLabels[item.state] || item.state}</strong>{item.detail && `：${item.detail}`}</p>)}
      </details>
    </>}
  </div>;
}

type Result = { classified: number; skipped: number; failed: number; remaining: number; note: string; errors: string[] };
type Job = { id: string; state: string; result: Result | null; error: string };
type Info = { job: Job | null; model: { available: boolean; model: string; provider: string; reason: string }; maxBatch: number };
export function QQEmojiClassifier({ client, pending, disabled, onBusy, onComplete }: { client: AdminClient; pending: number; disabled: boolean; onBusy: (busy: boolean) => void; onComplete: () => void }) {
  const [info, setInfo] = useState<Info | null>(null);
  const [version, setVersion] = useState(0);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState('');
  const callbacks = useRef({ onBusy, onComplete }); callbacks.current = { onBusy, onComplete };
  const mounted = useRef(true);
  const completed = useRef('');
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const value = await client.request<Info>(path + '/classify');
        if (!active) return;
        setInfo(value); setError('');
        const running = value.job?.state === 'running';
        callbacks.current.onBusy(running);
        if (running) timer = setTimeout(() => void poll(), 1000);
        else {
          setCancelling(false);
          if (value.job && completed.current !== value.job.id) { completed.current = value.job.id; callbacks.current.onComplete(); }
        }
      } catch (e) { if (active) setError(e instanceof Error ? e.message : '无法读取分类状态'); }
    };
    void poll();
    return () => { active = false; if (timer) clearTimeout(timer); };
  }, [client, version]);
  const start = async () => {
    setStarting(true); setError(''); callbacks.current.onBusy(true);
    try {
      const job = await client.request<Job>(path + '/classify', 'POST');
      if (mounted.current) { setInfo(previous => previous ? { ...previous, job } : previous); setVersion(value => value + 1); }
    } catch (e) { if (mounted.current) { setError(e instanceof Error ? e.message : '分类失败'); callbacks.current.onBusy(false); } }
    finally { if (mounted.current) setStarting(false); }
  };
  const cancel = async () => {
    if (!info?.job) return;
    setCancelling(true);
    try { await client.request(path + '/classify/' + info.job.id + '/cancel', 'POST'); if (mounted.current) setVersion(value => value + 1); }
    catch (e) { if (mounted.current) { setCancelling(false); setError(e instanceof Error ? e.message : '停止分类失败'); } }
  };
  const running = info?.job?.state === 'running';
  const result = !running ? info?.job?.result : null;
  return <div className="qq-emoji-classifier" aria-label="表情自动分类">
    <div className="row-actions"><strong>自动分类 · 待标注 {pending} 张</strong><button disabled={disabled || starting || running || !pending || !info?.model.available} onClick={() => void start()}>{starting || running ? '分类中…' : '自动分类未标注表情'}</button>{running && <button disabled={cancelling} onClick={() => void cancel()}>{cancelling ? '正在停止…' : '停止分类'}</button>}</div>
    <p className="settings-note">{info?.model.available ? `使用 ${info.model.provider || info.model.model}${info.model.provider ? ' / ' + info.model.model : ''}。点击后会发送表情缩略图给该模型，产生模型用量；每批最多 ${info.maxBatch} 张，可中途停止。` : info?.model.reason || '正在检查视觉模型…'} 仅处理未标注且启用的素材，保留名称、手工标签和停用状态。</p>
    {error && <Notice error>{error} <button onClick={() => setVersion(value => value + 1)}>重新检查</button></Notice>}
    {!running && info?.job?.state === 'failed' && <Notice error>{info.job.error}</Notice>}
    {running && <p className="settings-note">正在后台识别情绪和画面描述，可以离开此页，稍后回来查看结果。</p>}
    {result && <Notice error={result.failed > 0}>已分类 {result.classified} 张，跳过 {result.skipped} 张，失败 {result.failed} 张，仍待分类 {result.remaining} 张。{result.note}{result.errors.join('；')}</Notice>}
  </div>;
}
