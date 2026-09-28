import { afterEach, describe, expect, it, vi } from 'vitest';
import { connectTaskBridge } from './index';
import type { NativeBridge, NativeCallback } from './types';

afterEach(() => vi.unstubAllGlobals());

describe('task bridge connection', () => {
  it('uses the Qt transport and preserves native snapshots', async () => {
    const transport = {};
    const native = {
      snapshot: (callback: NativeCallback) => callback(JSON.stringify({
        schemaVersion: 1, helpers: [], tasks: [], knowledge: [],
        workspace: { version: 'native-workspace' },
      })),
    } as unknown as NativeBridge;
    class Channel {
      constructor(actual: unknown, ready: (channel: { objects: { taskBridge: NativeBridge } }) => void) {
        expect(actual).toBe(transport);
        ready({ objects: { taskBridge: native } });
      }
    }
    vi.stubGlobal('window', { qt: { webChannelTransport: transport }, QWebChannel: Channel });
    const client = await connectTaskBridge();
    expect(client.native).toBe(true);
    const snapshot = await client.snapshot();
    expect(snapshot.workspace?.version).toBe('native-workspace');
    expect(snapshot.helpers).toEqual([]);
  });

  it('loads a working preview client without Qt', async () => {
    vi.stubGlobal('window', {});
    const client = await connectTaskBridge();
    expect(client.native).toBe(false);
    const snapshot = await client.snapshot();
    expect(snapshot.schemaVersion).toBe(2);
    expect(Array.isArray(snapshot.tasks)).toBe(true);
    expect(Array.isArray(snapshot.helpers)).toBe(true);
  });
});
