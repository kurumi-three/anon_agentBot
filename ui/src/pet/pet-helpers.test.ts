import { describe, expect, it } from 'vitest';
import { sampleAlphaHit } from './hit-mask';
import { computeRmsLevel } from './lip-sync';
import { resolveEffectiveBottomCrop } from './PetApp';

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
