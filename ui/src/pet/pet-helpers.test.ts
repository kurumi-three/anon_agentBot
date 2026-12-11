import { describe, expect, it } from 'vitest';
import { sampleAlphaHit } from './hit-mask';
import { computeRmsLevel } from './lip-sync';
import {
  advanceDragShake,
  applyBubbleUnpauseGrace,
  BUBBLE_UNPAUSE_GRACE_MS,
  computeBubbleDwellMs,
  detectSpriteZone,
  resolveEffectiveBottomCrop,
  shouldShowWorkbenchJump,
  tickBubbleMessages,
} from './PetApp';

describe('sampleAlphaHit', () => {
  it('hits opaque silhouette pixels while letting transparent interior gaps pass through', () => {
    const w = 10;
    const h = 10;
    const buf = new Uint8ClampedArray(w * h * 4);
    // Paint two opaque regions (e.g. hair at x=1 and arm at x=8) leaving an interior gap at x=4..5.
    const setOpaque = (x: number, y: number, alpha = 255) => {
      buf[(y * w + x) * 4 + 3] = alpha;
    };
    setOpaque(1, 5, 255);
    setOpaque(8, 5, 255);

    // Direct hits on opaque pixels return true
    expect(sampleAlphaHit(buf, w, h, 0.15, 0.55, 24, 1)).toBe(true);
    expect(sampleAlphaHit(buf, w, h, 0.85, 0.55, 24, 1)).toBe(true);

    // Interior transparent gap between x=1 and x=8 passes clicks through (false)
    expect(sampleAlphaHit(buf, w, h, 0.45, 0.55, 24, 1)).toBe(false);
    expect(sampleAlphaHit(buf, w, h, 0.55, 0.55, 24, 1)).toBe(false);

    // Out-of-bounds always returns false
    expect(sampleAlphaHit(buf, w, h, -0.1, 0.5)).toBe(false);
    expect(sampleAlphaHit(buf, w, h, 1.2, 0.5)).toBe(false);
  });
});

describe('computeRmsLevel', () => {
  it('returns 0 for silence and scales active audio smoothly into [0, 1]', () => {
    expect(computeRmsLevel(new Uint8Array(0))).toBe(0);
    // Flat silence (128 is zero-crossing in unsigned 8-bit PCM)
    expect(computeRmsLevel(new Uint8Array(128).fill(128))).toBe(0);
    // Tiny background hiss below noise floor stays 0 so mouth releases cleanly
    expect(computeRmsLevel(new Uint8Array(128).fill(129))).toBe(0);

    // Moderate speech wave
    const mid = new Uint8Array(128);
    for (let i = 0; i < mid.length; i += 1) {
      mid[i] = i % 2 === 0 ? 160 : 96;
    }
    const midLevel = computeRmsLevel(mid);
    expect(midLevel).toBeGreaterThan(0.2);
    expect(midLevel).toBeLessThanOrEqual(1);

    // Loud peak clamps cleanly to 1
    const loud = new Uint8Array(128).fill(255);
    expect(computeRmsLevel(loud)).toBe(1);
  });
});

describe('resolveEffectiveBottomCrop', () => {
  it('matches pet_window.py _sprite_crops semantics faithfully', () => {
    // When companionChatBottomCrop is unset (null), opening chat keeps rest crop unchanged
    expect(resolveEffectiveBottomCrop(false, 0.0, null, false)).toBe(0.0);
    expect(resolveEffectiveBottomCrop(true, 0.0, null, false)).toBe(0.0);
    expect(resolveEffectiveBottomCrop(true, 0.12, null, false)).toBe(0.12);
    // Explicit companionChatBottomCrop is honored verbatim (clamped to 0.82)
    expect(resolveEffectiveBottomCrop(true, 0.08, 0.62, false)).toBe(0.62);
    expect(resolveEffectiveBottomCrop(false, 0.08, 0.62, false)).toBe(0.08);
    // halfBodyDock keeps at least 0.42 in rest state
    expect(resolveEffectiveBottomCrop(false, 0.08, 0.62, true)).toBe(0.42);
  });
});

describe('adaptive bubble dwell, hover pause, and sprite zones', () => {
  it('scales bubble dwell duration with text length within [4.2s, 18s]', () => {
    expect(computeBubbleDwellMs('好呀')).toBe(4200);
    expect(computeBubbleDwellMs('这是一句中等长度的回复内容，需要多一点阅读时间。')).toBeGreaterThan(5500);
    expect(computeBubbleDwellMs('很长的回复'.repeat(80))).toBe(18_000);
  });

  it('pauses countdown when hovered/focused and grants reading grace on unpause', () => {
    const start = [
      { id: 1, role: 'assistant' as const, text: '短句', createdAt: 0, remainingMs: 900 },
      { id: 2, role: 'user' as const, text: '已过期历史', createdAt: 0, remainingMs: 0 },
    ];
    // Frozen while paused
    expect(tickBubbleMessages(start, 500, true, false)).toBe(start);
    // Ticks down smoothly when unpaused while preserving expired history entries
    const ticked = tickBubbleMessages(start, 400, false, false);
    expect(ticked[0].remainingMs).toBe(500);
    expect(ticked[1].remainingMs).toBe(0);
    // Unpause grace bumps still-visible near-expiring bubbles without reviving expired ones
    const graced = applyBubbleUnpauseGrace(ticked);
    expect(graced[0].remainingMs).toBe(BUBBLE_UNPAUSE_GRACE_MS);
    expect(graced[1].remainingMs).toBe(0);
  });

  it('detects crop-aware head vs body petting zones, drag-shake, and workbench jump replies', () => {
    // Full body: head is top 36%
    expect(detectSpriteZone(0.18, 0)).toBe('head');
    expect(detectSpriteZone(0.55, 0)).toBe('body');
    // Head-peek crop (0.72): almost all visible height is the head
    expect(detectSpriteZone(0.60, 0.72)).toBe('head');

    // Drag-shake requires 3+ direction reversals and >= 180px travel inside window
    const shake = { lastDir: 0, reversals: 0, distance: 0, windowStart: 0, cooldownUntil: 0 };
    expect(advanceDragShake(shake, 60, 1000)).toBe(false);
    expect(advanceDragShake(shake, -60, 1100)).toBe(false);
    expect(advanceDragShake(shake, 60, 1200)).toBe(false);
    expect(advanceDragShake(shake, -60, 1300)).toBe(true);
    // Cooldown prevents spamming right after firing
    expect(advanceDragShake(shake, 90, 1400)).toBe(false);

    expect(shouldShowWorkbenchJump('收到～')).toBe(false);
    expect(shouldShowWorkbenchJump('```ts\nconsole.log(1)\n```')).toBe(true);
    expect(shouldShowWorkbenchJump('a'.repeat(260))).toBe(true);
  });
});
