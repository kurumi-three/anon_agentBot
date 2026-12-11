export type Live2DEmotionTarget = {
  kind: 'expression' | 'params';
  target: string | Record<string, number>;
};

export type Live2DModelProfile = {
  expressions: string[];
  toggles: string[];
  persistentExpressions: string[];
  workingExpression?: string | null;
  idlePropExpression?: string | null;
  activeToggles: string[];
  emotions: string[];
  emotionMap: Record<string, Live2DEmotionTarget>;
  motionGroups: string[];
  motionMap: Record<string, string>;
  channels: Record<string, string>;
  mouth: boolean;
  gaze: boolean;
};

export type PetThemeSnapshot = {
  dark?: boolean;
  brand?: string;
  brandInk?: string;
  brandFill?: string;
  brandLine?: string;
};

export type ActiveLive2DModel = {
  enabled: boolean;
  selected: boolean;
  renderable: boolean;
  modelId: string | null;
  assetKey: string | null;
  name: string;
  assistantName?: string;
  theme?: PetThemeSnapshot;
  modelFile: string | null;
  entryUrl: string | null;
  status: string;
  message: string;
  scale: number;
  halfBodyDock: boolean;
  bottomCrop: number;
  chatBottomCrop: number | null;
  profile: Live2DModelProfile | null;
  companion?: Record<string, unknown>;
};

export type CompanionCommand = {
  action?: string;
  emotion?: string;
  expression?: string;
  enable_toggles?: string[];
  disable_toggles?: string[];
  reset_toggles?: boolean;
  scale?: number;
  half_body_dock?: boolean;
  bubble?: string;
};

export type PetBubbleTone = 'info' | 'reply' | 'attention' | 'error';

export type PetBubble = {
  id: number;
  text: string;
  tone: PetBubbleTone;
  actionLabel?: string;
  sessionId?: string;
  settingsPage?: string;
  sticky?: boolean;
};

export type PetCursorState = {
  nx: number;
  ny: number;
  insideSprite: boolean;
  passthrough: boolean;
  idleMs: number;
};

export type PetUploadedAttachment = {
  id: string;
  name: string;
  mimeType: string;
  size: number;
  previewUrl?: string;
};

export type PetChatModelChoice = {
  id: string;
  name: string;
  model: string;
};

export type PetChatModelsSelection = {
  revision: string;
  selectedProviderId: string;
  current: PetChatModelChoice | null;
  choices: PetChatModelChoice[];
};

export type PetHostBridge = {
  setIgnoreMouse?: (ignore: boolean) => void;
  setPassthrough?: (enabled: boolean) => void;
  setFullscreenHide?: (enabled: boolean) => void;
  quitApp?: () => void;
  dragStart?: () => void;
  dragMove?: () => void;
  dragEnd?: () => void;
  setScale?: (scale: number) => void;
  setChatExpanded?: (expanded: boolean) => void;
  openWorkbench?: (sessionId?: string) => void;
  openSettings?: (page?: string) => void;
  hidePet?: () => void;
  showContextMenu?: () => void;
  getPathForFile?: (file: File) => string;
  getPetInfo?: () => Promise<{
    avatarDataUrl?: string;
    backendState?: string;
    port?: number | null;
    scale?: number;
    passthrough?: boolean;
    fullscreenHide?: boolean;
  }>;
  onStatus?: (cb: (payload: { backendState?: string; port?: number | null; bubble?: string }) => void) => () => void;
  onToggleChat?: (cb: () => void) => () => void;
  onQuickAsk?: (cb: () => void) => () => void;
  onCursorState?: (cb: (payload: PetCursorState) => void) => () => void;
  onDragDelta?: (cb: (payload: { dx: number; dy: number }) => void) => () => void;
  onRenderPaused?: (cb: (paused: boolean) => void) => () => void;
  onPassthroughChanged?: (cb: (enabled: boolean) => void) => () => void;
};

export function petHostBridge(): PetHostBridge | null {
  if (typeof window === 'undefined') return null;
  const host = (window as Window & { personaiPet?: PetHostBridge }).personaiPet;
  return host ?? null;
}
