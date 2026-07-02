# PersonAI Assistant

本地优先的桌面 AI 助手,以桌宠形态常驻桌面。通用底座 + Packs 扩展:核心只做
模型接入、上下文感知、记忆、多角色协作,领域能力(如 Unity 开发、写作)通过
Pack 挂载,不硬编码进核心。

Python + PySide6 实现,Windows 优先、跨平台可移植。前身是 Electron/Next.js
原型(同构 `.personai/` 数据目录,迁移无成本)。

## 功能

- **桌宠**:Live2D 模型渲染(可选,需 GPU;未配置或初始化失败自动回退立绘),
  托盘常驻,关窗不退出。
- **双模式**:伴侣模式(单桌宠陪伴)/ 工作模式(桌面多桌宠 + 连线讨论),
  两种模式可分别配置模型 provider。
- **上下文感知**(注入对话提示词):
  - 代码监听:watchdog 监听活跃项目文件改动 → `.personai/code-context.json`;
  - 屏幕感知:定时截图 + vision 模型生成画面摘要 → `.personai/vision-context.json`
    (默认关闭,「模型设置 → 屏幕感知」开启);
  - 活跃窗口 / 游戏识别。
- **反作弊防护**:命中内核级反作弊游戏时自动隐藏所有桌宠并暂停截图,解除后恢复。
- **长期记忆**:对话中自动抽取用户事实,`.personai/long-term.json`。
- **知识库与角色**:`knowledge/` 存用户知识,`roles/` 定义角色提示词,
  `.personai/packs/` 挂载领域 Pack(示例:unity-dev、writing-assistant)。
- **Provider 无关**:任意 OpenAI 兼容 `/v1` 接口,多 provider 配置,UI 内切换。

## 快速开始

需要 Python 3.10+(开发环境 3.13)。

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

启动后从系统托盘操作:模型设置(配置 API 地址与密钥)、项目(选择要监听的
代码目录)、进入工作模式等。

依赖分层见 `requirements.txt` 内注释:PySide6 与 httpx、watchdog 为硬依赖,
Live2D / 屏幕感知 / 反作弊为可选能力,缺失时自动降级。

## 数据目录

所有运行时数据存 `<项目根>/.personai/`(可用环境变量 `PERSONAI_DATA_DIR`
覆盖,打包后由入口注入):

| 文件 | 内容 |
| --- | --- |
| `model-providers.json` | provider 列表(经设置界面维护,**含明文 API key**) |
| `app-config.json` / `mode-state.json` | 应用与模式选择 |
| `sidecar-config.json` | 感知模块配置(屏幕感知开关、间隔等) |
| `code-context.json` / `vision-context.json` | 感知快照(消费端按新鲜度门读取) |
| `packs/` | 领域 Pack |
| `logs/personai.log` | 文件日志(DEBUG,轮转 1MB×3;控制台仅 INFO) |

## 目录结构

```
main.py                 入口
personai/               主包
  app.py                组装根:桌宠窗口、托盘、各服务接线
  services/             进程内后台服务(code/vision/env watcher)
  provider_client.py    OpenAI 兼容聊天补全客户端
  memory.py             长期记忆(抽取、合并、原子写)
  pack_loader.py        Pack 发现与启停
  discussion_*.py       工作模式多桌宠讨论
  test_*.py             单元测试(与被测模块同目录)
sidecar/                感知模块(被 services/ 进程内导入;
                        也可独立调试:python -m sidecar.vision_watcher)
roles/                  角色定义(json + prompt.md)
knowledge/              用户知识库
tools/                  开发辅助脚本
```

## 测试

标准库 unittest,无额外依赖:

```powershell
venv\Scripts\python -m unittest discover -s . -p "test_*.py"
```
