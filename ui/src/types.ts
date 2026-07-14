export type Helper = {
  id: string;
  name: string;
  persona?: string;
  tint?: string;
  avatar?: {
    kind?: string;
    path?: string;
  };
  avatarUrl?: string;
  providerId?: string;
  canvasPos?: [number, number] | null;
};

export type LinkedMember = {
  id: string;
  name: string;
  tint?: string;
};

export type TaskStatus = 'pending' | 'running' | 'done' | 'error' | string;

export type Task = {
  id: string;
  title: string;
  desc: string;
  status: TaskStatus;
  result?: string;
  linkedCount?: number;
  linkedMembers?: LinkedMember[];
  onDesktop?: boolean;
  loaded?: boolean;
  running?: boolean;
  canvasPos?: [number, number] | null;
};

export type Snapshot = {
  helpers: Helper[];
  tasks: Task[];
};

export type Selection =
  | { type: 'helper'; id: string }
  | { type: 'task'; id: string }
  | null;
