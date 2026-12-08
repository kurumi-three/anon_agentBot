import type { TaskBridgeClient } from './types';
import { wrapBridge } from './client';
import { consumeInitialWebToken, createHttpBridge, isHttpBrowserSurface } from './http';

export type { TaskBridgeClient, SessionDeleteResult } from './types';
export { parseSnapshot } from './parse';

/** Connect to Qt in the desktop app, HTTP/WS in `personai serve`, or demo data in offline preview. */
export async function connectTaskBridge(): Promise<TaskBridgeClient> {
  if (window.qt?.webChannelTransport && window.QWebChannel) {
    return new Promise((resolve) => {
      new window.QWebChannel!(window.qt!.webChannelTransport, (channel) => {
        resolve(wrapBridge(channel.objects.taskBridge, true));
      });
    });
  }
  if (isHttpBrowserSurface()) {
    const token = consumeInitialWebToken();
    if (token) {
      return createHttpBridge(token);
    }
  }
  const { createMockBridge } = await import('./mock');
  return wrapBridge(createMockBridge(), false);
}
