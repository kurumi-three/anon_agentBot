import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { TaskBridgeClient } from '../bridge';
import type { TurnDiagnostics as Report } from '../lib/diagnostics';
import { executionLabel, toolActivityLabel } from '../lib/tool-evidence';

const phases: Record<string, string> = {
  context: '上下文准备',
  model: '模型请求',
  tools: '工具阶段（含等待）',
  approval: '审批等待',
  question: '提问等待',
};

const seconds = (value: number | null) => (value == null ? '未记录' : `${(value / 1000).toFixed(2)} 秒`);

function ClockIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="6.25" stroke="currentColor" strokeWidth="1.35" />
      <path d="M8 4.6V8.2L10.4 9.6" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function TurnDiagnostics({
  bridge,
  sessionId,
  turnId,
  running,
  label,
}: {
  bridge: TaskBridgeClient;
  sessionId: string;
  turnId: string;
  running: boolean;
  label?: string;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [exporting, setExporting] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);

  // Reset stale turn payload whenever switching turns.
  useEffect(() => {
    setData(current => (current && current.sessionId === sessionId && current.turnId === turnId ? current : null));
    setError('');
  }, [sessionId, turnId]);

  useEffect(() => {
    if (!open) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const next = await bridge.turnDiagnostics?.(sessionId, turnId);
        if (disposed) return;
        if (!next || next.sessionId !== sessionId || next.turnId !== turnId) throw new Error();
        setData(next);
        setError('');
      } catch {
        if (!disposed) setError('耗时记录读取失败');
      } finally {
        if (!disposed && running) timer = setTimeout(() => void load(), 1500);
      }
    }
    void load();
    const unsubscribe = bridge.subscribeAgentEvents(event => {
      if (event.type === 'bridge.resync') setRevision(value => value + 1);
    });
    return () => {
      disposed = true;
      clearTimeout(timer);
      unsubscribe();
    };
  }, [open, bridge, sessionId, turnId, running, revision]);

  const placePanel = useCallback(() => {
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;
    const rect = trigger.getBoundingClientRect();
    const panelRect = panel.getBoundingClientRect();
    const pad = 12;
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;
    const width = panelRect.width || 310;
    const height = panelRect.height || 220;
    const preferBelow = rect.top < height + pad + 16;
    const rawTop = preferBelow ? rect.bottom + 8 : rect.top - height - 8;
    const top = Math.max(pad, Math.min(rawTop, vh - height - pad));
    const rawLeft = rect.left;
    const left = Math.max(pad, Math.min(rawLeft, vw - width - pad));
    setPos({ left, top });
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    placePanel();
  }, [open, data, error, placePanel]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || panelRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onReposition = () => placePanel();
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('mousedown', onPointerDown);
    window.addEventListener('resize', onReposition);
    window.addEventListener('scroll', onReposition, true);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('resize', onReposition);
      window.removeEventListener('scroll', onReposition, true);
    };
  }, [open, placePanel]);

  async function exportReport() {
    setExporting(true);
    try {
      const result = await bridge.exportTurnDiagnostics?.(sessionId, turnId);
      if (!result?.ok && !result?.cancelled) setError(result?.error || '诊断导出失败');
    } catch {
      setError('诊断导出失败，请重试');
    } finally {
      setExporting(false);
    }
  }

  const pillText = label?.trim() || '耗时';

  return (
    <span className="turn-diag-anchor">
      <button
        ref={triggerRef}
        type="button"
        className={`turn-diag-trigger${open ? ' active' : ''}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label="查看耗时诊断"
        title="查看本轮耗时诊断"
        onClick={event => {
          event.preventDefault();
          event.stopPropagation();
          setOpen(current => !current);
        }}
      >
        <ClockIcon />
        <span>{pillText}</span>
      </button>
      {open && createPortal(
        <div
          ref={panelRef}
          className="turn-diag-popover"
          role="dialog"
          aria-label="耗时诊断"
          style={pos ? { left: `${pos.left}px`, top: `${pos.top}px` } : { left: '-9999px', top: '-9999px' }}
          onClick={event => event.stopPropagation()}
        >
          <div className="turn-diag-head">
            <span className="turn-diag-title">
              <ClockIcon />
              耗时诊断
            </span>
            {data && (
              <button
                type="button"
                className="toolbar-btn tiny"
                disabled={exporting}
                onClick={() => void exportReport()}
              >
                {exporting ? '正在导出…' : '导出诊断'}
              </button>
            )}
          </div>
          <div className="turn-diag-rule" aria-hidden="true" />
          {data && (
            <>
              <div className="turn-diag-summary">
                <span>总耗时 {seconds(data.durationMs)}</span>
                <span>首次答复 {seconds(data.firstOutputMs)}</span>
                <span>模型步骤 {data.modelSteps}</span>
              </div>
              {data.hasTiming ? (
                <dl className="turn-diag-grid">
                  {Object.entries(data.phases).map(([key, value]) => {
                    const quiet = value.durationMs === 0 && value.unfinished === 0;
                    return (
                      <div key={key} className={quiet ? 'turn-diag-row quiet' : 'turn-diag-row'}>
                        <dt>{phases[key] || key}</dt>
                        <dd>
                          {seconds(value.durationMs)}
                          {value.unfinished > 0 && ` · ${value.unfinished} 段尚无结束记录`}
                        </dd>
                      </div>
                    );
                  })}
                </dl>
              ) : (
                <p className="turn-diag-empty">此轮没有阶段耗时记录。</p>
              )}
              {data.tools.length > 0 && (
                <ul className="turn-diag-tools">
                  {data.tools.map(item => (
                    <li key={`${item.name}:${item.status}`}>
                      <span>{toolActivityLabel(item.name)} · {executionLabel(item.status)} · {item.calls} 次</span>
                      <span>
                        {seconds(item.durationMs)}
                        {item.unknownDurations > 0 && ` · ${item.unknownDurations} 次未记录`}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              <p className="turn-diag-footnote">工具阶段包含审批与提问等待，并行工具耗时分别累计。</p>
            </>
          )}
          {error && (
            <p className="turn-diag-error" role="alert">
              <span>{error}</span>
              <button type="button" className="toolbar-btn tiny" onClick={() => setRevision(value => value + 1)}>
                重试
              </button>
            </p>
          )}
          {!data && !error && <p className="turn-diag-loading" role="status">正在读取耗时…</p>}
        </div>,
        document.body,
      )}
    </span>
  );
}
