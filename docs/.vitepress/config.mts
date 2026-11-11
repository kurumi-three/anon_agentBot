import { defineConfig } from 'vitepress'

// 站点根就是 `docs/`：仓库里的 Markdown 同时是「源码」和「站点页面」，
// 不需要搬文件。接口参考另有 rustdoc（`cargo doc`），这里放概念、规则与指南。
export default defineConfig({
  lang: 'zh-CN',
  title: 'PersonAI',
  description: '本地优先的桌面 AI 助手 —— 开发文档',
  // 本地验证报告不入库；排除后本机与全新克隆构建出同一份站点。
  srcExclude: ['node_modules/**', 'reviews/**', '*-report.md'],
  themeConfig: {
    nav: [
      { text: '总览', link: '/project-structure' },
      { text: '开发规范', link: '/development-standards' },
      { text: 'harness 模块', link: '/harness' },
      { text: '服务接口', link: '/service-api' }
    ],
    sidebar: [
      {
        text: '总览',
        items: [
          { text: '首页', link: '/' },
          { text: '代码结构与开发入口', link: '/project-structure' },
          { text: '开发与协作规范', link: '/development-standards' },
          { text: 'Python 环境与 uv', link: '/python-environment' },
          { text: '路线图', link: '/roadmap' },
          { text: '站点规则', link: '/site-rules' }
        ]
      },
      {
        text: 'harness 模块（Rust）',
        items: [
          { text: '模块总览与契约', link: '/harness' },
          { text: '对话循环与 TUI 代理（设计定稿）', link: '/harness-agent-loop' },
          { text: '服务接口参考', link: '/service-api' },
          { text: '上游生态调研', link: '/harness-library-survey' }
        ]
      },
      {
        text: '主模块：能力与配置',
        items: [
          { text: 'Web 管理后台', link: '/admin-web' },
          { text: '本地插件', link: '/plugins' },
          { text: '命令型 MCP 插件', link: '/command-plugins' },
          { text: 'QQ 私聊与群聊', link: '/qq-channel' },
          { text: '模型协议', link: '/model-protocols' },
          { text: '语音、唤醒与朗读', link: '/speech-wake-optimization' },
          { text: '长期记忆', link: '/long-term-memory' },
          { text: '对话习惯', link: '/conversation-habits' },
          { text: '任务执行', link: '/task-execution' },
          { text: '交付清单', link: '/delivery-manifests' },
          { text: '学习进度', link: '/learning-progress' },
          { text: '学习测评', link: '/learning-assessments' },
          { text: '学习技能工作流', link: '/learning-skill-workflow' },
          { text: '桌宠空间布局', link: '/space-ui-layout' },
          { text: '用量统计', link: '/usage-stats' },
          { text: '用量与缓存', link: '/usage-and-cache' },
          { text: '备份与恢复', link: '/backup-and-recovery' },
          { text: '性能与诊断', link: '/performance-and-diagnostics' },
          { text: '提示注入防护', link: '/prompt-injection-defense' },
          { text: '工具选择与本地模型', link: '/triage' }
        ]
      },
      {
        text: '架构',
        items: [
          { text: 'Agent 任务体系', link: '/agent-harness-architecture' },
          { text: '架构对照与演进', link: '/architecture-reference' },
          { text: '后续架构实施档案', link: '/architecture-next-steps' },
          { text: '单轮控制器职责划分', link: '/turn-controller-responsibilities' },
          { text: '架构决策记录', link: '/decisions/' },
          { text: '内置服务插件', link: '/service-plugins' },
          { text: '会话路由', link: '/conversation-routing' }
        ]
      }
    ],
    search: { provider: 'local' },
    outline: { level: [2, 3], label: '本页目录' },
    docFooter: { prev: '上一篇', next: '下一篇' },
    lastUpdated: { text: '最后更新' },
    returnToTopLabel: '回到顶部',
    sidebarMenuLabel: '目录',
    darkModeSwitchLabel: '主题',
    lightModeSwitchTitle: '切换到浅色',
    darkModeSwitchTitle: '切换到深色'
  }
})
