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
- **看见并听见你**:可选屏幕感知让桌宠理解当前画面；聊天框麦克风录音后
  默认由本地 sherpa-onnx 中文模型识别，说完停顿后自动发送；也可切换到
  OpenAI 兼容语音转写接口。常驻监听默认识别到说话就直接发送，也可在设置中
  开启“小喵/悠小喵”唤醒词过滤。
  回复仍支持 TTS 与 Live2D 口型，朗读期间会自动暂停监听避免回声循环。
- **反作弊防护**:命中内核级反作弊游戏时自动隐藏所有桌宠并暂停截图,解除后恢复。
- **长期记忆**:对话中自动抽取用户事实,`.personai/long-term.json`。
- **知识库与角色**:`knowledge/` 存用户知识(对话时按关键词命中注入提示词),
  `roles/` 定义角色提示词,`.personai/packs/` 挂载领域 Pack(示例:unity-dev、writing-assistant)。
  长期记忆中的「项目上下文」按当前活跃工作区隔离,切换项目不会串味。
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

依赖分层见 `requirements.txt` 内注释:PySide6 与 httpx、watchdog 为硬依赖;
Live2D / 屏幕感知 / 反作弊 / TTS(edge-tts) 为可选能力,缺失时自动降级。
**桌宠房间**依赖 `PySide6.QtWebEngineWidgets`(QWebEngineView 加载 `ui/` Phaser
画布);官方完整 `PySide6` wheel 通常已含 WebEngine。若 `import` 失败,请安装
与 PySide6 版本对齐的 `PySide6-Addons`,或重装完整 PySide6。前端开发:

```powershell
cd ui
npm install
npm run build   # 产出 ui/dist,主程序自动加载
# 开发热更: npm run dev 后设 PERSONAI_TASK_CANVAS_URL=http://127.0.0.1:5173
```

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

设置中心 → **数据**：可查看目录路径/体积、在资源管理器打开、导出 zip 备份、
清空运行时数据(默认保留 packs 与 API/应用配置及本地下载模型)。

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
