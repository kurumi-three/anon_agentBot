import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { AttachmentRefJson } from '../types';
import type { LoadMessageImage, MessageImageReply } from '../bridge/types';

function checkedImage(reply: MessageImageReply): string {
  if (!reply.ok || !/^data:image\/(png|jpeg|webp|gif);base64,/.test(reply.dataUrl || '')) {
    throw new Error(reply.error || '图片暂时无法显示');
  }
  return reply.dataUrl!;
}

function ImagePreview({ load, name, onClose, returnFocus }: {
  load: () => Promise<MessageImageReply>; name: string; onClose: () => void; returnFocus: HTMLButtonElement | null;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const element = dialog.current;
    const previous = returnFocus;
    element?.showModal();
    return () => { element?.close(); if (previous instanceof HTMLElement && previous.isConnected) previous.focus({preventScroll:true}); };
  }, [returnFocus]);
  useEffect(() => {
    let active = true;
    setError('');
    void load().then(reply => { const src = checkedImage(reply); if (active) setUrl(src); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : '图片读取失败'); });
    return () => { active = false; };
  }, [load, retry]);
  return createPortal(<dialog ref={dialog} className="message-image-preview" aria-label="图片预览" onCancel={onClose}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <button autoFocus type="button" className="toolbar-btn image-preview-close" onClick={onClose} aria-label="关闭图片预览">关闭</button>
    {url ? <img src={url} alt={name} /> : error ? <div role="alert">{error} <button type="button" onClick={() => setRetry(n => n + 1)}>重试</button></div> : <p role="status">正在读取图片…</p>}
  </dialog>, document.body);
}

function MessageImage({ sessionId, messageId, attachment, loadImage }: {
  sessionId: string; messageId: string; attachment: AttachmentRefJson; loadImage?: LoadMessageImage;
}) {
  const element = useRef<HTMLLIElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [visible, setVisible] = useState(false);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!element.current) return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); }
    }, { root: element.current.closest('.chat-scroll'), rootMargin: '160px' });
    observer.observe(element.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!visible) return;
    if (!loadImage) { setError('图片读取不可用，请重启桌面程序'); return; }
    let active = true;
    setError('');
    void loadImage(sessionId, messageId, attachment.attachmentId, true)
      .then(reply => { const src = checkedImage(reply); if (active) setUrl(src); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : '图片读取失败'); });
    return () => { active = false; };
  }, [sessionId, messageId, attachment.attachmentId, visible, retry, loadImage]);
  const fullLoader = useRef<() => Promise<MessageImageReply>>(async () => ({ok:false}));
  fullLoader.current = () => loadImage ? loadImage(sessionId, messageId, attachment.attachmentId, false) : Promise.resolve({ok:false});
  const stableLoader = useRef(() => fullLoader.current());
  const ratio = Math.max(.25, Math.min(4, attachment.width / (attachment.height || 1) || 1));
  const width = Math.min(240, 240 * ratio, attachment.width || 240);
  const name = attachment.name || '已发送的图片';
  return <li ref={element} className="message-image" style={{width, minHeight: width / ratio}}>
    {url ? <button ref={trigger} type="button" className="message-image-open" aria-label={`查看图片：${name}`} onClick={() => setOpen(true)}>
      <img src={url} alt={name} style={{aspectRatio: String(ratio)}} onError={() => {setUrl(''); setError('图片显示失败');}} />
    </button> : error ? <div className="message-image-error"><span role="alert">{error}</span><button type="button" onClick={() => setRetry(n => n + 1)}>重试</button></div>
      : <span className="message-image-loading" role="status">图片加载中…</span>}
    {open && <ImagePreview load={stableLoader.current} name={name} returnFocus={trigger.current} onClose={() => setOpen(false)} />}
  </li>;
}

export function MessageImages({ sessionId, messageId, attachments, loadImage }: {
  sessionId: string; messageId: string; attachments: AttachmentRefJson[]; loadImage?: LoadMessageImage;
}) {
  return <ul className="message-images" aria-label="已发送的图片">{attachments.map((attachment, index) =>
    <MessageImage key={`${attachment.attachmentId}:${index}`} {...{sessionId, messageId, attachment, loadImage}} />)}</ul>;
}
