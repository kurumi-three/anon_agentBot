import { useEffect, useId, useState } from 'react';
import { createPortal } from 'react-dom';
import './ConfirmDialog.css';

export interface ConfirmOptions {
  title: string;
  description?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'danger' | 'primary';
}

interface PendingConfirm {
  options: ConfirmOptions;
  resolve: (value: boolean) => void;
}

type ConfirmListener = (pending: PendingConfirm) => void;

const listeners = new Set<ConfirmListener>();

/**
 * Show a unified, theme-aware confirmation modal (DeepSeek-Harness modal style).
 * Falls back to `window.confirm` only when no `<ConfirmHost />` is mounted
 * (for example, isolated component unit tests).
 */
export function confirmAction(options: ConfirmOptions): Promise<boolean> {
  if (listeners.size === 0) {
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      const text = options.description ? `${options.title}\n\n${options.description}` : options.title;
      return Promise.resolve(window.confirm(text));
    }
    return Promise.resolve(true);
  }
  return new Promise<boolean>(resolve => {
    const active = listeners.values().next().value;
    if (active) {
      active({ options, resolve });
    } else {
      resolve(false);
    }
  });
}

function CloseIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.75 3.75L12.25 12.25M12.25 3.75L3.75 12.25"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function ConfirmHost() {
  const [queue, setQueue] = useState<PendingConfirm[]>([]);
  const titleId = useId();
  const descId = useId();

  useEffect(() => {
    const push: ConfirmListener = item => {
      setQueue(current => [...current, item]);
    };
    listeners.add(push);
    return () => {
      listeners.delete(push);
    };
  }, []);

  const current = queue[0] || null;

  const finish = (accepted: boolean) => {
    if (!current) return;
    current.resolve(accepted);
    setQueue(list => list.slice(1));
  };

  useEffect(() => {
    if (!current) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  });

  if (!current || typeof document === 'undefined') return null;

  const { title, description, confirmLabel = '确认', cancelLabel = '取消', tone = 'danger' } = current.options;
  const paragraphs = description ? description.split(/\n+/).filter(Boolean) : [];

  return createPortal(
    <div className="pai-modal-root" role="presentation">
      <div className="pai-modal-mask" aria-hidden="true" onClick={() => finish(false)} />
      <div
        className="pai-modal-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={paragraphs.length ? descId : undefined}
      >
        <div className="pai-modal-content">
          <div className="pai-modal-header">
            <h2 id={titleId} className="pai-modal-title">{title}</h2>
            <button
              type="button"
              className="pai-modal-close"
              aria-label="关闭对话框"
              onClick={() => finish(false)}
            >
              <CloseIcon />
            </button>
          </div>
          {paragraphs.length > 0 && (
            <div id={descId} className="pai-modal-description">
              {paragraphs.map((line, index) => (
                <p key={index}>{line}</p>
              ))}
            </div>
          )}
        </div>
        <div className="pai-modal-footer">
          <button
            type="button"
            className="pai-modal-btn"
            autoFocus
            onClick={() => finish(false)}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`pai-modal-btn ${tone === 'danger' ? 'danger' : 'primary'}`}
            onClick={() => finish(true)}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
