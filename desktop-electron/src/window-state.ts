import * as fs from 'node:fs';
import * as path from 'node:path';

export type Rect = { x: number; y: number; width: number; height: number };

export type PersistedWindowState = {
  pet?: {
    x: number;
    y: number;
    scale: number;
    visible: boolean;
    passthrough?: boolean;
    fullscreenHide?: boolean;
  };
  workbench?: Rect;
};

export type GlobalGazeSample = {
  nx: number;
  ny: number;
  insideSprite: boolean;
};

/**
 * Map global screen cursor coordinates into normalized [-1, 1] gaze direction
 * relative to the pet's head, plus whether the cursor is hovering over the sprite
 * silhouette area (used for proximity auto-ghosting in click-through mode).
 */
export function computeGlobalGaze(
  cursor: { x: number; y: number },
  winBounds: Rect,
  scale: number,
  chatExpanded = false,
): GlobalGazeSample {
  const s = clampScale(scale);
  const spriteW = Math.round(220 * s);
  const spriteH = Math.round(320 * s);
  const spriteRight = winBounds.x + winBounds.width - 12;
  const spriteLeft = Math.max(winBounds.x, spriteRight - spriteW);
  const footerReserve = chatExpanded ? 96 : 6;
  const spriteBottom = winBounds.y + winBounds.height - footerReserve;
  const visibleH = Math.min(spriteH, Math.max(108, spriteBottom - winBounds.y));
  const spriteTop = Math.max(winBounds.y, spriteBottom - visibleH);

  const insideSprite =
    cursor.x >= spriteLeft - 14 &&
    cursor.x <= spriteRight + 14 &&
    cursor.y >= spriteTop - 10 &&
    cursor.y <= spriteBottom + 10;

  const headX = (spriteLeft + spriteRight) / 2;
  const headY = spriteTop + visibleH * 0.28;
  const nx = Math.max(-1, Math.min(1, (cursor.x - headX) / 520));
  const ny = Math.max(-1, Math.min(1, (cursor.y - headY) / 360));
  return {
    nx: Math.round(nx * 1000) / 1000,
    ny: Math.round(ny * 1000) / 1000,
    insideSprite,
  };
}

export const PET_BASE_WIDTH = 280;
export const PET_BASE_HEIGHT = 380;
export const PET_CHAT_WIDTH = 368;
export const PET_CHAT_HEIGHT = 500;

export function clampScale(scale: number): number {
  if (!Number.isFinite(scale)) return 1.0;
  return Math.max(0.65, Math.min(1.60, Number(scale)));
}

export function computePetWindowSize(scale: number, chatExpanded = false): { width: number; height: number } {
  const s = clampScale(scale);
  if (chatExpanded) {
    const width = Math.round(Math.max(PET_CHAT_WIDTH, PET_BASE_WIDTH * s + 24));
    const height = Math.round(Math.max(PET_CHAT_HEIGHT, 240 + 240 * s));
    return { width, height };
  }
  const width = Math.round(Math.max(260, PET_BASE_WIDTH * Math.max(0.92, s)));
  const height = Math.round(Math.max(330, PET_BASE_HEIGHT * Math.max(0.85, s)));
  return { width, height };
}

/** Resize around the bottom-right corner so opening/closing chat keeps the pet anchored in place. */
export function resizeAnchoredBottomRight(current: Rect, nextSize: { width: number; height: number }): Rect {
  return {
    x: Math.round(current.x + (current.width - nextSize.width)),
    y: Math.round(current.y + (current.height - nextSize.height)),
    width: nextSize.width,
    height: nextSize.height,
  };
}

function centerDistanceSq(a: Rect, b: Rect): number {
  const ax = a.x + a.width / 2;
  const ay = a.y + a.height / 2;
  const bx = b.x + b.width / 2;
  const by = b.y + b.height / 2;
  return (ax - bx) ** 2 + (ay - by) ** 2;
}

/**
 * Clamp a saved window rectangle into the nearest available display `workArea`.
 * Prevents a pet or workbench window from restoring off-screen after an external
 * monitor is unplugged or display scaling changes (e.g. 100% <-> 150%).
 */
export function clampRectToDisplays(rect: Rect, workAreas: Rect[]): Rect {
  if (!workAreas.length) return { ...rect };
  let target = workAreas[0];
  let bestDist = Infinity;
  const cx = rect.x + rect.width / 2;
  const cy = rect.y + rect.height / 2;

  for (const area of workAreas) {
    const inside = cx >= area.x && cx <= area.x + area.width && cy >= area.y && cy <= area.y + area.height;
    if (inside) {
      target = area;
      break;
    }
    const dist = centerDistanceSq(rect, area);
    if (dist < bestDist) {
      bestDist = dist;
      target = area;
    }
  }

  const width = Math.min(Math.max(200, Math.round(rect.width)), target.width);
  const height = Math.min(Math.max(200, Math.round(rect.height)), target.height);
  const maxX = target.x + Math.max(0, target.width - width);
  const maxY = target.y + Math.max(0, target.height - height);
  const x = Math.min(maxX, Math.max(target.x, Math.round(rect.x)));
  const y = Math.min(maxY, Math.max(target.y, Math.round(rect.y)));
  return { x, y, width, height };
}

export function loadWindowState(filePath: string): PersistedWindowState {
  try {
    const raw = JSON.parse(fs.readFileSync(filePath, 'utf-8')) as unknown;
    if (!raw || typeof raw !== 'object') return {};
    return raw as PersistedWindowState;
  } catch {
    return {};
  }
}

export function saveWindowState(filePath: string, state: PersistedWindowState): void {
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    const tmp = `${filePath}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(state, null, 2) + '\n', 'utf-8');
    fs.renameSync(tmp, filePath);
  } catch {
    // Non-fatal persistence failure.
  }
}
