import type { TaskBridgeClient } from './types';
import { wrapBridge } from './client';

export type { TaskBridgeClient, SessionDeleteResult } from './types';
export { parseSnapshot } from './parse';

/** Connect to Qt in the desktop app; load demo data only in browser preview. */
export async function connectTaskBridge(): Promise<TaskBridgeClient> {
  if (window.qt?.webChannelTransport && window.QWebChannel) {
    return new Promise((resolve) => {
      new window.QWebChannel!(window.qt!.webChannelTransport, (channel) => {
        resolve(wrapBridge(channel.objects.taskBridge, true));
      });
    });
  }
  const { createMockBridge } = await import('./mock');
  return wrapBridge(createMockBridge(), false);
}
