/** Readable text for fixed service state and error codes reported by the backend. */

const STATES: Record<string, string> = {
  disabled: '未启用', starting: '启动中', connecting: '连接中', connected: '已连接', reconnecting: '重连中',
  stopping: '停止中', stopped: '已停止', running: '运行中', failed: '已停止，需要处理',
};

const ERRORS: Record<string, string> = {
  missing_dependency: '缺少所需依赖',
  invalid_config: '配置不完整或无效',
  connection_failed: '连接失败',
  authentication_failed: '身份验证失败',
  disconnected: '连接已断开',
  unreachable: '连不上 QQ 接入端：请确认 NapCat 或 LLOneBot 已启动，且地址和端口与接入端一致。会自动重试。',
  connection_lost: '与 QQ 接入端的连接中断，正在自动重连。',
  authentication: 'Access Token 与接入端不一致，连接被拒绝。',
  redirect_refused: '接入端返回了重定向，为保护口令已拒绝连接。',
  bot_mismatch: '接入端登录的账号与“机器人 QQ 号”不一致。',
  configuration_or_storage: 'QQ 配置无效，或渠道数据库无法打开。',
  reply_backlog: '待发送的回复积压过多，暂停接收新消息。',
  storage_error: '渠道数据库读写失败，请查看日志。',
  delivery_unconfirmed: '有消息发出后没有收到回执，未自动重发。',
  stop_timeout: '旧连接仍在退出，暂不启动新连接。',
  plugin_lifecycle: 'QQ 插件启停异常，请查看日志。',
  not_installed: '插件未随本程序安装。',
  memory_lifecycle: '记忆服务启停异常，召回和后台学习暂不可用。请查看日志，重启应用可重试。',
};

export function serviceStateText(state?: string | null): string {
  return (state && STATES[state]) || state || '';
}

export function serviceErrorText(code?: string | null): string {
  return (code && ERRORS[code]) || code || '';
}

export function serviceStatusText(status: { state?: string | null; error?: string | null }): string {
  return [serviceStateText(status.state), serviceErrorText(status.error)].filter(Boolean).join('：');
}
