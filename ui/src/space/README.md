# 桌宠空间模块

`App` 组装页面上下文，`space/` 管理工作区连接、会话同步、任务动作和页面注册。
新增前端页面通过注册表接入侧栏、顶栏与主体，不需要给 `App` 增加页面渲染分支。
这套接口目前由前端模块调用；Python 插件安装器不会自动加载或卸载前端页面。

## 选择修改位置

| 文件 | 职责 | 生命周期与边界 |
| --- | --- | --- |
| `../App.tsx` | 选择会话、组装上下文、连接页面与面板动作 | 每个工作区拥有一个稳定的注册表；允许用 `registry` 属性注入 |
| `registry.ts`、`use-pages.ts` | 页面与设置分区注册、订阅、导航回退 | 不保存业务数据；注册和卸载会通知 React 更新 |
| `builtin.tsx`、`pages.ts` | 注册内置页面与设置落点、维护内置文案 | `SpacePagesContext` 定义页面可以读取的数据与动作 |
| `use-connection.ts` | 连接桥接、订阅快照、同步主题 | 卸载时取消快照订阅；连接后的事件快照优先于迟到的初始快照 |
| `use-runtime-events.ts` | 运行事件的临时展示状态和操作提示 | 取消事件订阅；持久会话详情仍是真实记录来源 |
| `use-session-detail.ts` | 当前会话详情、增量消息、结构变化后的刷新 | 仅会话布局激活详情同步；切换范围时丢弃迟到结果并清理旧订阅 |
| `use-session-view.ts` | 从会话、事件与快照派生展示数据 | 不发送桥接命令 |
| `use-task-actions.ts` | 创建、启动、停止、删除任务及计划审批 | 统一处理忙碌状态、重复提交与结果未确认提示 |
| `ModelSwitcher.tsx` | 默认聊天模型快捷选择与会话思考入口 | 通过 `chatModels` / `selectChatModel` 与 `chatModelsChanged` 同步，丢弃迟到响应，卸载时退订 |
| `ReasoningSelector.tsx` | 当前会话的思考强度 | 通过 `sessionReasoning` / `setSessionReasoning` 读取能力与带版本写入，切换会话或模型后丢弃迟到响应，新对话由首次发送保存选择 |
| `use-settings.ts`、`SettingsOverlay.tsx` | 请求设置地址、预热并保留设置 iframe、管理跨 iframe 焦点 | 新请求或关闭操作取消旧请求的等待，旧结果不能重新打开设置。关闭后 iframe 为 inert 并恢复原焦点，打开时隔离背景焦点。向设置页发送可见性消息，隐藏时暂停状态轮询并取消应用识别 |
| `ConversationLayout.tsx`、`WorkspaceHeader.tsx` | 会话主体、详情面板与顶栏布局 | 接收属性和回调，不创建独立业务生命周期 |
| `tool-display.ts`、`builtin-tools.ts` | 工具活动的名称、分类与副标题 | 独立于页面注册表，只影响展示 |

`App` 仍负责会话选择、对话发送、审批与验收等面板的编排。模块拆分没有把这些动作
变成页面自己的存储或运行服务。桌宠空间通过 `../bridge/` 使用 Qt WebChannel；
管理后台通过 `../admin/api.ts` 使用 HTTP API。

## 注册一个页面

以下示例可保存为 `ui/src/space/ReportsWorkspace.tsx`。在 `ui/src/main.tsx` 中导入
`ReportsWorkspace` 并用 `<ReportsWorkspace />` 替换 `<App />`，即可在挂载后加入“报告”入口。
入口仍保留现有样式导入和 React 根节点。

```tsx
import { useEffect, useState } from 'react';
import { App } from '../App';
import { createBuiltinSpaceRegistry, type SpacePagesContext } from './builtin';
import type { SpaceRegistry } from './registry';

function ReportsPage({ context }: { context: SpacePagesContext }) {
  return (
    <section aria-label="报告">
      <h2>工作记录</h2>
      <p>当前已加载 {context.sessions.length} 条会话记录。</p>
      <button type="button" onClick={() => context.navigate('workspace')}>
        返回工作台
      </button>
    </section>
  );
}

export function registerReportsPage(registry: SpaceRegistry<SpacePagesContext>) {
  return registry.registerPage({
    id: 'reports',
    title: '报告',
    description: '查看当前已加载的工作记录。',
    icon: 'archive',
    group: 'more',
    order: 30,
    render: context => <ReportsPage context={context} />,
  });
}

export function ReportsWorkspace() {
  const [registry] = useState(createBuiltinSpaceRegistry);
  useEffect(() => registerReportsPage(registry), [registry]);
  return <App registry={registry} />;
}
```

`registerReportsPage` 返回的函数就是卸载句柄，示例由 effect 的清理阶段调用。
同样可以在模块加载完成后调用注册函数，并在模块停用时主动调用句柄。
不要在 render 中注册页面或每次渲染重建注册表；独立页面需要 Hook 时，将 Hook 放进
`ReportsPage` 这样的 React 组件，`render(context)` 只返回 JSX。

`SpacePagesContext` 提供当前 `snapshot`、已加载 `sessions`、处理与验收计数、
`bridge` 以及导航、选择会话、任务动作和打开设置等回调。连接建立前 `bridge` 可能为 `null`；
页面涉及桥接操作时应处理尚未连接的情况。上下文中的会话列表不代表完整历史库。

### 页面定义与渲染

| 字段 | 用途 | 规则 |
| --- | --- | --- |
| `id` | 导航目标和卸载身份 | 去除两端空白后必须非空；同一注册表内不能重复 |
| `title`、`description` | 侧栏名称、顶栏标题与说明 | 由模块提供；侧栏和主体使用同一注册表 |
| `icon` | 侧栏图标名称 | 使用 `SpaceIcon` 支持的名称；未知名称使用默认图标 |
| `group` | 侧栏位置 | `primary` 为主入口，`secondary` 为次级入口，`more` 位于“更多”菜单 |
| `order` | 显示顺序 | 必须是有限数字；组内数值越小越靠前，相同值保持注册顺序 |
| `badge` | 可选徽标计数 | `running`、`tasks` 或 `archived`，由外壳提供对应计数 |
| `layout` | 可选会话生命周期 | `'conversation'` 激活会话详情同步；普通页面省略 |
| `render` | 可选主体渲染函数 | 返回 React 节点；缺省或返回 `null` 时主体留空 |

内置“工作台”和“全部记录”声明 `layout: 'conversation'`，并返回 `context.conversation`，
复用外壳已组装的会话布局。`layout` 本身不会自动添加会话主体。

### 卸载与导航回退

`useSpacePages` 使用 `useSyncExternalStore` 订阅注册表的递增版本。
注册或卸载后，侧栏、标题和主体随同一次注册表变化更新，不需要刷新窗口。

- 卸载当前页面时优先回到 `workspace`；没有工作台时，选择剩余页面中 `order` 最小的一项。
  注册表为空时返回空页面键，外壳保留侧栏和“桌宠空间”标题，主体留空。
- 卸载非当前页面不会改变当前选择。回退完成后，同 ID 再次注册不会自动抢回焦点。
- 卸载句柄可重复调用；旧句柄只对应原来那条定义，不能删除后来用相同 ID 注册的新页面。
- 删除激活页面会卸载它的 React 主体。模块自己的订阅、计时器和请求由组件清理函数释放；
  页面注册表不会停止后端任务或删除会话记录。
- `context.navigate(id)` 和前端接收的 `workspaceNavigation` 事件只接受已注册 ID，未知 ID 被忽略。
  Python `TaskCanvasWindow.show_workspace()` 当前仍校验内置入口白名单；
  前端注册不会自动扩展该 Python 方法或新增外部路由。

`pages()` 按所有页面的 `order` 排序，`pagesInGroup(group)` 再筛选分组。
侧栏分别渲染各组；无工作台时的回退使用全局排序，不优先某个侧栏分组。

## 注册设置落点

下面的语句适用于已持有 `SpaceRegistry<SpacePagesContext>` 的模块初始化函数。
`models`、`speech`、`vision` 已由内置注册器注册；示例使用独立分区 ID 指向现有后台页面。

```ts
const disposeSettings = registry.registerSettingsSection({
  id: 'reports-models',
  title: '报告模型',
  adminPage: 'models',
});

// 模块停用时调用；允许重复调用。
disposeSettings();
```

设置分区按注册顺序保存，第一项的 `adminPage` 是默认设置落点；删除第一项后使用下一项。
内置注册表默认落在 `models`，后续追加分区不会抢占默认落点。
全部删除后注册表返回空字符串，现有侧栏按钮仍使用 `models` 兜底。
重复分区 ID、空 ID 或空 `adminPage` 会抛出错误。

设置分区仅声明落点，不会创建后台页面、菜单或 HTTP 接口。`adminPage` 必须对应后台已有页面；
注册表只检查非空，不校验后台是否实现该页面。要新增设置能力，仍需修改后台页面及其 API。
`use-settings.ts` 负责避免迟到的打开结果覆盖新请求或关闭操作，独立管理窗口继续由 Python 承载。

## 调整工具展示

`registerToolDisplay()` 注册工具的显示名、活动类别和副标题提取规则，
`registerBuiltinToolDisplays()` 负责内置规则的幂等初始化。工具执行、权限和结果存储仍由后端负责。
这套全局展示表允许同名覆盖，目前没有页面注册表那样的订阅通知与卸载句柄；
不要把页面生命周期保证套用到工具展示注册上。

## 验证改动

从仓库根目录执行 `npm --prefix ui run build`，检查类型及生产构建。
已有本地前端套件的环境再执行 `npm --prefix ui test`；独立测试、界面验证脚本和报告不随仓库发布。
缺少套件时记录未执行，不能把零测试视为通过。

新增模块至少检查运行中注册后的侧栏顺序、进入页面后的上下文与交互、当前页面卸载后的回退、
同 ID 再注册与旧卸载句柄，以及空主体的行为。界面验证应使用隔离的 `PERSONAI_DATA_DIR` 和合成数据，
并区分浏览器 mock 预览、Qt 开发入口与 Qt 生产构建的结果。

运行命令与入口见 [前端说明](../../README.md)，目录规则见
[开发与协作规范](../../../docs/development-standards.md)。


HTTP 桥接在连接恢复或服务端要求重同步时发送本地 `bridge.resync` 事件。当前会话通过 `use-session-detail.ts` 重新读取详情，`use-runtime-events.ts` 清理过期流式状态，执行记录组件重新查询工具、思考记录和后台命令。快照刷新采用单请求与版本检查，失败重试和最后一个订阅退出时的清理归 HTTP 桥接管理。会话详情请求失败会保留当前会话记录并重试，切换会话或卸载会清理重试定时器。
