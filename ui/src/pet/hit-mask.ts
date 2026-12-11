/**
 * Throttled low-resolution alpha hit-mask for transparent desktop pet click-through.
 *
 * Avoids calling synchronous WebGL `readPixels` on `mousemove`. Instead, the WebGL
 * canvas is downsampled onto a tiny 2D offscreen canvas (64x72) at a bounded rate
 * (~4-5 Hz) and every pointer move performs an O(1) CPU memory lookup.
 */

export const HIT_MASK_WIDTH = 64;
export const HIT_MASK_HEIGHT = 72;
export const HIT_ALPHA_THRESHOLD = 24;
export const HIT_REFRESH_INTERVAL_MS = 220;

/**
 * Pure O(1) lookup against an RGBA byte buffer using normalized [0, 1] coordinates.
 * Checks a small `radius` neighborhood so thin outlines/hair remain easy to grab
 * while interior gaps between hair and arms still pass clicks through cleanly.
 */
export function sampleAlphaHit(
  data: Uint8ClampedArray | Uint8Array,
  width: number,
  height: number,
  normX: number,
  normY: number,
  threshold = HIT_ALPHA_THRESHOLD,
  radius = 1,
): boolean {
  if (width <= 0 || height <= 0 || data.length < width * height * 4) return false;
  if (normX < 0 || normX > 1 || normY < 0 || normY > 1) return false;

  const cx = Math.min(width - 1, Math.max(0, Math.floor(normX * width)));
  const cy = Math.min(height - 1, Math.max(0, Math.floor(normY * height)));
  const r = Math.max(0, radius);

  for (let dy = -r; dy <= r; dy += 1) {
    const py = cy + dy;
    if (py < 0 || py >= height) continue;
    for (let dx = -r; dx <= r; dx += 1) {
      const px = cx + dx;
      if (px < 0 || px >= width) continue;
      const alpha = data[(py * width + px) * 4 + 3];
      if (alpha >= threshold) return true;
    }
  }
  return false;
}

export class AlphaHitMask {
  private readonly width: number;
  private readonly height: number;
  private readonly minIntervalMs: number;
  private readonly canvas: HTMLCanvasElement | null;
  private readonly ctx: CanvasRenderingContext2D | null;
  private buffer: Uint8ClampedArray | null = null;
  private lastSampleAt = 0;

  constructor(
    width = HIT_MASK_WIDTH,
    height = HIT_MASK_HEIGHT,
    minIntervalMs = HIT_REFRESH_INTERVAL_MS,
  ) {
    this.width = width;
    this.height = height;
    this.minIntervalMs = minIntervalMs;
    if (typeof document !== 'undefined') {
      const el = document.createElement('canvas');
      el.width = width;
      el.height = height;
      this.canvas = el;
      this.ctx = el.getContext('2d', { willReadFrequently: true });
    } else {
      this.canvas = null;
      this.ctx = null;
    }
  }

  invalidate(): void {
    this.lastSampleAt = 0;
    this.buffer = null;
  }

  refresh(source: HTMLCanvasElement | null, nowMs = performance.now(), force = false): boolean {
    if (!source || !this.ctx || !this.canvas) return false;
    if (source.width <= 0 || source.height <= 0) return false;
    if (!force && this.buffer && nowMs - this.lastSampleAt < this.minIntervalMs) {
      return false;
    }
    try {
      this.ctx.clearRect(0, 0, this.width, this.height);
      this.ctx.drawImage(source, 0, 0, this.width, this.height);
      this.buffer = this.ctx.getImageData(0, 0, this.width, this.height).data;
      this.lastSampleAt = nowMs;
      return true;
    } catch {
      return false;
    }
  }

  hitTest(clientX: number, clientY: number, rect: { left: number; top: number; width: number; height: number }): boolean {
    if (!this.buffer || rect.width <= 0 || rect.height <= 0) return false;
    const normX = (clientX - rect.left) / rect.width;
    const normY = (clientY - rect.top) / rect.height;
    return sampleAlphaHit(this.buffer, this.width, this.height, normX, normY);
  }
}
