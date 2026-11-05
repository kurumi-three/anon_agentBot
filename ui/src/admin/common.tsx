import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Icon } from './icons';
import type { AdminClient } from './api';
export function useResource<T>(client: AdminClient, path: string) {
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion(v => v + 1), []);
  const [state, setState] = useState<{ path: string; data?: T; error: string; loading: boolean }>({ path, error: '', loading: true });
  useEffect(() => {
    let active = true;
    setState(old => {
      if (old.path === path && old.data !== undefined) {
        // 同路径刷新（手动刷新/操作完成后的 reload）：保留旧数据、不进
        // loading 态。旧实现无条件清 data + loading=true，导致每次后台
        // 刷新都出现「正在读取…」占位把整页顶一下——这就是设置页时不时
        // 闪一下的主要来源。首载（data 未有）和切换路径仍显示加载态。
        return { ...old, error: '' };
      }
      return { path, data: undefined, error: '', loading: true };
    });
    client.request<T>(path).then(data => { if (active) setState({ path, data, error: '', loading: false }); }).catch(error => { if (active) setState(old => ({ ...old, error: error instanceof Error ? error.message : '读取失败', loading: false })); });
    return () => { active = false; };
  }, [client, path, version]);
  const setData = useCallback((data: T) => setState({ path, data, error: '', loading: false }), [path]);
  return { data: state.path === path ? state.data : undefined, error: state.error, loading: state.loading, reload, setData };
}
export function Notice({ error = false, children }: { error?: boolean; children: ReactNode }) { return <div className={`notice ${error ? 'error' : ''}`} role={error ? 'alert' : 'status'}>{children}</div>; }
export function Empty({ children = '暂无记录' }: { children?: ReactNode }) { return <div className="empty">{children}</div>; }
export function ResourceStatus({ error, loading, reload }: { error: string; loading: boolean; reload: () => void }) { return <>{error && <Notice error>{error} <button onClick={reload}>重试</button></Notice>}{loading && <div className="resource-loading" role="status"><i aria-hidden="true" />正在读取…</div>}</>; }
export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) { const ref = useRef<HTMLDialogElement>(null); const titleId = useId(); useEffect(() => { const dialog = ref.current; dialog?.showModal(); return () => dialog?.close(); }, []); return <dialog ref={ref} onCancel={onClose} className="editor" aria-labelledby={titleId}><div className="panel-heading"><h2 id={titleId}>{title}</h2><button type="button" className="icon-button" aria-label="关闭对话框" onClick={onClose}><Icon name="close" /></button></div>{children}</dialog>; }
export function Pager({ previous, next, label, disabled = false }: { previous?: () => void; next?: () => void; label: string; disabled?: boolean }) { return <div className="pager"><span className="muted">{label}</span><button disabled={!previous || disabled} onClick={previous}>上一页</button><button disabled={!next || disabled} onClick={next}>下一页</button></div>; }
export const number = (value: number | undefined) => (value ?? 0).toLocaleString('zh-CN');
export const money = (value: number | null) => value == null ? '未定价' : `¥${value.toFixed(4)}`;
export function useToast() { const [toast, setToast] = useState(''); useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(''), 3000); return () => window.clearTimeout(timer); }, [toast]); return { toast, show: setToast }; }
