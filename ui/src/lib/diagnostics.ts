import type { ToolExecution } from '../types';

export type TurnDiagnostics = {
  schemaVersion: number;
  sessionId: string;
  turnId: string;
  status: string;
  collectedAt: string;
  startedAt: string | null;
  completedAt: string | null;
  durationMs: number | null;
  firstOutputMs: number | null;
  modelSteps: number;
  hasTiming: boolean;
  phases: Record<string, { durationMs: number; completed: number; unfinished: number }>;
  tools: Array<{ name: string; status: ToolExecution['status']; calls: number; durationMs: number; unknownDurations: number }>;
  timingSemantics: string;
};

export type DiagnosticsExport = { ok: boolean; cancelled?: boolean; error?: string };

export function downloadDiagnostics(data: TurnDiagnostics): DiagnosticsExport {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `personai-diagnostics-${data.turnId.replace(/[^a-zA-Z0-9_-]/g, '')}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return { ok: true };
}
