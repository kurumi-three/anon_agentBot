/**
 * Readable text for the core's own service state and error codes. A plugin's
 * codes (e.g. QQ's connection errors) come with its admin page (decision 0017)
 * and are passed in as ``own``.
 */

const STATES: Record<string, string> = {
  disabled: '未启用', starting: '启动中', connecting: '连接中', connected: '已连接', reconnecting: '重连中',
  stopping: '停止中', stopped: '已停止', running: '运行中', failed: '已停止，需要处理', registered: '待启动',
};

const ERRORS: Record<string, string> = {
  missing_dependency: '缺少所需依赖',
  invalid_config: '配置不完整或无效',
  connection_failed: '连接失败',
  authentication_failed: '身份验证失败',
  disconnected: '连接已断开',
  not_installed: '插件未随本程序安装。',
  status_unavailable: '插件状态读取失败，请查看日志。',
  memory_lifecycle: '记忆服务启停异常，召回和后台学习暂不可用。请查看日志，重启应用可重试。',
};

export function serviceStateText(state?: string | null): string {
  return (state && STATES[state]) || state || '';
}

const own = (table: Record<string, string>, code: string) =>
  Object.prototype.hasOwnProperty.call(table, code) ? table[code] : '';

export function serviceErrorText(code?: string | null, plugin: Record<string, string> = {}): string {
  return (code && (own(plugin, code) || own(ERRORS, code))) || code || '';
}

export function serviceStatusText(status: { state?: string | null; error?: string | null }, plugin: Record<string, string> = {}): string {
  return [serviceStateText(status.state), serviceErrorText(status.error, plugin)].filter(Boolean).join('：');
}
