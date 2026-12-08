import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { TurnWidget } from '../types';

const MIN_FRAME_HEIGHT = 76;
const DEFAULT_FRAME_HEIGHT = 210;
const MAX_FRAME_HEIGHT = 560;

export function buildSandboxSrcDoc(rawHtml: string, dark: boolean, frameId: string): string {
  const palette = dark
    ? `--w-bg:#171923;--w-surface:#202432;--w-text:#eef1f8;--w-muted:#9aa3b8;--w-border:rgba(255,255,255,0.10);--w-accent:#7aa8ff;--w-accent-soft:rgba(122,168,255,0.14);color-scheme:dark;`
    : `--w-bg:#ffffff;--w-surface:#f4f5f8;--w-text:#1b1f2a;--w-muted:#687082;--w-border:rgba(15,23,42,0.09);--w-accent:#3b6ef5;--w-accent-soft:rgba(59,110,245,0.10);color-scheme:light;`;

  const frameJson = JSON.stringify(frameId);
  const csp = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:;";
  const headInject = `<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">`
    + `<meta http-equiv="Content-Security-Policy" content="${csp}">`
    + `<style>:root{${palette}}*,*::before,*::after{box-sizing:border-box}`
    + `html,body{margin:0;padding:0;background:var(--w-bg);color:var(--w-text);`
    + `font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;`
    + `font-size:13.5px;line-height:1.55;-webkit-font-smoothing:antialiased;overflow-x:hidden}`
    + `body{padding:14px 16px}`
    + `svg{max-width:100%;height:auto}</style>`;

  const resizeScript = `<script>(function(){var id=${frameJson};function report(){`
    + `var b=document.body,d=document.documentElement;`
    + `if(!b||!d)return;`
    + `var h=Math.ceil(Math.max(b.scrollHeight,b.offsetHeight,d.offsetHeight));`
    + `parent.postMessage({type:"personai-sandbox-resize",frameId:id,height:h},"*");}`
    + `window.addEventListener("load",report);`
    + `if(typeof ResizeObserver!=="undefined"){new ResizeObserver(report).observe(document.documentElement);}`
    + `setTimeout(report,30);setTimeout(report,180);})();</script>`;

  const trimmed = rawHtml.trim();
  if (/<!doctype\s+html/i.test(trimmed) || /<html[\s>]/i.test(trimmed)) {
    // Full HTML document: inject CSP, theme variables, and height reporter safely at the top.
    if (/<head[\s>]/i.test(trimmed)) {
      return trimmed.replace(/<head([^>]*)>/i, `<head$1>${headInject}`) + resizeScript;
    }
    return headInject + trimmed + resizeScript;
  }
  return `<!DOCTYPE html><html><head>${headInject}</head><body>${trimmed}${resizeScript}</body></html>`;
}

function useDocumentDarkMode(): boolean {
  const [dark, setDark] = useState(() =>
    typeof document !== 'undefined' && document.documentElement.getAttribute('data-theme') === 'dark',
  );
  useEffect(() => {
    if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') return;
    const root = document.documentElement;
    const sync = () => setDark(root.getAttribute('data-theme') === 'dark');
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    return () => observer.disconnect();
  }, []);
  return dark;
}

export function SandboxHtmlFrame({ html, title, maxHeight = MAX_FRAME_HEIGHT }: {
  html: string;
  title: string;
  maxHeight?: number;
}) {
  const reactId = useId();
  const frameId = `sandbox-${reactId}`;
  const dark = useDocumentDarkMode();
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const [height, setHeight] = useState(DEFAULT_FRAME_HEIGHT);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onMessage = (event: MessageEvent) => {
      if (!iframeRef.current || event.source !== iframeRef.current.contentWindow) return;
      const data = event.data as { type?: string; frameId?: string; height?: unknown } | null;
      if (!data || data.type !== 'personai-sandbox-resize' || data.frameId !== frameId) return;
      if (typeof data.height === 'number' && Number.isFinite(data.height) && data.height > 0) {
        setHeight(Math.max(MIN_FRAME_HEIGHT, Math.min(maxHeight, Math.ceil(data.height))));
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [frameId, maxHeight]);

  const srcDoc = useMemo(() => buildSandboxSrcDoc(html, dark, frameId), [html, dark, frameId]);

  return (
    <iframe
      ref={iframeRef}
      className="sandbox-widget-frame"
      title={title || '可视化预览'}
      sandbox="allow-scripts"
      referrerPolicy="no-referrer"
      srcDoc={srcDoc}
      style={{ height: `${height}px` }}
    />
  );
}

export function WidgetCard({ widget }: { widget: TurnWidget }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="turn-widget-card" data-widget-id={widget.id} aria-label={widget.title}>
      <button
        type="button"
        className="turn-widget-head"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
      >
        <span className={`turn-widget-chevron${open ? ' open' : ''}`} aria-hidden="true">▾</span>
        <strong className="turn-widget-title">{widget.title}</strong>
        <span className="turn-widget-badge">可视化卡片</span>
      </button>
      {open && (
        <div className="turn-widget-body">
          <SandboxHtmlFrame html={widget.html} title={widget.title} />
        </div>
      )}
    </section>
  );
}
