import { useEffect, useId, useState } from 'react';
import type { AgentSessionCommand, QueueAction } from '../types';

/**
 * DeepSeek Harness-style QueueDock tucked directly above the composer card.
 * - Empty queue renders nothing.
 * - Single item renders directly as one compact strip.
 * - Multiple items default to a collapsible count header (`N 条排队消息`),
 *   expanding automatically while editing or executing an action.
 */
export function QueueDock({
  commands,
  running,
  disabled,
  onAction,
}: {
  commands: AgentSessionCommand[];
  running: boolean;
  disabled?: boolean;
  onAction: (commandId: string, action: QueueAction, content?: string) => Promise<boolean>;
}) {
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(true);
  const listId = useId();
  const rowCount = commands.length;

  useEffect(() => {
    if (rowCount === 0 && !collapsed) setCollapsed(true);
    if (editing && !commands.some(item => item.id === editing.id)) setEditing(null);
  }, [collapsed, commands, editing, rowCount]);

  if (rowCount === 0) return null;

  const interactionActive = editing !== null || busyId !== null;
  const expanded = !collapsed || interactionActive;
  const listVisible = rowCount === 1 || expanded;

  const runAction = async (id: string, action: QueueAction, content = ''): Promise<boolean> => {
    if (disabled || busyId !== null) return false;
    setBusyId(id);
    try {
      return await onAction(id, action, content);
    } finally {
      setBusyId(current => (current === id ? null : current));
    }
  };

  const saveEdit = async () => {
    if (!editing || !editing.text.trim()) return;
    if (await runAction(editing.id, 'edit', editing.text.trim())) {
      setEditing(null);
    }
  };

  return (
    <div className="queue-dock" data-queue-dock="">
      <div className="queue-dock-panel">
        {rowCount > 1 && (
          <button
            type="button"
            className="queue-dock-header"
            aria-controls={listId}
            aria-expanded={expanded}
            disabled={interactionActive}
            onClick={() => setCollapsed(value => !value)}
          >
            <span className="queue-dock-lead" aria-hidden="true">
              <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                <path d="M2.5 4h11M2.5 8h8M2.5 12h6" />
              </svg>
            </span>
            <span className="queue-dock-count">{rowCount} 条排队消息</span>
            <span className="queue-dock-chevron" aria-hidden="true">
              <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                {expanded
                  ? <path d="M4 6.5 8 10.5 12 6.5" />
                  : <path d="M4 9.5 8 5.5 12 9.5" />}
              </svg>
            </span>
          </button>
        )}
        <ul id={listId} className="queue-dock-list" hidden={!listVisible}>
          {listVisible && commands.map(row => {
            const isSteer = row.delivery === 'steer';
            const attachmentsCount = row.attachments?.length || 0;
            const editable = row.content.trim().length > 0;
            const isEditing = editing?.id === row.id;
            const rowBusy = Boolean(disabled) || busyId !== null;
            const preview = row.content.trim() || (attachmentsCount ? `[图片 × ${attachmentsCount}]` : '（空消息）');
            return (
              <li key={row.id} className="queue-dock-row" data-delivery={isSteer ? 'steer' : 'queue'}>
                {rowCount === 1 && (
                  <span className="queue-dock-lead" aria-hidden="true">
                    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M2.5 4h11M2.5 8h8M2.5 12h6" />
                    </svg>
                  </span>
                )}
                {isEditing ? (
                  <input
                    autoFocus
                    className="queue-dock-editor"
                    aria-label="编辑排队消息"
                    value={editing.text}
                    onChange={event => setEditing({ id: row.id, text: event.currentTarget.value })}
                    onKeyDown={event => {
                      if (event.key === 'Escape') {
                        setEditing(null);
                        return;
                      }
                      if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                        event.preventDefault();
                        void saveEdit();
                      }
                    }}
                  />
                ) : (
                  <div className="queue-dock-body">
                    {isSteer && <span className="queue-dock-badge steer">插话</span>}
                    {attachmentsCount > 0 && row.content.trim() && (
                      <span className="queue-dock-badge">图片 ×{attachmentsCount}</span>
                    )}
                    <span className="queue-dock-preview" title={preview}>{preview}</span>
                  </div>
                )}
                <div className="queue-dock-actions">
                  {isEditing ? (
                    <>
                      <button
                        type="button"
                        className="queue-dock-action"
                        aria-label="保存排队消息"
                        title="保存排队消息"
                        disabled={rowBusy || !editing.text.trim()}
                        onClick={() => void saveEdit()}
                      >
                        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
                        </svg>
                      </button>
                      <button
                        type="button"
                        className="queue-dock-action"
                        aria-label="取消编辑"
                        title="取消编辑"
                        disabled={rowBusy}
                        onClick={() => setEditing(null)}
                      >
                        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
                          <path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5" />
                        </svg>
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="queue-dock-action"
                        aria-label="编辑排队消息"
                        title={editable ? '编辑排队消息' : '包含非文本内容，暂不支持编辑'}
                        disabled={rowBusy || !editable}
                        onClick={() => { if (editable) setEditing({ id: row.id, text: row.content }); }}
                      >
                        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M11.2 2.8a1.6 1.6 0 0 1 2.2 2.2L6.2 12.2 3 13l.8-3.2 7.4-7Z" />
                        </svg>
                      </button>
                      <button
                        type="button"
                        className="queue-dock-action danger"
                        aria-label="删除排队消息"
                        title="删除排队消息"
                        disabled={rowBusy}
                        onClick={() => void runAction(row.id, 'remove')}
                      >
                        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M3 4.5h10M6 4.5V3h4v1.5M5 4.5l.6 8.2a1 1 0 0 0 1 .8h2.8a1 1 0 0 0 1-.8l.6-8.2" />
                        </svg>
                      </button>
                      {!isSteer && (
                        <button
                          type="button"
                          className="queue-dock-action steer"
                          aria-label="插话发送"
                          title={running ? '插话发送（下一检查点立即插入当前执行）' : '仅运行中可插话发送'}
                          disabled={rowBusy || !running}
                          onClick={() => void runAction(row.id, 'steer')}
                        >
                          <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                            <path d="M8 12.5V3.5M4.5 7 8 3.5 11.5 7" />
                          </svg>
                        </button>
                      )}
                    </>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
