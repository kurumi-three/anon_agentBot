import { describe, expect, it } from 'vitest';
import { crc32, storeZip } from './zip';

describe('crc32', () => {
  it('matches the standard check value', () => {
    expect(crc32(new TextEncoder().encode('123456789'))).toBe(0xcbf43926);
    expect(crc32(new Uint8Array())).toBe(0);
  });
});

describe('storeZip', () => {
  it('writes UTF-8 flagged local and central records', async () => {
    const zip = new Uint8Array(await (await storeZip([
      { path: '模型/模型.model3.json', file: new Blob(['{}']) },
      { path: '模型\\贴图/texture_00.png', file: new Blob([new Uint8Array([1, 2, 3])]) },
    ])).arrayBuffer());
    const view = new DataView(zip.buffer);
    expect(view.getUint32(0, true)).toBe(0x04034b50);
    expect(view.getUint16(6, true) & 0x0800).toBe(0x0800);
    expect(view.getUint32(14, true)).toBe(crc32(new TextEncoder().encode('{}')));
    const end = zip.length - 22;
    expect(view.getUint32(end, true)).toBe(0x06054b50);
    expect(view.getUint16(end + 10, true)).toBe(2);
    const central = view.getUint32(end + 16, true);
    expect(view.getUint32(central, true)).toBe(0x02014b50);
    const text = new TextDecoder().decode(zip);
    expect(text).toContain('模型/贴图/texture_00.png');
    expect(text).not.toContain('\\');
  });
});
