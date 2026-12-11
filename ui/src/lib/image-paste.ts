import { useCallback, useRef, useState } from 'react';
import type { AttachmentRefJson, TaskBridgeClient } from '../bridge/types';

/** Long edge the browser sends over WebChannel. Keep in sync with the store's normalizer. */
export const PASTE_LONG_EDGE = 2048;
/** Hard cap before we even try to decode; bigger blobs freeze the UI thread. */
const MAX_SOURCE_BYTES = 20 * 1024 * 1024;
const MAX_IMAGES = 8;
const ACCEPTED = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];

export type PendingImage = AttachmentRefJson & { previewUrl: string };

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.readAsDataURL(blob);
  });
}

/**
 * Downscale in the renderer before crossing WebChannel.
 *
 * A 5 MP screenshot base64s to roughly 6.7 MB of JSON; pushing that through the
 * synchronous Qt WebChannel bridge stalls the window for seconds. Shrinking to
 * a 2048 px long edge first keeps the payload in the low hundreds of KB and the
 * store would have normalized it to the same size anyway.
 */
async function downscale(blob: Blob, mediaType: string): Promise<string> {
  if (mediaType === 'image/gif') return readAsDataUrl(blob);
  const original = await readAsDataUrl(blob);
  if (typeof document === 'undefined') return original;
  const image = new Image();
  const loaded = new Promise<boolean>((resolve) => {
    image.onload = () => resolve(true);
    image.onerror = () => resolve(false);
  });
  image.src = original;
  if (!(await loaded)) return original;
  const longEdge = Math.max(image.naturalWidth, image.naturalHeight);
  if (!longEdge || longEdge <= PASTE_LONG_EDGE) return original;
  const scale = PASTE_LONG_EDGE / longEdge;
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
  const context = canvas.getContext('2d');
  if (!context) return original;
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  // JPEG has no alpha; PNG is lossless but large. Pick by source type.
  const target = mediaType === 'image/jpeg' ? 'image/jpeg' : 'image/png';
  return canvas.toDataURL(target, 0.92);
}

export function useImagePaste(bridge: TaskBridgeClient | null) {
  const [images, setImages] = useState<PendingImage[]>([]);
  const [error, setError] = useState('');
  const busy = useRef(false);

  const clear = useCallback(() => {
    setImages((current) => {
      current.forEach((image) => URL.revokeObjectURL(image.previewUrl));
      return [];
    });
    setError('');
  }, []);

  const remove = useCallback((attachmentId: string) => {
    setImages((current) => {
      const next = current.filter((image) => image.attachmentId !== attachmentId);
      current.filter((image) => image.attachmentId === attachmentId)
        .forEach((image) => URL.revokeObjectURL(image.previewUrl));
      return next;
    });
  }, []);

  const uploadFiles = useCallback((files: File[]): boolean => {
    const imageFiles = files.filter((file) => ACCEPTED.includes(file.type));
    if (!imageFiles.length) return false;
    if (!bridge) { setError('桌面端连接尚未就绪，暂时不能发送图片'); return true; }
    if (busy.current) return true;
    busy.current = true;
    void (async () => {
      const accepted: PendingImage[] = [];
      let failure = '';
      for (const file of imageFiles) {
        if (images.length + accepted.length >= MAX_IMAGES) {
          failure = `一条消息最多 ${MAX_IMAGES} 张图片`;
          break;
        }
        if (file.size > MAX_SOURCE_BYTES) { failure = '单张图片不能超过 20MB'; continue; }
        try {
          const dataUrl = await downscale(file, file.type);
          const reply = await bridge.uploadImage(dataUrl);
          if (!reply.ok || !reply.attachment) { failure = reply.error || '图片保存失败'; continue; }
          accepted.push({ ...reply.attachment, previewUrl: URL.createObjectURL(file) });
        } catch {
          failure = '图片处理失败，请重试';
        }
      }
      if (accepted.length) setImages((current) => [...current, ...accepted]);
      setError(failure);
      busy.current = false;
    })();
    return true;
  }, [bridge, images.length]);

  /** Returns true when the clipboard held an image, so callers can suppress default paste. */
  const paste = useCallback((event: { clipboardData: DataTransfer | null }): boolean => {
    const files = Array.from(event.clipboardData?.files || []);
    return uploadFiles(files);
  }, [uploadFiles]);

  /** Handles dragged files: uploads supported images and returns non-image filenames for mention insertion. */
  const dropFiles = useCallback((files: File[]): string[] => {
    uploadFiles(files);
    return files
      .filter((file) => !ACCEPTED.includes(file.type))
      .map((file) => file.name.trim())
      .filter(Boolean);
  }, [uploadFiles]);

  const refs = images.map(({ previewUrl: _preview, ...ref }) => ref);
  return { images, refs, error, paste, dropFiles, remove, clear, setError };
}
