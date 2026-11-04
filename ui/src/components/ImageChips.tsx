import type { PendingImage } from '../lib/image-paste';

/** Pending-image strip shared by the new-chat composer and the follow-up composer. */
export function ImageChips(props: {
  images: PendingImage[];
  onRemove: (attachmentId: string) => void;
  disabled?: boolean;
}) {
  if (!props.images.length) return null;
  return <ul className="composer-images" aria-label="待发送的图片">
    {props.images.map((image) => <li key={image.attachmentId} className="composer-image">
      <img src={image.previewUrl} alt={image.name || '粘贴的图片'} />
      <span className="composer-image-meta">
        {image.width && image.height ? `${image.width}×${image.height} · ` : ''}
        {Math.max(1, Math.round(image.bytes / 1024))} KB
      </span>
      <button type="button" className="composer-image-remove" aria-label="移除这张图片"
        disabled={props.disabled} onClick={() => props.onRemove(image.attachmentId)}>×</button>
    </li>)}
  </ul>;
}
