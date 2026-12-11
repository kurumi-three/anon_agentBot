import {
  app,
  BrowserWindow,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  screen,
  session,
  shell,
  Tray,
} from 'electron';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { BackendEndpoints, BackendSnapshot, PythonBackendSupervisor } from './backend';
import {
  clampRectToDisplays,
  clampScale,
  computeGlobalGaze,
  computePetWindowSize,
  loadWindowState,
  PersistedWindowState,
  Rect,
  resizeAnchoredBottomRight,
  saveWindowState,
} from './window-state';

const SMOKE_TEST = process.argv.includes('--smoke-test');
const MAX_AUTO_RESTARTS = 2;

const SHELL_DIR = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(SHELL_DIR, '..');

let workbenchWindow: BrowserWindow | null = null;
let adminWindow: BrowserWindow | null = null;
let petWindow: BrowserWindow | null = null;
let splashWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let supervisor: PythonBackendSupervisor | null = null;
let isQuitting = false;
let autoRestartCount = 0;
let logStream: fs.WriteStream | null = null;
let windowState: PersistedWindowState = {};
let petScale = 1.0;
let petChatExpanded = false;
let petPassthrough = false;
let petFullscreenHide = true;
let hiddenByFullscreen = false;
let workbenchBoundsTimer: NodeJS.Timeout | null = null;
let cursorPollTimer: NodeJS.Timeout | null = null;
let fullscreenPollTimer: NodeJS.Timeout | null = null;
let fullscreenCheckInFlight = false;

let dragOriginCursor: { x: number; y: number } | null = null;
let dragOriginBounds: Rect | null = null;
let lastDragCursor: { x: number; y: number } | null = null;
let lastGlobalCursor: { x: number; y: number } | null = null;
let lastCursorMovedAt = Date.now();
let lastSentCursor: { nx: number; ny: number; insideSprite: boolean; passthrough: boolean; idleBucket: number } | null = null;

function resolveDataDir(): string {
  const envDir = (process.env.PERSONAI_DATA_DIR || '').trim();
  return envDir || path.join(REPO_ROOT, '.personai');
}

function resolveLogsDir(): string {
  return path.join(resolveDataDir(), 'logs');
}

function resolveWindowStatePath(): string {
  return path.join(resolveDataDir(), 'electron-window-state.json');
}

function getAllWorkAreas(): Rect[] {
  return screen.getAllDisplays().map((d) => ({ ...d.workArea }));
}

function persistState(): void {
  if (SMOKE_TEST) return;
  saveWindowState(resolveWindowStatePath(), windowState);
}

function savePetBounds(): void {
  if (!petWindow || petWindow.isDestroyed()) return;
  const b = petWindow.getBounds();
  // Persist the compact-mode top-left equivalent (anchored bottom-right) so restarting
  // while chat was open still restores the pet cleanly at the exact same bottom-right spot.
  const compactSize = computePetWindowSize(petScale, false);
  const compactRect = petChatExpanded ? resizeAnchoredBottomRight(b, compactSize) : b;
  windowState.pet = {
    x: compactRect.x,
    y: compactRect.y,
    scale: petScale,
    visible: petWindow.isVisible() || hiddenByFullscreen,
    passthrough: petPassthrough,
    fullscreenHide: petFullscreenHide,
  };
  persistState();
}

function scheduleSaveWorkbenchBounds(): void {
  if (SMOKE_TEST || !workbenchWindow || workbenchWindow.isDestroyed()) return;
  if (workbenchWindow.isMaximized() || workbenchWindow.isMinimized()) return;
  if (workbenchBoundsTimer) clearTimeout(workbenchBoundsTimer);
  workbenchBoundsTimer = setTimeout(() => {
    workbenchBoundsTimer = null;
    if (!workbenchWindow || workbenchWindow.isDestroyed()) return;
    if (workbenchWindow.isMaximized() || workbenchWindow.isMinimized()) return;
    windowState.workbench = workbenchWindow.getBounds();
    persistState();
  }, 300);
}

function clampOpenWindowsToDisplays(): void {
  const areas = getAllWorkAreas();
  if (!areas.length) return;
  if (petWindow && !petWindow.isDestroyed()) {
    const clamped = clampRectToDisplays(petWindow.getBounds(), areas);
    petWindow.setBounds(clamped);
    savePetBounds();
  }
  if (workbenchWindow && !workbenchWindow.isDestroyed() && !workbenchWindow.isMaximized()) {
    const clamped = clampRectToDisplays(workbenchWindow.getBounds(), areas);
    workbenchWindow.setBounds(clamped);
  }
}

function setupMainLogging(): void {
  try {
    const dir = resolveLogsDir();
    fs.mkdirSync(dir, { recursive: true });
    logStream = fs.createWriteStream(path.join(dir, 'electron-main.log'), { flags: 'a' });
  } catch {
    logStream = null;
  }
}

function writeLog(line: string): void {
  const stamped = `[${new Date().toISOString()}] ${line}`;
  try {
    logStream?.write(`${stamped}\n`);
  } catch {
    // Never break app flow on log write error.
  }
  if (SMOKE_TEST || process.env.PERSONAI_ELECTRON_VERBOSE === '1') {
    console.log(stamped);
  }
}

function resolveIconPath(): string {
  const candidate = path.join(REPO_ROOT, 'personai', 'assets', 'companions', 'kenney_shape_blue.png');
  return fs.existsSync(candidate) ? candidate : '';
}

function loadAppIcon() {
  const iconPath = resolveIconPath();
  if (!iconPath) return nativeImage.createEmpty();
  return nativeImage.createFromPath(iconPath);
}

function loadAvatarDataUrl(): string {
  const iconPath = resolveIconPath();
  if (!iconPath) return '';
  try {
    const buf = fs.readFileSync(iconPath);
    return `data:image/png;base64,${buf.toString('base64')}`;
  } catch {
    return '';
  }
}

function configureSameOriginAssetAuth(endpoints: BackendEndpoints): void {
  const filter = {
    urls: [`http://127.0.0.1:${endpoints.port}/api/v1/admin/appearance/live2d/assets/*`],
  };
  session.defaultSession.webRequest.onBeforeSendHeaders(filter, (details, callback) => {
    const requestHeaders = { ...details.requestHeaders };
    if (endpoints.token && !requestHeaders.Authorization && !requestHeaders.authorization) {
      requestHeaders.Authorization = `Bearer ${endpoints.token}`;
    }
    callback({ requestHeaders });
  });
}

function pushPetStatus(bubble?: string): void {
  if (!petWindow || petWindow.isDestroyed()) return;
  const snap = supervisor?.snapshot();
  petWindow.webContents.send('personai:pet-status', {
    backendState: snap?.state ?? 'stopped',
    port: snap?.port ?? null,
    bubble,
  });
}

function createSplashWindow(): BrowserWindow {
  const win = new BrowserWindow({
    width: 460,
    height: 280,
    frame: false,
    resizable: false,
    center: true,
    show: !SMOKE_TEST,
    backgroundColor: '#f7f8fa',
    icon: loadAppIcon(),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      preload: path.join(__dirname, 'preload.js'),
    },
  });
  void win.loadFile(path.join(SHELL_DIR, 'splash.html'));
  return win;
}

function isSameOriginUrl(url: string, baseUrl: string): boolean {
  try {
    const parsed = new URL(url);
    const base = new URL(baseUrl);
    return parsed.origin === base.origin;
  } catch {
    return false;
  }
}

function workbenchUrlForSession(endpoints: BackendEndpoints, sessionId?: string): string {
  const cleaned = (sessionId || '').trim();
  if (!cleaned) return endpoints.workbenchUrl;
  const encodedToken = encodeURIComponent(endpoints.token);
  const encodedSession = encodeURIComponent(cleaned);
  return endpoints.token
    ? `${endpoints.baseUrl}/app/?session=${encodedSession}#token=${encodedToken}`
    : `${endpoints.baseUrl}/app/?session=${encodedSession}`;
}

function adminUrlForPage(endpoints: BackendEndpoints, page?: string): string {
  const cleaned = (page || '').trim();
  if (!cleaned) return endpoints.adminUrl;
  const encodedToken = encodeURIComponent(endpoints.token);
  const encodedPage = encodeURIComponent(cleaned);
  return endpoints.token
    ? `${endpoints.baseUrl}/admin/?page=${encodedPage}#token=${encodedToken}`
    : `${endpoints.baseUrl}/admin/?page=${encodedPage}`;
}

function createWorkbenchWindow(endpoints: BackendEndpoints, initialSessionId?: string): BrowserWindow {
  if (workbenchWindow && !workbenchWindow.isDestroyed()) {
    void workbenchWindow.loadURL(workbenchUrlForSession(endpoints, initialSessionId));
    if (!SMOKE_TEST) {
      workbenchWindow.show();
      workbenchWindow.focus();
    }
    return workbenchWindow;
  }

  const areas = getAllWorkAreas();
  const primary = screen.getPrimaryDisplay().workArea;
  const defaultRect: Rect = {
    x: primary.x + Math.max(0, Math.round((primary.width - 1220) / 2)),
    y: primary.y + Math.max(0, Math.round((primary.height - 820) / 2)),
    width: Math.min(1220, primary.width),
    height: Math.min(820, primary.height),
  };
  const initialBounds = windowState.workbench
    ? clampRectToDisplays(windowState.workbench, areas)
    : defaultRect;

  const win = new BrowserWindow({
    x: initialBounds.x,
    y: initialBounds.y,
    width: initialBounds.width,
    height: initialBounds.height,
    minWidth: 880,
    minHeight: 600,
    title: 'PersonAI 桌宠空间',
    autoHideMenuBar: true,
    show: false,
    backgroundColor: '#f7f8fa',
    icon: loadAppIcon(),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, 'preload.js'),
    },
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isSameOriginUrl(url, endpoints.baseUrl)) {
      return { action: 'allow' };
    }
    if (/^https?:\/\//i.test(url)) {
      void shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  win.on('move', () => scheduleSaveWorkbenchBounds());
  win.on('resize', () => scheduleSaveWorkbenchBounds());

  win.once('ready-to-show', () => {
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.close();
      splashWindow = null;
    }
    if (!SMOKE_TEST) {
      win.show();
      win.focus();
    }
  });

  win.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault();
      win.hide();
    }
  });

  win.on('closed', () => {
    if (workbenchWindow === win) workbenchWindow = null;
  });

  workbenchWindow = win;
  void win.loadURL(workbenchUrlForSession(endpoints, initialSessionId));
  return win;
}

function showWorkbench(sessionId?: string): void {
  const endpoints = supervisor?.getEndpoints();
  if (!endpoints) {
    splashWindow?.show();
    return;
  }
  if (workbenchWindow && !workbenchWindow.isDestroyed()) {
    if (workbenchWindow.isMinimized()) workbenchWindow.restore();
    workbenchWindow.show();
    workbenchWindow.focus();
    if (sessionId && sessionId.trim()) {
      workbenchWindow.webContents.send('personai:open-session', sessionId.trim());
    }
    return;
  }
  createWorkbenchWindow(endpoints, sessionId);
}

function showAdminWindow(page?: string): void {
  const endpoints = supervisor?.getEndpoints();
  if (!endpoints) return;
  const targetUrl = adminUrlForPage(endpoints, page);

  if (adminWindow && !adminWindow.isDestroyed()) {
    if (page && page.trim()) {
      void adminWindow.loadURL(targetUrl);
    }
    if (adminWindow.isMinimized()) adminWindow.restore();
    adminWindow.show();
    adminWindow.focus();
    return;
  }

  const win = new BrowserWindow({
    width: 1120,
    height: 760,
    minWidth: 820,
    minHeight: 560,
    title: 'PersonAI 管理后台',
    autoHideMenuBar: true,
    backgroundColor: '#f7f8fa',
    icon: loadAppIcon(),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, 'preload.js'),
    },
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url) && !isSameOriginUrl(url, endpoints.baseUrl)) {
      void shell.openExternal(url);
      return { action: 'deny' };
    }
    return { action: 'allow' };
  });

  win.on('closed', () => {
    if (adminWindow === win) adminWindow = null;
  });

  adminWindow = win;
  void win.loadURL(targetUrl);
}

function createPetWindow(endpoints: BackendEndpoints): BrowserWindow {
  if (petWindow && !petWindow.isDestroyed()) {
    void petWindow.loadURL(endpoints.petUrl);
    return petWindow;
  }

  petScale = clampScale(windowState.pet?.scale ?? 1.0);
  petPassthrough = Boolean(windowState.pet?.passthrough);
  petFullscreenHide = windowState.pet?.fullscreenHide !== false;
  hiddenByFullscreen = false;
  const size = computePetWindowSize(petScale);
  const areas = getAllWorkAreas();
  const primary = screen.getPrimaryDisplay().workArea;
  const defaultRect: Rect = {
    x: Math.max(primary.x + 20, primary.x + primary.width - size.width - 24),
    y: Math.max(primary.y + 20, primary.y + primary.height - size.height - 20),
    width: size.width,
    height: size.height,
  };
  const saved = windowState.pet;
  const initialBounds = saved
    ? clampRectToDisplays({ x: saved.x, y: saved.y, width: size.width, height: size.height }, areas)
    : defaultRect;

  const win = new BrowserWindow({
    x: initialBounds.x,
    y: initialBounds.y,
    width: initialBounds.width,
    height: initialBounds.height,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    hasShadow: false,
    show: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, 'pet-preload.js'),
    },
  });

  win.setIgnoreMouseEvents(true, { forward: true });

  win.once('ready-to-show', () => {
    const shouldShow = !SMOKE_TEST && (windowState.pet?.visible !== false);
    if (shouldShow) {
      win.showInactive();
      win.webContents.send('personai:pet-render-paused', false);
    } else {
      win.webContents.send('personai:pet-render-paused', true);
    }
    win.webContents.send('personai:pet-passthrough-changed', petPassthrough);
    pushPetStatus();
    refreshTrayMenu();
  });

  win.on('show', () => {
    if (!win.isDestroyed()) {
      win.webContents.send('personai:pet-render-paused', false);
    }
  });

  win.on('hide', () => {
    if (!win.isDestroyed()) {
      win.webContents.send('personai:pet-render-paused', true);
    }
  });

  win.on('closed', () => {
    if (petWindow === win) petWindow = null;
    hiddenByFullscreen = false;
    refreshTrayMenu();
  });

  petWindow = win;
  void win.loadURL(endpoints.petUrl);
  return win;
}

function applyPetScale(nextScale: number): void {
  petScale = clampScale(nextScale);
  if (!petWindow || petWindow.isDestroyed()) {
    windowState.pet = {
      x: windowState.pet?.x ?? 0,
      y: windowState.pet?.y ?? 0,
      scale: petScale,
      visible: windowState.pet?.visible ?? true,
    };
    persistState();
    return;
  }
  const current = petWindow.getBounds();
  const nextSize = computePetWindowSize(petScale, petChatExpanded);
  const nextRect = resizeAnchoredBottomRight(current, nextSize);
  const clamped = clampRectToDisplays(nextRect, getAllWorkAreas());
  petWindow.setBounds(clamped);
  savePetBounds();
}

function applyPetChatExpanded(expanded: boolean): void {
  const next = Boolean(expanded);
  if (petChatExpanded === next) return;
  petChatExpanded = next;
  if (!petWindow || petWindow.isDestroyed()) return;
  const current = petWindow.getBounds();
  const nextSize = computePetWindowSize(petScale, petChatExpanded);
  const nextRect = resizeAnchoredBottomRight(current, nextSize);
  const clamped = clampRectToDisplays(nextRect, getAllWorkAreas());
  petWindow.setBounds(clamped);
  savePetBounds();
}

function applyPetPassthrough(enabled: boolean): void {
  const next = Boolean(enabled);
  petPassthrough = next;
  if (petWindow && !petWindow.isDestroyed()) {
    if (next) {
      petWindow.setIgnoreMouseEvents(true, { forward: true });
    }
    petWindow.webContents.send('personai:pet-passthrough-changed', next);
    pushPetStatus(next ? '已开启鼠标穿透（靠近自动半透明）' : '已关闭鼠标穿透');
  }
  lastSentCursor = null;
  savePetBounds();
  refreshTrayMenu();
}

function applyPetFullscreenHide(enabled: boolean): void {
  petFullscreenHide = Boolean(enabled);
  if (!petFullscreenHide && hiddenByFullscreen && petWindow && !petWindow.isDestroyed()) {
    hiddenByFullscreen = false;
    petWindow.showInactive();
  }
  savePetBounds();
  refreshTrayMenu();
}

function triggerPetQuickAsk(): void {
  const endpoints = supervisor?.getEndpoints();
  if (!endpoints) return;
  if (!petWindow || petWindow.isDestroyed()) {
    windowState.pet = {
      x: windowState.pet?.x ?? 0,
      y: windowState.pet?.y ?? 0,
      scale: petScale,
      visible: true,
      passthrough: false,
      fullscreenHide: petFullscreenHide,
    };
    const win = createPetWindow(endpoints);
    win.once('ready-to-show', () => {
      win.show();
      win.focus();
      win.webContents.send('personai:pet-quick-ask');
    });
    return;
  }
  hiddenByFullscreen = false;
  if (petPassthrough) {
    applyPetPassthrough(false);
  }
  petWindow.setIgnoreMouseEvents(false);
  petWindow.show();
  petWindow.focus();
  petWindow.webContents.send('personai:pet-quick-ask');
  savePetBounds();
  refreshTrayMenu();
}

function startPetBackgroundMonitors(): void {
  if (SMOKE_TEST) return;
  stopPetBackgroundMonitors();

  cursorPollTimer = setInterval(() => {
    if (!petWindow || petWindow.isDestroyed() || !petWindow.isVisible()) return;
    let cursor: { x: number; y: number };
    try {
      cursor = screen.getCursorScreenPoint();
    } catch {
      return;
    }
    const now = Date.now();
    if (!lastGlobalCursor || Math.abs(cursor.x - lastGlobalCursor.x) >= 2 || Math.abs(cursor.y - lastGlobalCursor.y) >= 2) {
      lastGlobalCursor = cursor;
      lastCursorMovedAt = now;
    }
    const idleMs = Math.max(0, now - lastCursorMovedAt);
    const idleBucket = idleMs >= 25_000 ? 2 : idleMs >= 4_500 ? 1 : 0;
    const gaze = computeGlobalGaze(cursor, petWindow.getBounds(), petScale, petChatExpanded);

    const prev = lastSentCursor;
    const changed =
      !prev ||
      Math.abs(gaze.nx - prev.nx) >= 0.015 ||
      Math.abs(gaze.ny - prev.ny) >= 0.015 ||
      gaze.insideSprite !== prev.insideSprite ||
      petPassthrough !== prev.passthrough ||
      idleBucket !== prev.idleBucket;

    if (!changed) return;
    lastSentCursor = {
      nx: gaze.nx,
      ny: gaze.ny,
      insideSprite: gaze.insideSprite,
      passthrough: petPassthrough,
      idleBucket,
    };
    petWindow.webContents.send('personai:pet-cursor-state', {
      nx: gaze.nx,
      ny: gaze.ny,
      insideSprite: gaze.insideSprite,
      passthrough: petPassthrough,
      idleMs,
    });
  }, 40);

  fullscreenPollTimer = setInterval(() => {
    if (!petFullscreenHide || fullscreenCheckInFlight) return;
    if (!petWindow || petWindow.isDestroyed()) return;
    if (!petWindow.isVisible() && !hiddenByFullscreen) return;
    const endpoints = supervisor?.getEndpoints();
    if (!endpoints) return;
    fullscreenCheckInFlight = true;
    const headers: Record<string, string> = {};
    if (endpoints.token) headers.Authorization = `Bearer ${endpoints.token}`;
    void fetch(`${endpoints.baseUrl}/api/v1/admin/appearance/live2d/desktop-state?ignore_pid=${process.pid}`, {
      headers,
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((body: { ok?: boolean; data?: { fullscreen?: boolean } } | null) => {
        if (!petWindow || petWindow.isDestroyed() || !petFullscreenHide) return;
        const isFs = Boolean(body?.ok && body.data?.fullscreen);
        if (isFs && petWindow.isVisible() && !petWindow.isFocused() && !dragOriginCursor) {
          hiddenByFullscreen = true;
          petWindow.hide();
          refreshTrayMenu();
        } else if (!isFs && hiddenByFullscreen) {
          hiddenByFullscreen = false;
          petWindow.showInactive();
          refreshTrayMenu();
        }
      })
      .catch(() => undefined)
      .finally(() => {
        fullscreenCheckInFlight = false;
      });
  }, 1800);
}

function stopPetBackgroundMonitors(): void {
  if (cursorPollTimer) {
    clearInterval(cursorPollTimer);
    cursorPollTimer = null;
  }
  if (fullscreenPollTimer) {
    clearInterval(fullscreenPollTimer);
    fullscreenPollTimer = null;
  }
  lastSentCursor = null;
}

function togglePetWindow(): boolean {
  const endpoints = supervisor?.getEndpoints();
  if (!petWindow || petWindow.isDestroyed()) {
    if (!endpoints) return false;
    windowState.pet = {
      x: windowState.pet?.x ?? 0,
      y: windowState.pet?.y ?? 0,
      scale: petScale,
      visible: true,
      passthrough: petPassthrough,
      fullscreenHide: petFullscreenHide,
    };
    createPetWindow(endpoints);
    refreshTrayMenu();
    return true;
  }
  if (petWindow.isVisible()) {
    hiddenByFullscreen = false;
    petWindow.hide();
    savePetBounds();
    refreshTrayMenu();
    return false;
  }
  hiddenByFullscreen = false;
  petWindow.showInactive();
  pushPetStatus();
  savePetBounds();
  refreshTrayMenu();
  return true;
}

function buildPetContextMenu(): Menu {
  return Menu.buildFromTemplate([
    {
      label: petChatExpanded ? '收起对话' : '展开对话（Alt+Shift+Space）',
      click: () => {
        if (petWindow && !petWindow.isDestroyed()) {
          if (petPassthrough) applyPetPassthrough(false);
          petWindow.webContents.send('personai:pet-toggle-chat');
        }
      },
    },
    { label: '打开工作台', click: () => showWorkbench() },
    { type: 'separator' },
    {
      label: '鼠标穿透（靠近半透明防挡屏）',
      type: 'checkbox',
      checked: petPassthrough,
      click: (item) => applyPetPassthrough(item.checked),
    },
    {
      label: '全屏 / 游戏时自动隐藏',
      type: 'checkbox',
      checked: petFullscreenHide,
      click: (item) => applyPetFullscreenHide(item.checked),
    },
    { type: 'separator' },
    { label: '桌宠形象…', click: () => showAdminWindow('appearance') },
    { label: '设置…', click: () => showAdminWindow() },
    { type: 'separator' },
    { label: '隐藏桌宠（Alt+Shift+H）', click: () => { hiddenByFullscreen = false; petWindow?.hide(); savePetBounds(); refreshTrayMenu(); } },
    { label: '重启 Python 后端', click: () => { void restartBackendWithUi(); } },
    { type: 'separator' },
    { label: '退出', click: () => { void quitCleanly(); } },
  ]);
}

function refreshTrayMenu(): void {
  if (!tray) return;
  const snap = supervisor?.snapshot();
  const statusLabel = snap?.state === 'running'
    ? `后端运行中 (127.0.0.1:${snap.port})`
    : snap?.state === 'starting'
      ? '后端启动中…'
      : '后端未运行';
  const petVisible = Boolean(petWindow && !petWindow.isDestroyed() && petWindow.isVisible());

  const menu = Menu.buildFromTemplate([
    { label: `PersonAI · ${statusLabel}`, enabled: false },
    { type: 'separator' },
    { label: '打开桌宠空间（工作台）', click: () => showWorkbench() },
    { label: '一键闪聊（Alt+Shift+Space）', click: () => triggerPetQuickAsk() },
    { label: petVisible ? '隐藏悬浮桌宠（Alt+Shift+H）' : '显示悬浮桌宠（Alt+Shift+H）', click: () => { togglePetWindow(); } },
    {
      label: '鼠标穿透（靠近半透明防挡屏）',
      type: 'checkbox',
      checked: petPassthrough,
      click: (item) => applyPetPassthrough(item.checked),
    },
    {
      label: '全屏 / 游戏时自动隐藏',
      type: 'checkbox',
      checked: petFullscreenHide,
      click: (item) => applyPetFullscreenHide(item.checked),
    },
    { label: '打开管理后台（设置）', click: () => showAdminWindow() },
    { type: 'separator' },
    { label: '重启 Python 后端', click: () => { void restartBackendWithUi(); } },
    { label: '打开日志目录', click: () => { void shell.openPath(resolveLogsDir()); } },
    { type: 'separator' },
    { label: '退出 PersonAI', click: () => { void quitCleanly(); } },
  ]);
  tray.setContextMenu(menu);
  tray.setToolTip(`PersonAI Assistant (${statusLabel})`);
}

function setupTray(): void {
  if (SMOKE_TEST) return;
  const rawIcon = loadAppIcon();
  const trayIcon = rawIcon.isEmpty() ? rawIcon : rawIcon.resize({ width: 16, height: 16 });
  tray = new Tray(trayIcon);
  tray.on('double-click', () => showWorkbench());
  refreshTrayMenu();
}

async function restartBackendWithUi(): Promise<BackendSnapshot> {
  if (!supervisor) {
    return { state: 'stopped', port: null, pid: null, restartCount: 0, lastError: 'Supervisor not initialized', recentLogs: [] };
  }
  pushPetStatus('正在重启 Python 后端…');
  try {
    const endpoints = await supervisor.restart();
    configureSameOriginAssetAuth(endpoints);
    autoRestartCount = 0;
    if (workbenchWindow && !workbenchWindow.isDestroyed()) {
      void workbenchWindow.loadURL(endpoints.workbenchUrl);
    } else {
      createWorkbenchWindow(endpoints);
    }
    if (petWindow && !petWindow.isDestroyed()) {
      void petWindow.loadURL(endpoints.petUrl);
    }
    if (adminWindow && !adminWindow.isDestroyed()) {
      void adminWindow.loadURL(endpoints.adminUrl);
    }
    pushPetStatus('Python 后端已恢复连接');
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    writeLog(`[electron] restart failed: ${msg}`);
    pushPetStatus('Python 后端重启失败');
    if (!SMOKE_TEST) {
      void dialog.showErrorBox('PersonAI 后端重启失败', msg);
    }
  }
  refreshTrayMenu();
  return supervisor.snapshot();
}

function registerIpcHandlers(): void {
  ipcMain.handle('personai:pick-directory', async (_event, options: { title?: string; defaultPath?: string }) => {
    const parent = BrowserWindow.getFocusedWindow() ?? workbenchWindow ?? undefined;
    const res = parent
      ? await dialog.showOpenDialog(parent, {
          title: options?.title || '选择工作空间目录',
          defaultPath: options?.defaultPath || undefined,
          properties: ['openDirectory'],
        })
      : await dialog.showOpenDialog({
          title: options?.title || '选择工作空间目录',
          defaultPath: options?.defaultPath || undefined,
          properties: ['openDirectory'],
        });
    if (res.canceled || res.filePaths.length === 0) return null;
    return res.filePaths[0];
  });

  ipcMain.handle('personai:open-path', async (_event, targetPath: string) => {
    const cleaned = String(targetPath || '').trim();
    if (!cleaned) return { ok: false, error: '路径为空' };
    const err = await shell.openPath(cleaned);
    return err ? { ok: false, error: err } : { ok: true };
  });

  ipcMain.handle('personai:toggle-pet', () => togglePetWindow());
  ipcMain.handle('personai:backend-status', () => supervisor?.snapshot() ?? null);
  ipcMain.handle('personai:restart-backend', () => restartBackendWithUi());

  ipcMain.on('personai:pet-ignore-mouse', (_event, ignore: boolean) => {
    if (!petWindow || petWindow.isDestroyed()) return;
    const effectiveIgnore = petPassthrough ? true : Boolean(ignore);
    petWindow.setIgnoreMouseEvents(effectiveIgnore, { forward: true });
  });

  ipcMain.on('personai:pet-set-passthrough', (_event, enabled: boolean) => {
    applyPetPassthrough(enabled);
  });

  ipcMain.on('personai:pet-set-fullscreen-hide', (_event, enabled: boolean) => {
    applyPetFullscreenHide(enabled);
  });

  ipcMain.on('personai:quit-app', () => {
    void quitCleanly(0);
  });

  ipcMain.on('personai:pet-drag-start', () => {
    if (!petWindow || petWindow.isDestroyed()) return;
    dragOriginCursor = screen.getCursorScreenPoint();
    lastDragCursor = dragOriginCursor;
    dragOriginBounds = petWindow.getBounds();
  });

  ipcMain.on('personai:pet-drag-move', () => {
    if (!petWindow || petWindow.isDestroyed() || !dragOriginCursor || !dragOriginBounds) return;
    const current = screen.getCursorScreenPoint();
    const dx = lastDragCursor ? current.x - lastDragCursor.x : 0;
    const dy = lastDragCursor ? current.y - lastDragCursor.y : 0;
    lastDragCursor = current;
    const nextX = Math.round(dragOriginBounds.x + (current.x - dragOriginCursor.x));
    const nextY = Math.round(dragOriginBounds.y + (current.y - dragOriginCursor.y));
    // setBounds with fixed size avoids Windows HiDPI scale drift across 100% <-> 150% displays.
    petWindow.setBounds({
      x: nextX,
      y: nextY,
      width: dragOriginBounds.width,
      height: dragOriginBounds.height,
    });
    if (dx !== 0 || dy !== 0) {
      petWindow.webContents.send('personai:pet-drag-delta', { dx, dy });
    }
  });

  ipcMain.on('personai:pet-drag-end', () => {
    dragOriginCursor = null;
    dragOriginBounds = null;
    lastDragCursor = null;
    if (petWindow && !petWindow.isDestroyed()) {
      const clamped = clampRectToDisplays(petWindow.getBounds(), getAllWorkAreas());
      petWindow.setBounds(clamped);
      savePetBounds();
    }
  });

  ipcMain.on('personai:pet-set-scale', (_event, scale: number) => {
    applyPetScale(scale);
  });

  ipcMain.on('personai:pet-chat-expanded', (_event, expanded: boolean) => {
    applyPetChatExpanded(expanded);
  });

  ipcMain.on('personai:open-workbench', (_event, sessionId?: string) => showWorkbench(sessionId));
  ipcMain.on('personai:open-settings', (_event, page?: string) => showAdminWindow(page));
  ipcMain.on('personai:hide-pet', () => {
    hiddenByFullscreen = false;
    petWindow?.hide();
    savePetBounds();
    refreshTrayMenu();
  });
  ipcMain.on('personai:pet-context-menu', () => {
    if (!petWindow || petWindow.isDestroyed()) return;
    buildPetContextMenu().popup({ window: petWindow });
  });

  ipcMain.handle('personai:pet-info', () => {
    const snap = supervisor?.snapshot();
    return {
      avatarDataUrl: loadAvatarDataUrl(),
      backendState: snap?.state ?? 'stopped',
      port: snap?.port ?? null,
      scale: petScale,
      passthrough: petPassthrough,
      fullscreenHide: petFullscreenHide,
    };
  });
}

async function quitCleanly(exitCode = 0): Promise<void> {
  if (isQuitting) return;
  isQuitting = true;
  writeLog('[electron] shutting down cleanly');
  if (workbenchBoundsTimer) {
    clearTimeout(workbenchBoundsTimer);
    workbenchBoundsTimer = null;
  }
  stopPetBackgroundMonitors();
  try {
    savePetBounds();
    if (workbenchWindow && !workbenchWindow.isDestroyed() && !workbenchWindow.isMaximized() && !workbenchWindow.isMinimized()) {
      windowState.workbench = workbenchWindow.getBounds();
      persistState();
    }
  } catch {
    // Ignore final persistence errors during quit.
  }
  try {
    globalShortcut.unregisterAll();
  } catch {
    // Ignore if app not ready.
  }
  try {
    await supervisor?.stop();
  } catch (err) {
    writeLog(`[electron] backend stop error: ${String(err)}`);
  }
  try {
    tray?.destroy();
    tray = null;
  } catch {
    // Ignore tray teardown errors.
  }
  logStream?.end();
  app.exit(exitCode);
}

async function bootstrap(): Promise<void> {
  setupMainLogging();
  windowState = SMOKE_TEST ? {} : loadWindowState(resolveWindowStatePath());
  writeLog(`[electron] starting shell (repoRoot=${REPO_ROOT}, smokeTest=${SMOKE_TEST})`);

  registerIpcHandlers();
  setupTray();
  screen.on('display-removed', () => clampOpenWindowsToDisplays());
  screen.on('display-metrics-changed', () => clampOpenWindowsToDisplays());

  if (!SMOKE_TEST) {
    splashWindow = createSplashWindow();
  }

  supervisor = new PythonBackendSupervisor({
    repoRoot: REPO_ROOT,
    preferredPort: SMOKE_TEST ? 0 : 8765,
    onLog: (line) => writeLog(line),
    onStateChange: () => {
      refreshTrayMenu();
      pushPetStatus();
    },
    onUnexpectedExit: () => {
      if (isQuitting || SMOKE_TEST) return;
      if (autoRestartCount < MAX_AUTO_RESTARTS) {
        autoRestartCount += 1;
        writeLog(`[electron] backend exited unexpectedly; auto-restarting (${autoRestartCount}/${MAX_AUTO_RESTARTS})`);
        pushPetStatus(`后端异常退出，正在自动恢复（${autoRestartCount}/${MAX_AUTO_RESTARTS}）…`);
        setTimeout(() => {
          if (!isQuitting) void restartBackendWithUi();
        }, 1200);
      } else {
        pushPetStatus('后端连续异常，请在托盘点击重启或查看日志');
        void dialog.showMessageBox({
          type: 'warning',
          title: 'PersonAI Python 后端已停止',
          message: 'Python 后端意外退出且自动恢复未成功。窗口界面仍保持运行，你可以尝试重启后端或查看日志。',
          buttons: ['重启后端', '打开日志目录', '忽略'],
        }).then(({ response }) => {
          if (response === 0) void restartBackendWithUi();
          else if (response === 1) void shell.openPath(resolveLogsDir());
        });
      }
    },
  });

  try {
    const endpoints = await supervisor.start();
    configureSameOriginAssetAuth(endpoints);
    writeLog(`[electron] backend ready on 127.0.0.1:${endpoints.port}`);

    const mainWin = createWorkbenchWindow(endpoints);
    const petWin = createPetWindow(endpoints);

    if (!SMOKE_TEST) {
      startPetBackgroundMonitors();
      for (const [accelerator, handler] of [
        ['CommandOrControl+Shift+Space', () => showWorkbench()],
        ['Alt+Shift+Space', () => triggerPetQuickAsk()],
        ['Alt+Shift+H', () => { togglePetWindow(); }],
      ] as const) {
        try {
          globalShortcut.register(accelerator, handler);
        } catch {
          // Shortcut may already be registered by another app.
        }
      }
    } else {
      const waitLoad = (win: BrowserWindow, label: string) =>
        new Promise<void>((resolve, reject) => {
          const timer = setTimeout(() => reject(new Error(`${label} did-finish-load timeout`)), 15_000);
          win.webContents.once('did-finish-load', () => {
            clearTimeout(timer);
            resolve();
          });
        });
      await Promise.all([waitLoad(mainWin, 'Workbench'), waitLoad(petWin, 'Pet')]);
      console.log(`SMOKE_TEST_OK port=${endpoints.port} surfaces=app,pet`);
      await quitCleanly(0);
    }
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    writeLog(`[electron] startup failed: ${message}`);
    if (SMOKE_TEST) {
      console.error(`SMOKE_TEST_FAILED: ${message}`);
      await quitCleanly(1);
      return;
    }
    const { response } = await dialog.showMessageBox({
      type: 'error',
      title: 'PersonAI 启动失败',
      message: '无法启动无头 Python 后端',
      detail: message,
      buttons: ['打开日志目录', '退出'],
    });
    if (response === 0) {
      void shell.openPath(resolveLogsDir());
    }
    await quitCleanly(1);
  }
}

if (!SMOKE_TEST && !app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    showWorkbench();
  });

  app.on('window-all-closed', () => {
    // Keep alive in system tray on desktop until explicit Quit.
  });

  app.on('before-quit', () => {
    if (!isQuitting) {
      void quitCleanly(0);
    }
  });

  void app.whenReady().then(bootstrap);
}
