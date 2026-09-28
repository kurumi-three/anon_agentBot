import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Notice } from './common';

type Preview = { id: string; state: string; message: string };
type Job = { id: string; state: string; result?: Preview; error?: string };
export function VoicePreview({ client, disabled }: { client: AdminClient; disabled: boolean }) {
  const [text, setText] = useState('你好，我在这里。这是语音试听。');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState(false);
  const active = useRef(true);
  const running = useRef(false);
  const previewId = useRef('');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false; clearTimeout(timer.current);
      if (previewId.current) void client.request('/actions', 'POST', { action: 'speech.cancel', id: previewId.current }).catch(() => undefined);
    };
  }, [client]);
  const finish = (value: string, failed = false) => {
    running.current = false; previewId.current = ''; clearTimeout(timer.current);
    if (active.current) { setBusy(false); setMessage(value); setError(failed); }
  };
  const start = async () => {
    if (running.current || disabled || !text.trim()) return;
    running.current = true; setBusy(true); setError(false); setMessage('正在准备试听…');
    const deadline = Date.now() + 330000;
    const pollVoice = async () => {
      if (!active.current) return;
      try {
        const value = await client.request<Preview>('/voice-preview/' + encodeURIComponent(previewId.current));
        if (!active.current) return;
        setMessage(value.message || ({ pending: '等待桌宠播放', preparing: '正在生成语音…', synthesizing: '正在生成语音…', playing: '正在播放…' } as Record<string, string>)[value.state] || '试听已结束');
        if (['pending', 'preparing', 'synthesizing', 'playing'].includes(value.state)) {
          if (Date.now() > deadline) {
            await client.request('/actions', 'POST', { action: 'speech.cancel', id: previewId.current });
            finish('试听等待超时，已请求停止。', true);
          } else timer.current = setTimeout(() => void pollVoice(), 500);
        } else finish(value.message || '试听已结束', value.state === 'failed');
      } catch (e) {
        if (previewId.current) void client.request('/actions', 'POST', { action: 'speech.cancel', id: previewId.current }).catch(() => undefined);
        finish(e instanceof Error ? e.message : '读取试听状态失败', true);
      }
    };
    const accept = async (job: Job): Promise<void> => {
      if (job.state === 'running') {
        // Obtain even a late ID so unmount can cancel playback reliably.
        if (Date.now() > deadline) throw new Error('试听启动超时，请检查桌宠状态。');
        await new Promise(resolve => setTimeout(resolve, 500));
        return accept(await client.request<Job>('/jobs/' + encodeURIComponent(job.id)));
      }
      if (job.state !== 'completed' || !job.result?.id) throw new Error(job.error || '无法启动试听');
      previewId.current = job.result.id;
      if (!active.current) { await client.request('/actions', 'POST', { action: 'speech.cancel', id: previewId.current }); finish('试听已停止'); return; }
      void pollVoice();
    };
    try { await accept(await client.request<Job>('/actions', 'POST', { action: 'speech.preview', text: text.trim() })); }
    catch (e) { finish(e instanceof Error ? e.message : '试听失败', true); }
  };
  return <section className="panel"><h2>语音试听</h2><p className="muted">使用已保存的朗读配置，通过桌宠扬声器播放。文字会交给所选语音服务，离开此页会停止试听。</p>
    {disabled && <p className="muted">请先保存语音设置，再试听。</p>}
    <label>试听文字<textarea value={text} onChange={e => setText(e.target.value)} maxLength={500} rows={3} disabled={busy} /></label>
    <div className="form-actions"><button type="button" disabled={disabled || busy || !text.trim()} onClick={() => void start()}>播放试听</button><button type="button" disabled={!busy || !previewId.current} onClick={async () => {
      try { await client.request('/actions', 'POST', { action: 'speech.cancel', id: previewId.current }); setMessage('已请求停止试听…'); }
      catch (e) { setMessage(e instanceof Error ? e.message : '停止失败'); setError(true); }
    }}>停止试听</button></div>{message && <Notice error={error}>{message}</Notice>}
  </section>;
}
