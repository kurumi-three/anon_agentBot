# PersonAI Electron 薄壳（同源工作台 + WebGL Live2D 悬浮桌宠）

不修改现有 PySide6 桌面端，也不引入 Next.js；只用极薄的 Electron 进程承担桌面外壳，直接复用仓库现有的 **无头 Python FastAPI 后端（`main.py web`）** 与 **React 18 多入口前端（`ui/dist`：`/app/`、`/admin/`、`/pet/`）**。

## 已落地能力
1. **模型库直通同源 `/pet/`**：
   - Electron 桌宠窗直接加载同源 `http://127.0.0.1:<port>/pet/#token=...`，由主进程仅为本机 `/api/v1/admin/appearance/live2d/assets/*` 补 Bearer 鉴权头；
   - 后端仅放行当前选中模型 `.model3.json` 及其 `FileReferences` 声明文件，支持选中、切换、清除、停用渲染即时热更新，无模型时自动回退占位外观。
2. **低开销像素级鼠标穿透 + 跨屏位置/缩放记忆**：
   - 使用 `64×72` 限频更新的离屏透明度遮罩做纯 CPU `O(1)` 命中判定（零 `mousemove` 同步 `readPixels`），头发与手臂间透明空隙可直接点穿到桌面；
   - 区分单击（展开快捷聊天）与拖动（移动桌宠），窗口坐标与缩放持久化至 `.personai/electron-window-state.json`，跨 100% / 150% 缩放屏或拔掉外接屏时自动夹回可见屏幕。
3. **快捷聊天、WebSocket 联动与口型同步**：
   - 单击桌宠展开支持中文输入法的快捷聊天框，点「在工作台继续」直接跳到同一会话继续聊；
   - 复用 `/api/v1/events`：思考/工具执行走轻动作与状态标，审批等待与服务异常弹可点击处理气泡；口型通过 Web Audio 实际播放振幅驱动 `ParamMouthOpenY`，停播即释放嘴部参数。

## 启动方式

```powershell
# 1. 准备本地离线 Cubism Core（写入 build/vendor/，不进入 Git 源码）
uv run --locked python tools/fetch_live2d_cubism_core.py

# 2. 构建多入口 React 前端（/app/、/admin/、/pet/）
npm --prefix ui run build

# 3. 安装并启动 Electron 薄壳
npm --prefix desktop-electron install
npm --prefix desktop-electron start
```
