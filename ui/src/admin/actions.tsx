import { useEffect, useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Notice } from './common';

type Job = { id?: string; state: string; error?: string; result?: { message?: string; ok?: boolean } | null };
type Pending = { id: string; label: string };

export function useAdminAction(client: AdminClient, scope: string, reload: () => void) {
  const key = 'personai-admin-operation:' + scope;
  const [pending, setPending] = useState<Pending | null>(() => {
    try {
      const value = JSON.parse(sessionStorage.getItem(key) || 'null') as Pending | null;
      return value && typeof value.id === 'string' && typeof value.label === 'string' ? value : null;
    } catch { return null; }
  });
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState(false);
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const submittingRef = useRef(false);

  useEffect(() => {
    if (!pending) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const finish = (text: string, failed: boolean) => {
      sessionStorage.removeItem(key);
      setPending(null); setMessage(text); setError(failed); reloadRef.current();
    };
    const poll = async () => {
      try {
        const job = await client.request<Job>('/jobs/' + encodeURIComponent(pending.id));
        if (!active) return;
        if (job.state === 'running') timer = setTimeout(poll, 600);
        else finish(job.state === 'completed' ? job.result?.message || (job.result?.ok === false ? pending.label + '未成功，请检查配置和日志。' : pending.label + '已完成') : job.error || '操作已取消', job.state !== 'completed' || job.result?.ok === false);
      } catch (failure) {
        if (active) finish((failure instanceof Error ? failure.message : '无法读取操作进度') + '；请刷新检查实际结果。', true);
      }
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [client, pending, key]);

  const run = async (body: Record<string, unknown>, label: string) => {
    if (pending || submittingRef.current) return false;
    submittingRef.current = true; setSubmitting(true); setMessage(''); setError(false);
    try {
      const job = await client.request<Job>('/actions', 'POST', body);
      if (job.state === 'running' && job.id) {
        const next = { id: job.id, label };
        sessionStorage.setItem(key, JSON.stringify(next)); setPending(next);
      } else {
        setMessage(job.error || job.result?.message || (job.result?.ok === false ? label + '未成功，请检查配置和日志。' : label + '已完成'));
        setError(job.state !== 'completed' || job.result?.ok === false); reloadRef.current();
      }
      return job.state === 'running' || job.state === 'completed';
    } catch (failure) {
      setMessage(failure instanceof Error ? failure.message : '操作失败'); setError(true);
      return false;
    } finally { submittingRef.current = false; setSubmitting(false); }
  };
  const report = (text: string, failed = false) => { setMessage(text); setError(failed); };
  return { busy: submitting || !!pending, pending, message, error, run, report };
}

export function ActionStatus({ action }: { action: ReturnType<typeof useAdminAction> }) {
  return <>{action.busy && <Notice>正在{action.pending?.label || '提交操作'}…完成后会自动更新。</Notice>}{action.message && <Notice error={action.error}>{action.message}</Notice>}</>;
}
