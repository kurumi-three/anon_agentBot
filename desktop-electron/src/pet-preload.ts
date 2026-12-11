import { contextBridge, ipcRenderer, webUtils } from 'electron';

type PetCursorStatePayload = {
  nx: number;
  ny: number;
  insideSprite: boolean;
  passthrough: boolean;
  idleMs: number;
};

contextBridge.exposeInMainWorld('personaiPet', {
  setIgnoreMouse: (ignore: boolean): void => {
    ipcRenderer.send('personai:pet-ignore-mouse', Boolean(ignore));
  },
  setPassthrough: (enabled: boolean): void => {
    ipcRenderer.send('personai:pet-set-passthrough', Boolean(enabled));
  },
  setFullscreenHide: (enabled: boolean): void => {
    ipcRenderer.send('personai:pet-set-fullscreen-hide', Boolean(enabled));
  },
  quitApp: (): void => {
    ipcRenderer.send('personai:quit-app');
  },
  dragStart: (): void => {
    ipcRenderer.send('personai:pet-drag-start');
  },
  dragMove: (): void => {
    ipcRenderer.send('personai:pet-drag-move');
  },
  dragEnd: (): void => {
    ipcRenderer.send('personai:pet-drag-end');
  },
  setScale: (scale: number): void => {
    ipcRenderer.send('personai:pet-set-scale', Number(scale));
  },
  setChatExpanded: (expanded: boolean): void => {
    ipcRenderer.send('personai:pet-chat-expanded', Boolean(expanded));
  },
  openWorkbench: (sessionId?: string): void => {
    ipcRenderer.send('personai:open-workbench', typeof sessionId === 'string' ? sessionId : '');
  },
  openSettings: (page?: string): void => {
    ipcRenderer.send('personai:open-settings', typeof page === 'string' ? page : '');
  },
  hidePet: (): void => {
    ipcRenderer.send('personai:hide-pet');
  },
  showContextMenu: (): void => {
    ipcRenderer.send('personai:pet-context-menu');
  },
  getPathForFile: (file: File): string => {
    try {
      return webUtils.getPathForFile(file) || '';
    } catch {
      return '';
    }
  },
  getPetInfo: (): Promise<{
    avatarDataUrl: string;
    backendState: string;
    port: number | null;
    scale: number;
    passthrough: boolean;
    fullscreenHide: boolean;
  }> => ipcRenderer.invoke('personai:pet-info'),
  onStatus: (cb: (payload: { backendState: string; port: number | null; bubble?: string }) => void) => {
    const listener = (_event: unknown, payload: { backendState: string; port: number | null; bubble?: string }) => {
      cb(payload);
    };
    ipcRenderer.on('personai:pet-status', listener);
    return () => ipcRenderer.removeListener('personai:pet-status', listener);
  },
  onToggleChat: (cb: () => void) => {
    const listener = () => cb();
    ipcRenderer.on('personai:pet-toggle-chat', listener);
    return () => ipcRenderer.removeListener('personai:pet-toggle-chat', listener);
  },
  onQuickAsk: (cb: () => void) => {
    const listener = () => cb();
    ipcRenderer.on('personai:pet-quick-ask', listener);
    return () => ipcRenderer.removeListener('personai:pet-quick-ask', listener);
  },
  onCursorState: (cb: (payload: PetCursorStatePayload) => void) => {
    const listener = (_event: unknown, payload: PetCursorStatePayload) => cb(payload);
    ipcRenderer.on('personai:pet-cursor-state', listener);
    return () => ipcRenderer.removeListener('personai:pet-cursor-state', listener);
  },
  onDragDelta: (cb: (payload: { dx: number; dy: number }) => void) => {
    const listener = (_event: unknown, payload: { dx: number; dy: number }) => cb(payload);
    ipcRenderer.on('personai:pet-drag-delta', listener);
    return () => ipcRenderer.removeListener('personai:pet-drag-delta', listener);
  },
  onRenderPaused: (cb: (paused: boolean) => void) => {
    const listener = (_event: unknown, paused: boolean) => cb(Boolean(paused));
    ipcRenderer.on('personai:pet-render-paused', listener);
    return () => ipcRenderer.removeListener('personai:pet-render-paused', listener);
  },
  onPassthroughChanged: (cb: (enabled: boolean) => void) => {
    const listener = (_event: unknown, enabled: boolean) => cb(Boolean(enabled));
    ipcRenderer.on('personai:pet-passthrough-changed', listener);
    return () => ipcRenderer.removeListener('personai:pet-passthrough-changed', listener);
  },
});
