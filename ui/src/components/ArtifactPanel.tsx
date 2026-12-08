import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Artifact, ArtifactContent, ArtifactPage } from '../types';
import {
  artifactExtLabel,
  artifactExtTone,
  cardDescription,
  contentFailureMessage,
  formatArtifactSize,
  isPresentedArtifact,
  isPreviewableHtmlArtifact,
  isSafeOpenArtifact,
  isTextArtifact,
  openFailureMessage,
} from '../lib/artifacts';
import { SandboxHtmlFrame } from './SandboxWidget';

const COLLAPSED_PRESENTED_COUNT = 4;
const PRODUCED_SHOWN_LIMIT = 6;

function basename(path: string): string {
  const idx = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  return idx < 0 ? path : path.slice(idx + 1);
}

function FileTypeGlyph({ tone, size = 20 }: { tone: ReturnType<typeof artifactExtTone>; size?: number }) {
  const common = {
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.7,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
  };
  if (tone === 'code') {
    return (
      <svg {...common}>
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
        <polyline points="10 13 8 15 10 17" />
        <polyline points="14 13 16 15 14 17" />
      </svg>
    );
  }
  if (tone === 'web') {
    return (
      <svg {...common}>
        <circle cx="12" cy="12" r="9" />
        <path d="M3.6 9h16.8M3.6 15h16.8" />
        <path d="M12 3a14.5 14.5 0 0 0 0 18 14.5 14.5 0 0 0 0-18Z" />
      </svg>
    );
  }
  if (tone === 'image') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="3" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <path d="m21 15-5-5L5 21" />
      </svg>
    );
  }
  if (tone === 'data') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="2.5" />
        <path d="M3 9h18M3 15h18M9 3v18" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="8" y1="13" x2="16" y2="13" />
      <line x1="8" y1="17" x2="13" y2="17" />
    </svg>
  );
}

function InlineFilePreview({
  item,
  content,
  viewMode,
  onClose,
}: {
  item: Artifact;
  content: ArtifactContent;
  viewMode: 'source' | 'preview';
  onClose: () => void;
}) {
  const previewable = isPreviewableHtmlArtifact(item);
  const filename = basename(item.path);
  return (
    <div className="dsh-inline-preview">
      <div className="dsh-inline-preview-bar">
        <span className="dsh-inline-preview-meta">
          <strong>{filename}</strong>
          <small>
            {previewable && viewMode === 'preview'
              ? '沙箱隔离预览（禁止联网与跨源访问）'
              : content.truncated
                ? `仅展示前 ${content.text?.length ?? 0} 字（全文 ${content.totalChars ?? 0} 字）`
                : formatArtifactSize(item.size_bytes)}
            {content.decodeErrors ? ' · 部分字节无法按 UTF-8 解码' : ''}
          </small>
        </span>
        <button type="button" className="dsh-inline-close" onClick={onClose} aria-label="收起预览">
          收起
        </button>
      </div>
      {previewable && viewMode === 'preview' ? (
        content.truncated ? (
          <p className="warn-copy dsh-preview-warn">
            文件超过内联预览长度上限（全文 {content.totalChars ?? 0} 字），请在菜单中选择「用默认应用打开」。
          </p>
        ) : (
          <div className="artifact-preview-frame">
            <SandboxHtmlFrame html={content.text || ''} title={filename} maxHeight={420} />
          </div>
        )
      ) : (
        <pre className="artifact-content-text">{content.text}</pre>
      )}
    </div>
  );
}

/**
 * DeepSeek Harness `PresentedFileCard` (1:1):
 * Single 60px rounded-18px row with 40x40 file icon, filename + description,
 * full-card preview hit area, and a 28px split `[打开 | ▾]` button + menu.
 */
export function ArtifactCard({ item, bridge }: { item: Artifact; bridge: TaskBridgeClient | null }) {
  const [busy, setBusy] = useState<'content' | 'open' | 'reveal' | null>(null);
  const [viewMode, setViewMode] = useState<'source' | 'preview'>(() =>
    isPreviewableHtmlArtifact(item) ? 'preview' : 'source',
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const [error, setError] = useState('');
  const [statusNote, setStatusNote] = useState('');
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const alive = useRef(true);
  const splitRef = useRef<HTMLDivElement | null>(null);
  const noteTimerRef = useRef<number | null>(null);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (noteTimerRef.current !== null) window.clearTimeout(noteTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (splitRef.current && !splitRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

  const flashNote = (text: string) => {
    setStatusNote(text);
    if (noteTimerRef.current !== null) window.clearTimeout(noteTimerRef.current);
    noteTimerRef.current = window.setTimeout(() => {
      if (alive.current) setStatusNote('');
    }, 2600);
  };

  const readContent = async (nextMode: 'source' | 'preview') => {
    if (!bridge || busy) return;
    setBusy('content');
    setError('');
    setStatusNote('');
    setViewMode(nextMode);
    try {
      const result = await bridge.artifactContent(item.session_id, item.id);
      if (!alive.current) return;
      if (result.ok) setContent(result);
      else {
        setContent(null);
        setError(contentFailureMessage(result.reason));
      }
    } catch {
      if (alive.current) setError('读取失败，请重试');
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const openLocal = async (mode: 'open' | 'reveal') => {
    if (!bridge || busy) return;
    setBusy(mode);
    setError('');
    setStatusNote('');
    try {
      const result = await bridge.openArtifact(item.session_id, item.id, mode);
      if (!alive.current) return;
      if (!result.ok) {
        setError(openFailureMessage(result.reason));
      } else {
        flashNote(mode === 'open' ? '已在默认程序中打开' : '已请求在文件资源管理器中显示');
      }
    } catch {
      if (alive.current) setError('操作失败，请重试');
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const contentCurrent = Boolean(content && content.artifact?.mtime_ns === item.mtime_ns);
  const previewable = isPreviewableHtmlArtifact(item);
  const readable = isTextArtifact(item);
  const safeOpen = isSafeOpenArtifact(item);
  const filename = basename(item.path);
  const tone = artifactExtTone(item.path);
  const sizeLabel = formatArtifactSize(item.size_bytes);
  const fallbackMeta = [artifactExtLabel(item.path), sizeLabel].filter(Boolean).join(' · ');

  const handlePrimary = () => {
    if (!bridge || busy) return;
    if (readable) {
      const defaultMode = previewable ? 'preview' : 'source';
      if (contentCurrent) setContent(null);
      else void readContent(defaultMode);
      return;
    }
    if (safeOpen) {
      void openLocal('open');
      return;
    }
    void openLocal('reveal');
  };

  const secondaryText = error
    ? error
    : busy === 'open'
      ? '正在打开…'
      : busy === 'reveal'
        ? '正在文件管理器中显示…'
        : busy === 'content'
          ? '正在读取文件内容…'
          : statusNote || cardDescription(item.description, fallbackMeta);

  const hoverHint = contentCurrent
    ? '点击收起预览'
    : previewable
      ? '点击预览页面'
      : readable
        ? '点击查看内容'
        : safeOpen
          ? '用默认应用打开'
          : '在文件资源管理器中显示';

  const primaryLabel = busy === 'content'
    ? '读取中…'
    : contentCurrent
      ? '收起'
      : readable || safeOpen
        ? '打开'
        : '定位';

  return (
    <article
      className={`dsh-deliverable-item${contentCurrent ? ' expanded' : ''}`}
      data-artifact-id={item.id}
      aria-label={`交付文件 ${filename}`}
    >
      <div className="dsh-file-card" data-presented-file>
        <button
          type="button"
          className="dsh-card-hit"
          title={item.path}
          aria-label={`${hoverHint} ${item.path}`}
          disabled={!bridge || Boolean(busy)}
          onClick={handlePrimary}
        />
        <span className={`dsh-file-icon ${tone}`} aria-hidden="true">
          <FileTypeGlyph tone={tone} size={20} />
        </span>
        <div className="dsh-file-body">
          <div className="dsh-file-details">
            <span className="dsh-file-name" title={item.path}>{filename}</span>
            <span
              className="dsh-file-desc"
              role={error ? 'alert' : busy || statusNote ? 'status' : undefined}
              data-error={error ? 'true' : undefined}
            >
              <span className="dsh-secondary-text">{secondaryText}</span>
              {!error && !busy && !statusNote && (
                <span className="dsh-preview-hint">{hoverHint}</span>
              )}
            </span>
          </div>
          <div className="dsh-split" ref={splitRef}>
            <button
              type="button"
              className="dsh-split-open"
              disabled={!bridge || Boolean(busy)}
              aria-expanded={readable ? Boolean(contentCurrent) : undefined}
              onClick={handlePrimary}
            >
              {primaryLabel}
            </button>
            <button
              type="button"
              className="dsh-split-chevron"
              disabled={!bridge || Boolean(busy)}
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              aria-label={`${filename} 的更多文件操作`}
              onClick={() => setMenuOpen((v) => !v)}
            >
              <svg width="11" height="11" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <polyline points="3.5 5.25 7 8.75 10.5 5.25" />
              </svg>
            </button>
            {menuOpen && (
              <div className="dsh-file-menu" role="menu">
                {previewable && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      const targetMode = contentCurrent && viewMode === 'preview' ? 'source' : 'preview';
                      if (contentCurrent) setViewMode(targetMode);
                      else void readContent(targetMode);
                    }}
                  >
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <polyline points="16 18 22 12 16 6" />
                      <polyline points="8 6 2 12 8 18" />
                    </svg>
                    <span>{contentCurrent && viewMode === 'preview' ? '查看源代码' : '预览页面'}</span>
                  </button>
                )}
                {readable && !previewable && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      if (contentCurrent) setContent(null);
                      else void readContent('source');
                    }}
                  >
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                      <polyline points="14 2 14 8 20 8" />
                    </svg>
                    <span>{contentCurrent ? '收起内容' : '查看内容'}</span>
                  </button>
                )}
                {safeOpen && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      void openLocal('open');
                    }}
                  >
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M7 17 17 7" />
                      <polyline points="8 7 17 7 17 16" />
                    </svg>
                    <span>用默认应用打开</span>
                  </button>
                )}
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    void openLocal('reveal');
                  }}
                >
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
                  </svg>
                  <span>在文件资源管理器中显示</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
      {contentCurrent && content && (
        <InlineFilePreview
          item={item}
          content={content}
          viewMode={viewMode}
          onClose={() => setContent(null)}
        />
      )}
    </article>
  );
}

/**
 * DeepSeek Harness `ProducedFiles` (1:1):
 * Lightweight inline row `本轮文件改动  📄 todo.py  📄 utils.py` for non-presented edits.
 */
export function ProducedFilesRow({
  items,
  bridge,
}: {
  items: Artifact[];
  bridge: TaskBridgeClient | null;
}) {
  const [showAll, setShowAll] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  if (!items.length) return null;
  const shown = showAll ? items : items.slice(0, PRODUCED_SHOWN_LIMIT);
  const remainder = items.length - shown.length;
  const activeItem = items.find((entry) => entry.id === activeId) || null;
  const contentCurrent = Boolean(
    activeItem && content && content.artifact?.id === activeItem.id && content.artifact?.mtime_ns === activeItem.mtime_ns,
  );

  const handleChipClick = async (item: Artifact) => {
    if (!bridge || busyId) return;
    if (activeId === item.id && contentCurrent) {
      setActiveId(null);
      setContent(null);
      return;
    }
    setActiveId(item.id);
    setError('');
    if (!isTextArtifact(item)) {
      setContent(null);
      setBusyId(item.id);
      try {
        const res = await bridge.openArtifact(item.session_id, item.id, isSafeOpenArtifact(item) ? 'open' : 'reveal');
        if (alive.current && !res.ok) setError(openFailureMessage(res.reason));
      } catch {
        if (alive.current) setError('无法打开该文件，请重试');
      } finally {
        if (alive.current) setBusyId(null);
      }
      return;
    }
    setBusyId(item.id);
    try {
      const res = await bridge.artifactContent(item.session_id, item.id);
      if (!alive.current) return;
      if (res.ok) setContent(res);
      else {
        setContent(null);
        setError(contentFailureMessage(res.reason));
      }
    } catch {
      if (alive.current) setError('读取失败，请重试');
    } finally {
      if (alive.current) setBusyId(null);
    }
  };

  const revealActive = async (item: Artifact) => {
    if (!bridge || busyId) return;
    const res = await bridge.openArtifact(item.session_id, item.id, 'reveal');
    if (alive.current && !res.ok) setError(openFailureMessage(res.reason));
  };

  return (
    <div className="dsh-produced-wrap">
      <div className="dsh-produced-root">
        <span className="dsh-produced-label">本轮文件改动</span>
        <div className="dsh-produced-lane">
          <div className="dsh-produced-row" data-produced-files-row>
            {shown.map((item) => {
              const name = basename(item.path);
              const tone = artifactExtTone(item.path);
              const selected = activeId === item.id && contentCurrent;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`dsh-produced-chip${selected ? ' active' : ''}`}
                  title={item.path}
                  disabled={!bridge || Boolean(busyId)}
                  aria-expanded={isTextArtifact(item) ? selected : undefined}
                  aria-label={`打开 ${item.path}`}
                  onClick={() => void handleChipClick(item)}
                >
                  <FileTypeGlyph tone={tone} size={14} />
                  <span className="dsh-produced-name">{name}</span>
                </button>
              );
            })}
            {remainder > 0 && (
              <button
                type="button"
                className="dsh-produced-more"
                onClick={() => setShowAll(true)}
              >
                + {remainder} 个文件
              </button>
            )}
            {showAll && items.length > PRODUCED_SHOWN_LIMIT && (
              <button
                type="button"
                className="dsh-produced-more"
                onClick={() => setShowAll(false)}
              >
                收起
              </button>
            )}
          </div>
        </div>
      </div>
      {error && <p role="alert" className="dsh-deliverables-error warn-copy">{error}</p>}
      {activeItem && contentCurrent && content && (
        <div className="dsh-produced-preview">
          <InlineFilePreview
            item={activeItem}
            content={content}
            viewMode={isPreviewableHtmlArtifact(activeItem) ? 'preview' : 'source'}
            onClose={() => { setActiveId(null); setContent(null); }}
          />
          <div className="dsh-produced-preview-foot">
            <button type="button" className="dsh-produced-action" onClick={() => void revealActive(activeItem)}>
              在文件资源管理器中显示
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * Turn-tail deliverables block (no outer collapsible header, matching DSH `Deliverables.tsx`):
 * Renders `ProducedFilesRow` for ordinary file mutations and `ArtifactCard` grid for presented files.
 */
export function TurnDeliverables({
  items,
  bridge,
}: {
  items: Artifact[];
  bridge: TaskBridgeClient | null;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!items.length) return null;

  const presented = items.filter(isPresentedArtifact);
  const presentedPaths = new Set(presented.map((item) => item.path));
  const produced = items.filter((item) => !isPresentedArtifact(item) && !presentedPaths.has(item.path));

  const collapsible = presented.length > COLLAPSED_PRESENTED_COUNT;
  const visiblePresented = collapsible && !expanded
    ? presented.slice(0, COLLAPSED_PRESENTED_COUNT)
    : presented;

  return (
    <div className="dsh-deliverables-tail">
      {produced.length > 0 && <ProducedFilesRow items={produced} bridge={bridge} />}
      {presented.length > 0 && (
        <div className="dsh-presented-section" data-after-produced-files={produced.length > 0 || undefined}>
          <div
            className="dsh-presented-grid"
            data-presented-files-row
            data-single={presented.length === 1 ? 'true' : undefined}
          >
            {visiblePresented.map((item) => (
              <ArtifactCard key={item.id} item={item} bridge={bridge} />
            ))}
          </div>
          {collapsible && (
            <button
              type="button"
              className="dsh-presented-toggle"
              aria-expanded={expanded}
              onClick={() => setExpanded((v) => !v)}
            >
              <span>{expanded ? '收起' : `全部 ${presented.length} 个文件`}</span>
              <svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {expanded ? <polyline points="3.5 8.75 7 5.25 10.5 8.75" /> : <polyline points="3.5 5.25 7 8.75 10.5 5.25" />}
              </svg>
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Fallback / standalone panel for unanchored deliverables or pagination footer.
 */
export function ArtifactPanel(props: {
  page: ArtifactPage;
  bridge: TaskBridgeClient | null;
  loading: boolean;
  error: string;
  loadMore: () => void;
  retry: () => void;
  excludeTurnIds?: ReadonlySet<string>;
}) {
  const items = props.excludeTurnIds
    ? props.page.items.filter((item) => !item.turn_id || !props.excludeTurnIds?.has(item.turn_id))
    : props.page.items;

  if (!items.length && !props.page.hasMore && !props.error) return null;

  return (
    <section className="artifact-panel dsh-deliverables-fallback" aria-label="交付文件">
      {props.error && (
        <p role="alert" className="dsh-deliverables-error warn-copy">
          {props.error}{' '}
          <button type="button" className="toolbar-btn tiny" disabled={props.loading} onClick={props.retry}>
            重试
          </button>
        </p>
      )}
      {items.length > 0 && <TurnDeliverables items={items} bridge={props.bridge} />}
      {props.page.hasMore && (
        <div className="dsh-deliverables-more">
          <button type="button" className="dsh-presented-toggle" disabled={props.loading} onClick={props.loadMore}>
            {props.loading ? '读取中…' : '加载更早交付文件'}
          </button>
        </div>
      )}
    </section>
  );
}
