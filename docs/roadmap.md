# PersonAI 路线图

> 活跃路线图。旧记忆中引用的 `product-gap-roadmap.md` 从未入库，本文件取代它。
> 依据：2026-08-10 全维度审计 + 2026-08-18 复盘。已完成项随提交历史滚动归档。

## 当前阶段

工程 alpha → 可分发 beta。核心功能面（对话/语音/记忆/工具/桌宠空间/主动性）已可用，
分发与首跑链路刚起步（PyInstaller spec 与首跑向导已入库，未出过正式包）。

## P0 — 分发闭环

- [ ] 用 packaging/personai.spec 出第一个可安装包，真机冒烟（干净 Windows 无 Python 环境）
- [ ] ui/dist 打进包（gitignore 导致 clone 用户必缺前端）
- [ ] 语音本地模型下载器（文档承诺「首次启用自动下载」，实际缺模型直接报错）
- [ ] 更新机制（哪怕只是启动时提示新版本）

## P1 — 稳定性与一致性

- [x] runtime 统一：chat_panel 与 chat_api 共用工具环编排（2026-08-18）
- [x] 记忆护栏：knowledgeBase 容量上限 + 会话保留策略（2026-08-18）
- [x] 首跑报错中文化 + 首跑向导（2026-08-18）
- [ ] 安全审计补全（提示注入→工具链、语音确认口令面、selfedit 沙箱、agent_api 鉴权）
- [ ] atomic_write_json 补 fsync 与 replace 重试（OneDrive/杀软场景）
- [ ] 统一 JSON schema 版本号与迁移表（旧版本打开新数据会静默洗掉新字段）
- [ ] 备份「恢复」入口（现在只能导出 zip，不能导入）

## P2 — 体验与观感

- [ ] 流式回复合帧（消 O(n²) setText，出字时不再与 Live2D 争主线程）
- [ ] PetSprite 帧不变不重绘 + 隐藏停表（默认立绘用户 ~80% 重绘是浪费）
- [ ] Live2D 每帧 GPU 回读复用缓冲
- [ ] 设置入口多点化（桌宠右键/聊天面板；现在只有托盘，Win11 会折叠）
- [ ] KWS 阈值、反作弊自动隐藏等 JSON-only 配置迁入设置页
- [ ] 巨型文件拆分（agent_host 1797 行 / settings_dialog / chat_panel 语音状态机独立成类）

## 长期

- [ ] 跨平台逐功能标注与验证（反作弊/游戏识别/UI 自动化目前 Windows-only 且静默降级）
- [ ] Packs 生态：领域包的安装/分享/更新
- [ ] 多模型协作策略（不同任务自动选模型）
