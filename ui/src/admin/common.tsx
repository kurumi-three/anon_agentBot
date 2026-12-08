import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Icon } from './icons';

export { prefetchResource, useResource } from './resources';

export function Notice({ error = false, children }: { error?: boolean; children: ReactNode }) { return <div className={`notice ${error ? 'error' : ''}`} role={error ? 'alert' : 'status'}>{children}</div>; }
export function Empty({ children = '暂无记录' }: { children?: ReactNode }) { return <div className="empty">{children}</div>; }
export function ResourceStatus({ error, loading, reload }: { error: string; loading: boolean; reload: () => void }) { return <>{error && <Notice error>{error} <button onClick={reload}>重试</button></Notice>}{loading && <div className="resource-loading" role="status"><i aria-hidden="true" />正在读取…</div>}</>; }
export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const composingRef = useRef(false);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    const firstInput = dialog.querySelector<HTMLElement>(
      'input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not(:disabled), textarea:not(:disabled)',
    );
    firstInput?.focus({ preventScroll: true });
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      onCompositionStart={() => { composingRef.current = true; }}
      onCompositionEnd={() => { composingRef.current = false; }}
      onCancel={event => {
        if (composingRef.current) {
          event.preventDefault();
          return;
        }
        onClose();
      }}
      className="editor"
      aria-labelledby={titleId}
    >
      <div className="panel-heading">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="icon-button" aria-label="关闭对话框" onClick={onClose}>
          <Icon name="close" />
        </button>
      </div>
      {children}
    </dialog>
  );
}
export function Pager({ previous, next, label, disabled = false }: { previous?: () => void; next?: () => void; label: string; disabled?: boolean }) { return <div className="pager"><span className="muted">{label}</span><button disabled={!previous || disabled} onClick={previous}>上一页</button><button disabled={!next || disabled} onClick={next}>下一页</button></div>; }
export const number = (value: number | undefined) => (value ?? 0).toLocaleString('zh-CN');
export const money = (value: number | null) => value == null ? '未定价' : `¥${value.toFixed(4)}`;
export function useToast() { const [toast, setToast] = useState(''); useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(''), 3000); return () => window.clearTimeout(timer); }, [toast]); return { toast, show: setToast }; }
