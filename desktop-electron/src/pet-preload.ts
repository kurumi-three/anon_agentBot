import { contextBridge, ipcRenderer } from 'electron';

contextBridge.exposeInMainWorld('personaiPet', {
  setIgnoreMouse: (ignore: boolean): void => {
    ipcRenderer.send('personai:pet-ignore-mouse', Boolean(ignore));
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
  getPetInfo: (): Promise<{ avatarDataUrl: string; backendState: string; port: number | null; scale: number }> =>
    ipcRenderer.invoke('personai:pet-info'),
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
});
