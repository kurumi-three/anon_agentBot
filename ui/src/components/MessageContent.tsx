import { memo } from 'react';
import Markdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

const plugins = [remarkGfm];
const components: Components = {
  a: ({ href, children }) => href
    ? <a href={href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{children}</a>
    : <span>{children}</span>,
  // Replies must not fetch remote images or open local resources on render.
  img: ({ alt }) => <span className="message-image-label">[图片{alt ? `：${alt}` : ''}]</span>,
  table: ({ children }) => <div className="message-table-scroll"><table>{children}</table></div>,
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
