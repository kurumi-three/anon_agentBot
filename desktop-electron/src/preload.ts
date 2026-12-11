import { contextBridge, ipcRenderer } from 'electron';

export type PickDirectoryOptions = {
  title?: string;
  defaultPath?: string;
};

contextBridge.exposeInMainWorld('personaiDesktop', {
  isElectron: true,
  pickDirectory: (options?: PickDirectoryOptions): Promise<string | null> =>
    ipcRenderer.invoke('personai:pick-directory', options || {}),
  openPath: (targetPath: string): Promise<{ ok: boolean; error?: string }> =>
    ipcRenderer.invoke('personai:open-path', targetPath),
  togglePet: (): Promise<boolean> =>
    ipcRenderer.invoke('personai:toggle-pet'),
  backendStatus: () =>
    ipcRenderer.invoke('personai:backend-status'),
  restartBackend: () =>
    ipcRenderer.invoke('personai:restart-backend'),
  onOpenSession: (cb: (sessionId: string) => void) => {
    const listener = (_event: unknown, sessionId: string) => {
      if (typeof sessionId === 'string' && sessionId.trim()) cb(sessionId.trim());
    };
    ipcRenderer.on('personai:open-session', listener);
    return () => ipcRenderer.removeListener('personai:open-session', listener);
  },
});
