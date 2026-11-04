---
layout: home

hero:
  name: PersonAI
  text: 本地优先的桌面 AI 助手
  tagline: 开发文档 —— 主模块（Python + PySide6）与 harness 模块（Rust 插件宿主）
  actions:
    - theme: brand
      text: 代码结构与开发入口
      link: /project-structure
    - theme: alt
      text: harness 服务接口
      link: /service-api

features:
  - title: 主模块
    details: PySide6 桌宠、会话与任务引擎、长期记忆、工具与插件、本机 Agent API、Web 管理后台。源码在仓库根（main.py + personai/ + ui/）。
  - title: harness 模块
    details: Rust 原生动态库插件宿主：跨 dylib 契约（v2）、服务注册表（接口即 key）、零分配元数据投影。与主模块互不导入源码。
  - title: 文档即代码
    details: 接口参考由 rustdoc 生成、示例可执行可测（cargo test 覆盖 doctest）；概念与规则写在 Markdown 里，由本站在浏览器中呈现。
---

## 怎么用这套文档

| 你想知道 | 看哪里 |
| --- | --- |
| 代码放哪、模块怎么分、怎么跑起来 | [代码结构与开发入口](/project-structure) |
| harness 插件的契约、生命周期、ABI 版本 | [harness 模块](/harness) |
| 怎么写一个服务接口、怎么注册与取用 | [服务接口参考](/service-api) |
| 对话循环（turn / step）怎么设计、TUI 界面怎么落地 | [对话循环与 TUI 代理](/harness-agent-loop) |
| 文件读写与命令执行怎么收口到沙箱、Linux/Windows 怎么适配 | [沙箱系统](/sandbox) |
| 本地决策模型怎么接、上下文能到多大 | [本地决策模型（Laya）](/laya-decision-model) |
| 逐项签名、参数与可运行示例 | 仓库里执行 `cargo doc --manifest-path anon_harness/Cargo.toml --open`（rustdoc） |
| 主模块各项能力怎么配 | 左侧「主模块：能力与配置」 |
| 下一步做什么 | [路线图](/roadmap) |

## 本地预览

```bash
cd docs
npm install        # 首次
npm run dev        # http://localhost:5173
npm run build      # 产物在 docs/.vitepress/dist
```

> 接口文档不在本站手写：签名与示例由源码里的 rustdoc 承载（`cargo doc`），
> 本站只放概念、规则、排查与教程 —— 避免手写 API 文档随代码演进腐烂。
