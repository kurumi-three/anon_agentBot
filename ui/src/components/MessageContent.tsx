import { isValidElement, memo, useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import Markdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

const plugins = [remarkGfm];

function extractCodeMeta(children: ReactNode): { language: string; text: string } {
  let language = '';
  const extractText = (node: ReactNode): string => {
    if (typeof node === 'string' || typeof node === 'number') return String(node);
    if (Array.isArray(node)) return node.map(extractText).join('');
    if (isValidElement<{ className?: string; children?: ReactNode }>(node)) {
      if (!language && typeof node.props.className === 'string') {
        const match = /language-([a-zA-Z0-9_+-]+)/.exec(node.props.className);
        if (match) language = match[1];
      }
      return extractText(node.props.children);
    }
    return '';
  };
  return { language, text: extractText(children).replace(/\n$/, '') };
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* fall back to execCommand in QWebEngine */ }
  if (typeof document === 'undefined') return false;
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  area.remove();
  return ok;
}

function CodeBlock({ children }: { children?: ReactNode }) {
  const { language, text } = extractCodeMeta(children);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => { if (timerRef.current) clearTimeout(timerRef.current); }, []);

  const handleCopy = useCallback(() => {
    void copyText(text).then(ok => {
      if (!ok) return;
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1600);
    });
  }, [text]);

  return <div className="code-block">
    <div className="code-block-bar">
      <span className="code-block-lang">{language || 'code'}</span>
      <button type="button" className={`code-copy-btn${copied ? ' copied' : ''}`} onClick={handleCopy}
        aria-label={copied ? '已复制代码' : '复制代码'}>
        {copied ? '已复制' : '复制'}
      </button>
    </div>
    <pre>{children}</pre>
  </div>;
}

const components: Components = {
  a: ({ href, children }) => href
    ? <a href={href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{children}</a>
    : <span>{children}</span>,
  // Replies must not fetch remote images or open local resources on render.
  img: ({ alt }) => <span className="message-image-label">[图片{alt ? `：${alt}` : ''}]</span>,
  table: ({ children }) => <div className="message-table-scroll"><table>{children}</table></div>,
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
};

function publicWebLink(url: string): string {
  return /^https?:\/\//i.test(url) ? url : '';
}

/** Render model prose as React elements; raw HTML is never mounted. */
export const MessageContent = memo(function MessageContent({ text }: { text: string }) {
  return <div className="message-markdown">
    <Markdown remarkPlugins={plugins} components={components} skipHtml urlTransform={publicWebLink}>
      {text}
    </Markdown>
  </div>;
});
