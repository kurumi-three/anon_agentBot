export type ConfirmationBlock =
  | { kind: 'prose'; text: string }
  | { kind: 'code'; label: string; lines: string[] }
  | { kind: 'meta'; lines: string[] }
  | { kind: 'note'; text: string };

export type ErrorAttemptEntry = {
  source: string;
  detail: string;
};

export type ParsedRawError = {
  intro: string;
  entries: ErrorAttemptEntry[];
  raw: string;
};

const COMMAND_HEADER_RE = /^(命令|执行命令|脚本)[：:]\s*(.*)$/;
const META_PREFIX_RE = /^(工作目录|目录|Shell|目标|路径|文件|范围|来源|原因|工作区|权限|模式)[：:]/;
const NOTE_PREFIX_RE = /^(去向|注意|提示|说明|影响|风险提示)[：:]/;

/**
 * Parse multi-line tool confirmation messages into structured visual blocks
 * without dropping or mutating any non-empty source line.
 */
export function parseConfirmationMessage(message: string): ConfirmationBlock[] {
  const rawLines = String(message || '').split(/\r?\n/);
  const blocks: ConfirmationBlock[] = [];
  let i = 0;

  while (i < rawLines.length) {
    const line = rawLines[i];
    const trimmed = line.trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    const cmdMatch = COMMAND_HEADER_RE.exec(trimmed);
    if (cmdMatch) {
      const colonIdx = trimmed.search(/[：:]/);
      const label = trimmed.slice(0, colonIdx + 1);
      const inlineRest = cmdMatch[2].trim();
      const codeLines: string[] = [];
      if (inlineRest) codeLines.push(inlineRest);
      i += 1;
      while (i < rawLines.length) {
        const next = rawLines[i];
        const nextTrimmed = next.trim();
        if (!nextTrimmed) {
          i += 1;
          break;
        }
        if (META_PREFIX_RE.test(nextTrimmed) || NOTE_PREFIX_RE.test(nextTrimmed) || COMMAND_HEADER_RE.test(nextTrimmed)) {
          break;
        }
        codeLines.push(next);
        i += 1;
      }
      if (codeLines.length > 0) {
        blocks.push({ kind: 'code', label, lines: codeLines });
      } else {
        blocks.push({ kind: 'prose', text: line });
      }
      continue;
    }

    if (NOTE_PREFIX_RE.test(trimmed)) {
      blocks.push({ kind: 'note', text: line });
      i += 1;
      continue;
    }

    if (META_PREFIX_RE.test(trimmed)) {
      const metaLines: string[] = [line];
      i += 1;
      while (i < rawLines.length) {
        const next = rawLines[i];
        const nextTrimmed = next.trim();
        if (!nextTrimmed || !META_PREFIX_RE.test(nextTrimmed)) break;
        metaLines.push(next);
        i += 1;
      }
      blocks.push({ kind: 'meta', lines: metaLines });
      continue;
    }

    blocks.push({ kind: 'prose', text: line });
    i += 1;
  }

  return blocks;
}

const FALLBACK_HEAD_RE = /^([^：:\n]{2,48}[：:])\s*(.+)$/s;
const PROVIDER_ENTRY_RE = /(?:^|[；;]\s*)([^；;：\n]{1,40}\s*\/\s*[^；;：\n:]{1,64}):\s*/g;

/**
 * Extract structured `provider / model: reason` rows from multi-model fallback
 * error strings while keeping the exact raw text available for copying.
 */
export function parseRawError(raw: string): ParsedRawError {
  const text = String(raw || '').trim();
  if (!text) return { intro: '', entries: [], raw: '' };

  let intro = '';
  let body = text;
  const headMatch = FALLBACK_HEAD_RE.exec(text);
  if (headMatch && !headMatch[1].includes('/')) {
    intro = headMatch[1].replace(/[：:]$/, '').trim();
    body = headMatch[2].trim();
  }

  const matches = [...body.matchAll(PROVIDER_ENTRY_RE)];
  if (matches.length === 0) {
    return { intro: '', entries: [], raw: text };
  }

  const entries: ErrorAttemptEntry[] = [];
  for (let idx = 0; idx < matches.length; idx += 1) {
    const current = matches[idx];
    const source = current[1].trim();
    const detailStart = (current.index ?? 0) + current[0].length;
    const detailEnd = idx + 1 < matches.length ? (matches[idx + 1].index ?? body.length) : body.length;
    const detail = body.slice(detailStart, detailEnd).replace(/^[；;\s]+|[；;\s]+$/g, '').trim();
    if (source && detail) {
      entries.push({ source, detail });
    }
  }

  if (entries.length === 0) {
    return { intro: '', entries: [], raw: text };
  }

  return { intro, entries, raw: text };
}

export type RecoveryActionKind = 'models' | 'workspace' | 'plugins';

export type RecoveryAction = {
  kind: RecoveryActionKind;
  label: string;
};

/**
 * Infer a direct one-click settings recovery target for common failure messages.
 */
export function inferRecoveryAction(text: string, raw?: string): RecoveryAction | null {
  const combined = `${text || ''}\n${raw || ''}`;
  if (!combined.trim()) return null;
  if (/(还没有可用的模型配置|模型设置|模型接口鉴权失败|API Key|api[_ -]?key|401|403|unauthorized|forbidden|未配置默认模型|默认模型和备用模型都没能回答|未找到可用模型)/i.test(combined)) {
    return { kind: 'models', label: '打开模型设置' };
  }
  if (/(没有固定工作区|工作区已变化|工作区不存在|文件工具已关闭|workspaceRoot|cannot resolve path|PathSandboxError|不在.*工作区)/i.test(combined)) {
    return { kind: 'workspace', label: '查看执行与工作区' };
  }
  if (/(插件未启用|插件已停用|插件离线|plugin.*disabled)/i.test(combined)) {
    return { kind: 'plugins', label: '打开插件设置' };
  }
  return null;
}
