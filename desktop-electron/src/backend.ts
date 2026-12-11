import { ChildProcess, spawn, spawnSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as http from 'node:http';
import * as net from 'node:net';
import * as path from 'node:path';

export type BackendState = 'stopped' | 'starting' | 'running' | 'crashed';

export type BackendEndpoints = {
  port: number;
  baseUrl: string;
  workbenchUrl: string;
  adminUrl: string;
  petUrl: string;
  token: string;
};

export type BackendSnapshot = {
  state: BackendState;
  port: number | null;
  pid: number | null;
  restartCount: number;
  lastError: string | null;
  recentLogs: string[];
};

const WORKBENCH_LINE_RE = /personai web:\s*(https?:\/\/127\.0\.0\.1:(\d+)\/app\/#token=([^\s]+))/i;
const TOKEN_FRAGMENT_RE = /(#token=|Bearer\s+)([^\s&"']+)/gi;

export function redactLogLine(line: string): string {
  return String(line || '').replace(TOKEN_FRAGMENT_RE, '$1[REDACTED]');
}

export function parseWorkbenchUrl(line: string): BackendEndpoints | null {
  const match = WORKBENCH_LINE_RE.exec(String(line || ''));
  if (!match) return null;
  const workbenchUrl = match[1];
  const port = Number(match[2]);
  const rawToken = match[3];
  let token = rawToken;
  try {
    token = decodeURIComponent(rawToken);
  } catch {
    token = rawToken;
  }
  const baseUrl = `http://127.0.0.1:${port}`;
  const encoded = encodeURIComponent(token);
  const adminUrl = `${baseUrl}/admin/#token=${encoded}`;
  const petUrl = `${baseUrl}/pet/#token=${encoded}`;
  return { port, baseUrl, workbenchUrl, adminUrl, petUrl, token };
}

export function resolvePythonExecutable(repoRoot: string, env: NodeJS.ProcessEnv = process.env): string {
  const override = (env.PERSONAI_PYTHON || '').trim();
  if (override) return override;

  const candidates = process.platform === 'win32'
    ? [
        path.join(repoRoot, '.venv', 'Scripts', 'python.exe'),
        path.join(repoRoot, 'venv', 'Scripts', 'python.exe'),
      ]
    : [
        path.join(repoRoot, '.venv', 'bin', 'python'),
        path.join(repoRoot, 'venv', 'bin', 'python'),
      ];

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}

function tryBindPort(port: number): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => {
      const addr = server.address();
      server.close(() => {
        if (addr && typeof addr === 'object' && addr.port > 0) {
          resolve(addr.port);
        } else {
          reject(new Error('Failed to bind local loopback port'));
        }
      });
    });
  });
}

export async function findFreePort(preferred = 8765): Promise<number> {
  if (preferred > 0) {
    try {
      return await tryBindPort(preferred);
    } catch {
      // Fall back to OS-assigned ephemeral port if preferred port is busy.
    }
  }
  return tryBindPort(0);
}

export function checkHealth(baseUrl: string, timeoutMs = 1500): Promise<boolean> {
  return new Promise((resolve) => {
    const req = http.get(`${baseUrl}/api/v1/health`, { timeout: timeoutMs }, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

function readTokenFile(repoRoot: string, env: NodeJS.ProcessEnv): string {
  const dataDir = (env.PERSONAI_DATA_DIR || '').trim() || path.join(repoRoot, '.personai');
  const tokenPath = path.join(dataDir, 'agent-api-token');
  try {
    const token = fs.readFileSync(tokenPath, 'utf-8').trim();
    return token.length >= 16 ? token : '';
  } catch {
    return '';
  }
}

export type SupervisorOptions = {
  repoRoot: string;
  preferredPort?: number;
  startupTimeoutMs?: number;
  env?: NodeJS.ProcessEnv;
  onLog?: (line: string) => void;
  onStateChange?: (snapshot: BackendSnapshot) => void;
  onUnexpectedExit?: (code: number | null, signal: NodeJS.Signals | null) => void;
};

export class PythonBackendSupervisor {
  private readonly repoRoot: string;
  private readonly preferredPort: number;
  private readonly startupTimeoutMs: number;
  private readonly baseEnv: NodeJS.ProcessEnv;
  private readonly onLog?: (line: string) => void;
  private readonly onStateChange?: (snapshot: BackendSnapshot) => void;
  private readonly onUnexpectedExit?: (code: number | null, signal: NodeJS.Signals | null) => void;

  private proc: ChildProcess | null = null;
  private state: BackendState = 'stopped';
  private endpoints: BackendEndpoints | null = null;
  private restartCount = 0;
  private lastError: string | null = null;
  private stopping = false;
  private readonly recentLogs: string[] = [];

  constructor(options: SupervisorOptions) {
    this.repoRoot = options.repoRoot;
    this.preferredPort = options.preferredPort ?? 8765;
    this.startupTimeoutMs = options.startupTimeoutMs ?? 30_000;
    this.baseEnv = options.env ?? process.env;
    this.onLog = options.onLog;
    this.onStateChange = options.onStateChange;
    this.onUnexpectedExit = options.onUnexpectedExit;
  }

  getEndpoints(): BackendEndpoints | null {
    return this.endpoints;
  }

  snapshot(): BackendSnapshot {
    return {
      state: this.state,
      port: this.endpoints?.port ?? null,
      pid: this.proc?.pid ?? null,
      restartCount: this.restartCount,
      lastError: this.lastError,
      recentLogs: [...this.recentLogs],
    };
  }

  private pushLog(raw: string): void {
    for (const part of String(raw).split(/\r?\n/)) {
      const trimmed = part.trimEnd();
      if (!trimmed) continue;
      const safe = redactLogLine(trimmed);
      this.recentLogs.push(safe);
      if (this.recentLogs.length > 120) this.recentLogs.shift();
      this.onLog?.(safe);
    }
  }

  private setState(next: BackendState, error: string | null = null): void {
    this.state = next;
    this.lastError = error;
    this.onStateChange?.(this.snapshot());
  }

  async start(): Promise<BackendEndpoints> {
    if (this.proc && this.state === 'running' && this.endpoints) {
      return this.endpoints;
    }

    this.stopping = false;
    this.endpoints = null;
    this.setState('starting', null);

    const pythonExe = resolvePythonExecutable(this.repoRoot, this.baseEnv);
    const mainScript = path.join(this.repoRoot, 'main.py');
    if (!fs.existsSync(mainScript)) {
      const msg = `找不到后端入口文件: ${mainScript}`;
      this.setState('crashed', msg);
      throw new Error(msg);
    }

    const port = await findFreePort(this.preferredPort);
    const baseUrl = `http://127.0.0.1:${port}`;
    this.pushLog(`[electron] 启动无头后端: ${pythonExe} main.py web --host 127.0.0.1 --port ${port} --no-open`);

    const childEnv: NodeJS.ProcessEnv = {
      ...this.baseEnv,
      PYTHONUTF8: '1',
      PYTHONUNBUFFERED: '1',
    };

    const child = spawn(
      pythonExe,
      [mainScript, 'web', '--host', '127.0.0.1', '--port', String(port), '--no-open'],
      {
        cwd: this.repoRoot,
        env: childEnv,
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      },
    );
    this.proc = child;

    const runtime: {
      parsedFromStdout: BackendEndpoints | null;
      exitedEarly: { code: number | null; signal: NodeJS.Signals | null } | null;
      spawnError: Error | null;
    } = {
      parsedFromStdout: null,
      exitedEarly: null,
      spawnError: null,
    };

    child.stdout?.on('data', (chunk: Buffer) => {
      const text = chunk.toString('utf-8');
      for (const line of text.split(/\r?\n/)) {
        const parsed = parseWorkbenchUrl(line);
        if (parsed) runtime.parsedFromStdout = parsed;
      }
      this.pushLog(text);
    });

    child.stderr?.on('data', (chunk: Buffer) => {
      this.pushLog(chunk.toString('utf-8'));
    });

    child.once('error', (err) => {
      runtime.spawnError = err;
      this.pushLog(`[electron] 后端进程拉起失败: ${err.message}`);
    });

    child.once('exit', (code, signal) => {
      const wasRunning = this.state === 'running';
      runtime.exitedEarly = { code, signal };
      if (this.proc === child) this.proc = null;
      this.pushLog(`[electron] 后端进程已退出 (code=${code}, signal=${signal})`);
      if (!this.stopping) {
        this.setState('crashed', `Python 后端意外退出 (code=${code ?? 'null'})`);
        if (wasRunning) {
          this.onUnexpectedExit?.(code, signal);
        }
      }
    });

    const deadline = Date.now() + this.startupTimeoutMs;
    while (Date.now() < deadline) {
      if (runtime.spawnError) {
        const msg = `无法启动 Python (${pythonExe}): ${runtime.spawnError.message}`;
        this.setState('crashed', msg);
        throw new Error(msg);
      }
      if (runtime.exitedEarly) {
        const tail = this.recentLogs.slice(-6).join('\n');
        const msg = `Python 无头后端启动失败 (exit=${runtime.exitedEarly.code})${tail ? `\n${tail}` : ''}`;
        this.setState('crashed', msg);
        throw new Error(msg);
      }

      const healthy = await checkHealth(baseUrl, 1000);
      if (healthy) {
        if (runtime.parsedFromStdout) {
          this.endpoints = runtime.parsedFromStdout;
        } else {
          const token = (childEnv.PERSONAI_AGENT_API_TOKEN || '').trim() || readTokenFile(this.repoRoot, childEnv);
          const encoded = encodeURIComponent(token);
          this.endpoints = {
            port,
            baseUrl,
            token,
            workbenchUrl: token ? `${baseUrl}/app/#token=${encoded}` : `${baseUrl}/app/`,
            adminUrl: token ? `${baseUrl}/admin/#token=${encoded}` : `${baseUrl}/admin/`,
            petUrl: token ? `${baseUrl}/pet/#token=${encoded}` : `${baseUrl}/pet/`,
          };
        }
        this.setState('running', null);
        return this.endpoints;
      }

      await new Promise((resolve) => setTimeout(resolve, 250));
    }

    await this.stop();
    const msg = `等待 Python 无头后端就绪超时 (${Math.round(this.startupTimeoutMs / 1000)}s)`;
    this.setState('crashed', msg);
    throw new Error(msg);
  }

  async restart(): Promise<BackendEndpoints> {
    await this.stop();
    this.restartCount += 1;
    return this.start();
  }

  async stop(): Promise<void> {
    this.stopping = true;
    const child = this.proc;
    this.proc = null;
    this.endpoints = null;

    if (!child || child.exitCode !== null) {
      this.setState('stopped', null);
      return;
    }

    const pid = child.pid;
    await new Promise<void>((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        resolve();
      };

      child.once('exit', finish);
      try {
        child.kill('SIGTERM');
      } catch {
        // Ignore if already exiting.
      }

      setTimeout(() => {
        if (done) return;
        if (process.platform === 'win32' && pid) {
          try {
            spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
              windowsHide: true,
              stdio: 'ignore',
              timeout: 4000,
            });
          } catch {
            // Fallback below.
          }
        }
        try {
          child.kill('SIGKILL');
        } catch {
          // Already terminated.
        }
        finish();
      }, 3000);
    });

    this.setState('stopped', null);
  }
}
