"""桌宠房间入口。

PySide 继续负责桌面窗口和 Python 逻辑；画布 UI 用 QWebEngineView 承载，
通过 QWebChannel 调用 WorkspaceManager / members / workspace_tasks。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QVBoxLayout

from . import canvas_state
from . import members as members_store
from .member_edit_dialog import MemberEditDialog


CANVAS_HTML = r"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>PersonAI Task Canvas</title>
  <script src="qrc:///qtwebchannel/qwebchannel.js"></script>
  <style>
    :root {
      --bg: #0f1115;
      --panel: #171a21;
      --panel-2: #1e2430;
      --line: #2e3645;
      --text: #eef2f7;
      --muted: #8b96a8;
      --teal: #4fc3b4;
      --amber: #e6b85c;
      --red: #e97070;
      --green: #68c78f;
      --blue: #7aa7ff;
    }
    * { box-sizing: border-box; }
    html, body, #app { width: 100%; height: 100%; margin: 0; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
      overflow: hidden;
    }
    button, input, textarea {
      font-family: inherit;
    }
    .app {
      display: grid;
      grid-template-columns: 280px 1fr 310px;
      grid-template-rows: 56px 1fr;
      width: 100%;
      height: 100%;
      background:
        linear-gradient(rgba(255,255,255,0.035) 1px, transparent 1px),
        linear-gradient(90deg, rgba(255,255,255,0.035) 1px, transparent 1px),
        var(--bg);
      background-size: 28px 28px;
    }
    .topbar {
      grid-column: 1 / 4;
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 10px 14px;
      background: rgba(15, 17, 21, 0.94);
      border-bottom: 1px solid var(--line);
    }
    .brand {
      font-size: 15px;
      font-weight: 800;
      letter-spacing: 0;
      margin-right: 8px;
    }
    .status {
      color: var(--muted);
      font-size: 12px;
      white-space: nowrap;
    }
    .spacer { flex: 1; }
    .btn {
      border: 1px solid #3a4454;
      background: #1b2029;
      color: #d9e1ec;
      border-radius: 7px;
      padding: 7px 10px;
      font-size: 12px;
      cursor: pointer;
    }
    .btn:hover { border-color: var(--teal); color: #ffffff; }
    .btn.primary {
      background: #27625b;
      border-color: #3b8d83;
      color: #ffffff;
      font-weight: 700;
    }
    .btn.warn {
      background: #44301d;
      border-color: #8c672d;
      color: #ffe2a5;
    }
    .btn.danger {
      background: #43252a;
      border-color: #86424b;
      color: #ffd7dc;
    }
    .btn:disabled {
      opacity: 0.45;
      cursor: default;
      border-color: #323845;
    }
    .sidebar, .inspector {
      background: rgba(23, 26, 33, 0.96);
      border-right: 1px solid var(--line);
      overflow: auto;
    }
    .inspector {
      border-right: none;
      border-left: 1px solid var(--line);
    }
    .section {
      padding: 14px;
      border-bottom: 1px solid var(--line);
    }
    .section-title {
      display: flex;
      align-items: center;
      justify-content: space-between;
      color: #dfe7f2;
      font-size: 12px;
      font-weight: 800;
      margin-bottom: 10px;
    }
    .count {
      color: var(--muted);
      font-size: 11px;
      font-weight: 500;
    }
    .helper-list {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .helper-row {
      display: grid;
      grid-template-columns: 34px 1fr;
      gap: 8px;
      align-items: center;
      padding: 8px;
      background: #151922;
      border: 1px solid #2d3544;
      border-radius: 8px;
      cursor: pointer;
    }
    .helper-row:hover { border-color: #465366; }
    .helper-row.selected { border-color: var(--teal); background: #18252a; }
    .avatar {
      width: 34px;
      height: 34px;
      border-radius: 8px;
      display: grid;
      place-items: center;
      color: #0f1115;
      font-size: 14px;
      font-weight: 900;
    }
    .row-title {
      font-size: 12px;
      font-weight: 800;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .row-sub {
      color: var(--muted);
      font-size: 11px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      margin-top: 2px;
    }
    .canvas-wrap {
      position: relative;
      overflow: hidden;
    }
    .canvas {
      position: absolute;
      inset: 0;
      min-width: 100%;
      min-height: 100%;
    }
    svg.edges {
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      pointer-events: none;
    }
    .node {
      position: absolute;
      width: 250px;
      min-height: 118px;
      padding: 12px;
      border-radius: 8px;
      background: #171c25;
      border: 1px solid #354052;
      box-shadow: 0 12px 30px rgba(0, 0, 0, 0.28);
      cursor: pointer;
    }
    .node:hover { border-color: #53647c; }
    .node.selected { border-color: var(--teal); box-shadow: 0 0 0 2px rgba(79, 195, 180, 0.18); }
    .node.helper {
      width: 220px;
      min-height: 88px;
      border-left: 4px solid var(--blue);
    }
    .node.task {
      border-left: 4px solid var(--amber);
    }
    .node.note {
      width: 260px;
      min-height: 95px;
      border-left: 4px solid var(--teal);
      background: #151f22;
    }
    .node-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 8px;
    }
    .node-title {
      font-size: 13px;
      font-weight: 900;
      line-height: 1.35;
      overflow-wrap: anywhere;
    }
    .pill {
      border: 1px solid #3b4555;
      border-radius: 999px;
      color: #bac5d5;
      font-size: 10.5px;
      padding: 2px 7px;
      white-space: nowrap;
    }
    .pill.done { color: var(--green); border-color: #396349; background: #17261e; }
    .pill.running { color: #ffd0e3; border-color: #894766; background: #2b1a25; }
    .pill.error { color: #ffb8bf; border-color: #7e4048; background: #2b191d; }
    .node-body {
      color: #aeb8c8;
      font-size: 12px;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      margin-top: 10px;
    }
    .chip {
      border: 1px solid #3a4555;
      border-radius: 7px;
      color: #dfe7f2;
      font-size: 10.5px;
      padding: 2px 6px;
      background: #1d2330;
    }
    .node-actions {
      display: flex;
      gap: 6px;
      margin-top: 10px;
      flex-wrap: wrap;
    }
    .mini {
      border: 1px solid #394455;
      background: #151a22;
      color: #d9e1ec;
      border-radius: 6px;
      padding: 4px 7px;
      font-size: 11px;
      cursor: pointer;
    }
    .mini:hover { border-color: var(--teal); }
    .form {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    input, textarea {
      width: 100%;
      border: 1px solid #343d4d;
      background: #11151c;
      color: #edf2f7;
      border-radius: 7px;
      padding: 8px 9px;
      outline: none;
      font-size: 12px;
    }
    textarea {
      min-height: 74px;
      resize: vertical;
    }
    input:focus, textarea:focus { border-color: var(--teal); }
    .empty {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.5;
    }
    .inspect-title {
      font-size: 15px;
      font-weight: 900;
      margin-bottom: 8px;
      overflow-wrap: anywhere;
    }
    .inspect-body {
      color: #b5becc;
      font-size: 12px;
      line-height: 1.55;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    .hint {
      color: var(--muted);
      font-size: 11.5px;
      line-height: 1.5;
      margin-top: 8px;
    }
  </style>
</head>
<body>
<div id="app">
  <div class="app">
    <div class="topbar">
      <div class="brand">桌宠房间</div>
      <div class="status" id="status">连接 Python 中...</div>
      <div class="spacer"></div>
      <button class="btn" id="refreshBtn">刷新</button>
      <button class="btn primary" id="newTaskTopBtn">新建委托</button>
      <button class="btn" id="newHelperBtn">新增帮手</button>
    </div>

    <aside class="sidebar">
      <div class="section">
        <div class="section-title">帮手 <span class="count" id="helperCount">0</span></div>
        <div class="helper-list" id="helpers"></div>
      </div>
      <div class="section">
        <div class="section-title">新建委托</div>
        <div class="form">
          <input id="taskTitle" placeholder="委托标题" />
          <textarea id="taskDesc" placeholder="目标、边界、期望产出"></textarea>
          <button class="btn primary" id="createTaskBtn">放到画布</button>
        </div>
        <div class="hint">选中一个帮手和一个委托后，可以在右侧把它们连接起来。</div>
      </div>
    </aside>

    <main class="canvas-wrap">
      <div class="canvas" id="canvas">
        <svg class="edges" id="edges"></svg>
      </div>
    </main>

    <aside class="inspector">
      <div class="section">
        <div class="section-title">选中对象</div>
        <div id="inspector" class="empty">点击画布上的帮手或委托节点。</div>
      </div>
      <div class="section">
        <div class="section-title">当前连接</div>
        <button class="btn primary" id="attachBtn" disabled>连接帮手到委托</button>
        <div class="hint" id="attachHint">需要同时选中 1 个帮手和 1 个委托。</div>
      </div>
      <div class="section">
        <div class="section-title">画布说明</div>
        <div class="empty">
          这里按 OpenCove 的思路把“帮手、委托、结果”摆在同一个空间里。
          Python 仍负责桌宠、模型调用和任务执行；这个窗口只负责更清晰地组织任务上下文。
        </div>
      </div>
    </aside>
  </div>
</div>

<script>
let bridge = null;
let snapshot = { helpers: [], tasks: [] };
let selectedHelper = null;
let selectedTask = null;
let selected = null;

const $ = (id) => document.getElementById(id);

function compact(text, limit) {
  const value = String(text || '').replace(/\s+/g, ' ').trim();
  return value.length <= limit ? value : value.slice(0, Math.max(0, limit - 3)) + '...';
}

function initials(name) {
  const value = String(name || '帮手').trim();
  return value.slice(0, 1).toUpperCase();
}

function taskLabel(task) {
  if (task.running) return '处理中';
  if (task.status === 'done') return '已完成';
  if (task.status === 'error') return '出错';
  return '待开始';
}

function taskPillClass(task) {
  if (task.running) return 'pill running';
  if (task.status === 'done') return 'pill done';
  if (task.status === 'error') return 'pill error';
  return 'pill';
}

function call(name, ...args) {
  return new Promise((resolve) => {
    bridge[name](...args, (payload) => resolve(JSON.parse(payload || '{}')));
  });
}

async function refresh() {
  if (!bridge) return;
  const data = await call('snapshot');
  snapshot = data;
  render();
}

function render() {
  $('status').textContent = `${snapshot.helpers.length} 个帮手 · ${snapshot.tasks.length} 张委托`;
  renderHelpers();
  renderCanvas();
  renderInspector();
}

function renderHelpers() {
  $('helperCount').textContent = snapshot.helpers.length;
  const root = $('helpers');
  root.innerHTML = '';
  if (!snapshot.helpers.length) {
    root.innerHTML = '<div class="empty">还没有帮手。</div>';
    return;
  }
  snapshot.helpers.forEach((helper) => {
    const row = document.createElement('div');
    row.className = 'helper-row' + (selectedHelper === helper.id ? ' selected' : '');
    row.onclick = () => {
      selectedHelper = helper.id;
      selected = { type: 'helper', id: helper.id };
      render();
    };
    row.innerHTML = `
      <div class="avatar" style="background:${helper.tint || '#7aa7ff'}">${initials(helper.name)}</div>
      <div>
        <div class="row-title">${compact(helper.name, 18)}</div>
        <div class="row-sub">${compact(helper.persona || '通用帮手', 28)}</div>
      </div>
    `;
    root.appendChild(row);
  });
}

function renderCanvas() {
  const canvas = $('canvas');
  canvas.querySelectorAll('.node').forEach((node) => node.remove());
  const edges = $('edges');
  edges.innerHTML = '';

  const helperPositions = new Map();
  snapshot.helpers.forEach((helper, index) => {
    const pos = { x: 56, y: 54 + index * 120 };
    helperPositions.set(helper.id, pos);
    const node = document.createElement('div');
    node.className = 'node helper' + (selected?.type === 'helper' && selected.id === helper.id ? ' selected' : '');
    node.style.left = `${pos.x}px`;
    node.style.top = `${pos.y}px`;
    node.style.borderLeftColor = helper.tint || '#7aa7ff';
    node.onclick = () => {
      selectedHelper = helper.id;
      selected = { type: 'helper', id: helper.id };
      render();
    };
    node.innerHTML = `
      <div class="node-head">
        <div class="node-title">${compact(helper.name, 20)}</div>
        <span class="pill">帮手</span>
      </div>
      <div class="node-body">${compact(helper.persona || '按通用能力处理委托', 70)}</div>
      <div class="node-actions">
        <button class="mini" data-action="spawn" data-id="${helper.id}">放入画布</button>
        <button class="mini" data-action="edit-helper" data-id="${helper.id}">编辑</button>
      </div>
    `;
    canvas.appendChild(node);
  });

  snapshot.tasks.forEach((task, index) => {
    const col = index % 2;
    const row = Math.floor(index / 2);
    const pos = { x: 360 + col * 300, y: 64 + row * 190 };
    const node = document.createElement('div');
    node.className = 'node task' + (selected?.type === 'task' && selected.id === task.id ? ' selected' : '');
    node.style.left = `${pos.x}px`;
    node.style.top = `${pos.y}px`;
    node.onclick = () => {
      selectedTask = task.id;
      selected = { type: 'task', id: task.id };
      render();
    };
    const linked = task.linkedMembers || [];
    node.innerHTML = `
      <div class="node-head">
        <div class="node-title">${compact(task.title || '未命名委托', 32)}</div>
        <span class="${taskPillClass(task)}">${taskLabel(task)}</span>
      </div>
      <div class="node-body">${compact(task.desc || task.result || '等待填写委托内容', 110)}</div>
      <div class="chips">
        ${linked.length ? linked.map((m) => `<span class="chip">${compact(m.name, 10)}</span>`).join('') : '<span class="chip">未挂载</span>'}
      </div>
      <div class="node-actions">
        <button class="mini" data-action="show-task" data-id="${task.id}">打开浮窗</button>
        <button class="mini" data-action="start-task" data-id="${task.id}">开始</button>
        <button class="mini" data-action="hide-task" data-id="${task.id}">收起</button>
      </div>
    `;
    canvas.appendChild(node);

    linked.forEach((member) => {
      const h = helperPositions.get(member.id);
      if (!h) return;
      drawEdge(edges, h.x + 220, h.y + 44, pos.x, pos.y + 58, member.tint || '#7aa7ff');
    });
  });

  if (!snapshot.tasks.length) {
    const note = document.createElement('div');
    note.className = 'node note';
    note.style.left = '360px';
    note.style.top = '70px';
    note.innerHTML = `
      <div class="node-head">
        <div class="node-title">从一个委托开始</div>
        <span class="pill">Note</span>
      </div>
      <div class="node-body">在左侧写一张委托，然后把帮手连接过去。任务默认只存在于画布。</div>
    `;
    canvas.appendChild(note);
  }

  canvas.querySelectorAll('button[data-action]').forEach((btn) => {
    btn.onclick = async (event) => {
      event.stopPropagation();
      await handleAction(btn.dataset.action, btn.dataset.id);
    };
  });

  updateAttachState();
}

function drawEdge(svg, x1, y1, x2, y2, color) {
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  const dx = Math.max(80, Math.abs(x2 - x1) * 0.45);
  path.setAttribute('d', `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`);
  path.setAttribute('fill', 'none');
  path.setAttribute('stroke', color);
  path.setAttribute('stroke-width', '2.2');
  path.setAttribute('stroke-dasharray', '6 6');
  path.setAttribute('opacity', '0.85');
  svg.appendChild(path);
}

function renderInspector() {
  const root = $('inspector');
  if (!selected) {
    root.className = 'empty';
    root.textContent = '点击画布上的帮手或委托节点。';
    updateAttachState();
    return;
  }
  if (selected.type === 'helper') {
    const helper = snapshot.helpers.find((item) => item.id === selected.id);
    if (!helper) return;
    root.className = '';
    root.innerHTML = `
      <div class="inspect-title">${helper.name}</div>
      <div class="inspect-body">${helper.persona || '通用帮手'}</div>
      <div class="node-actions">
        <button class="mini" id="inspectSpawn">放入画布</button>
        <button class="mini" id="inspectEdit">编辑帮手</button>
      </div>
    `;
    $('inspectSpawn').onclick = () => handleAction('spawn', helper.id);
    $('inspectEdit').onclick = () => handleAction('edit-helper', helper.id);
  } else {
    const task = snapshot.tasks.find((item) => item.id === selected.id);
    if (!task) return;
    root.className = '';
    root.innerHTML = `
      <div class="inspect-title">${task.title || '未命名委托'}</div>
      <div class="inspect-body">${task.desc || task.result || '还没有描述。'}</div>
      <div class="chips">
        ${(task.linkedMembers || []).length ? task.linkedMembers.map((m) => `<span class="chip">${compact(m.name, 12)}</span>`).join('') : '<span class="chip">未挂载帮手</span>'}
      </div>
      <div class="node-actions">
        <button class="mini" id="inspectShow">打开浮窗</button>
        <button class="mini" id="inspectStart">开始委托</button>
        <button class="mini" id="inspectHide">收起浮窗</button>
      </div>
    `;
    $('inspectShow').onclick = () => handleAction('show-task', task.id);
    $('inspectStart').onclick = () => handleAction('start-task', task.id);
    $('inspectHide').onclick = () => handleAction('hide-task', task.id);
  }
  updateAttachState();
}

function updateAttachState() {
  const ok = Boolean(selectedHelper && selectedTask);
  $('attachBtn').disabled = !ok;
  $('attachHint').textContent = ok ? '连接只记录在画布任务里，不会自动生成桌面浮窗。' : '需要同时选中 1 个帮手和 1 个委托。';
}

async function handleAction(action, id) {
  if (!bridge) return;
  if (action === 'spawn') await call('spawnHelper', id);
  if (action === 'edit-helper') await call('editHelper', id);
  if (action === 'show-task') await call('showTask', id);
  if (action === 'hide-task') await call('hideTask', id);
  if (action === 'start-task') await call('startTask', id);
  await refresh();
}

async function attachSelected() {
  if (!selectedHelper || !selectedTask) return;
  await call('attachHelperToTask', selectedHelper, selectedTask);
  await refresh();
}

function init() {
  new QWebChannel(qt.webChannelTransport, (channel) => {
    bridge = channel.objects.taskBridge;
    $('status').textContent = '已连接 Python';
    refresh();
  });
}

$('refreshBtn').onclick = refresh;
$('newTaskTopBtn').onclick = () => $('taskTitle').focus();
$('createTaskBtn').onclick = async () => {
  const title = $('taskTitle').value.trim();
  const desc = $('taskDesc').value.trim();
  await call('createTask', title, desc);
  $('taskTitle').value = '';
  $('taskDesc').value = '';
  await refresh();
};
$('newHelperBtn').onclick = async () => {
  await call('addHelper');
  await refresh();
};
$('attachBtn').onclick = attachSelected;

init();
</script>
</body>
</html>
"""


def _frontend_url() -> QUrl | None:
    dev_url = os.environ.get("PERSONAI_TASK_CANVAS_URL", "").strip()
    if dev_url:
        return QUrl(dev_url)
    dist_index = Path(__file__).resolve().parent.parent / "ui" / "dist" / "index.html"
    if dist_index.is_file():
        return QUrl.fromLocalFile(str(dist_index))
    return None


class _TaskCanvasBridge(QObject):
    """QWebChannel bridge：给前端画布提供同步快照和动作。"""

    def __init__(self, manager, window: QDialog) -> None:
        super().__init__(window)
        self._manager = manager
        self._window = window

    def _snapshot(self) -> dict:
        positions = canvas_state.load_positions()
        helpers = []
        for helper in members_store.list_members():
            item = dict(helper)
            avatar = item.get("avatar")
            if isinstance(avatar, dict):
                avatar_kind = str(avatar.get("kind") or "")
                avatar_path = str(avatar.get("path") or "")
                if avatar_kind in {"image", "gif"} and avatar_path:
                    path = Path(avatar_path)
                    if path.is_file():
                        item["avatarUrl"] = QUrl.fromLocalFile(str(path)).toString()
            item["canvasPos"] = positions.get(f"helper:{helper['id']}")
            helpers.append(item)
        tasks = self._manager.task_overview() if self._manager is not None else []
        for task in tasks:
            task["canvasPos"] = positions.get(f"task:{task['id']}")
        return {
            "helpers": helpers,
            "tasks": tasks,
        }

    def _json(self, payload: dict) -> str:
        return json.dumps(payload, ensure_ascii=False)

    @Slot(result=str)
    def snapshot(self) -> str:
        return self._json(self._snapshot())

    @Slot(str, str, result=str)
    def createTask(self, title: str, desc: str) -> str:
        if self._manager is not None:
            self._manager.create_canvas_task(title, desc)
        return self.snapshot()

    @Slot(str, result=str)
    def showTask(self, task_id: str) -> str:
        if self._manager is not None:
            self._manager.show_task_card(task_id)
        return self.snapshot()

    @Slot(str, result=str)
    def hideTask(self, task_id: str) -> str:
        if self._manager is not None:
            self._manager.hide_task_card(task_id)
        return self.snapshot()

    @Slot(str, result=str)
    def startTask(self, task_id: str) -> str:
        if self._manager is not None:
            start_canvas_task = getattr(self._manager, "start_canvas_task", None)
            if callable(start_canvas_task):
                start_canvas_task(task_id)
            else:
                self._manager.start_task_card(task_id)
        return self.snapshot()

    @Slot(str, result=str)
    def stopTask(self, task_id: str) -> str:
        if self._manager is not None:
            stop_canvas_task = getattr(self._manager, "stop_canvas_task", None)
            if callable(stop_canvas_task):
                stop_canvas_task(task_id)
            else:
                self._manager.stop_task_card(task_id)
        return self.snapshot()

    @Slot(str, float, float, result=str)
    def saveNodePosition(self, node_id: str, x: float, y: float) -> str:
        canvas_state.set_node_position(node_id, x, y)
        return self.snapshot()

    @Slot(str, result=str)
    def removeNodePosition(self, node_id: str) -> str:
        canvas_state.remove_node_position(node_id)
        return self.snapshot()

    @Slot(str, result=str)
    def spawnHelper(self, member_id: str) -> str:
        member = members_store.get_member(member_id)
        if self._manager is not None and member is not None:
            positions = canvas_state.load_positions()
            node_id = f"helper:{member_id}"
            if node_id not in positions:
                helper_count = sum(1 for key in positions if key.startswith("helper:"))
                canvas_state.set_node_position(node_id, 74, 112 + helper_count * 150)
        return self.snapshot()

    @Slot(str, str, result=str)
    def attachHelperToTask(self, member_id: str, task_id: str) -> str:
        member = members_store.get_member(member_id)
        if self._manager is not None and member is not None:
            self._manager.attach_member_to_task(member_id, task_id)
        return self.snapshot()

    @Slot(result=str)
    def addHelper(self) -> str:
        MemberEditDialog(self._window).exec()
        return self.snapshot()

    @Slot(str, result=str)
    def editHelper(self, member_id: str) -> str:
        member = members_store.get_member(member_id)
        if member is not None:
            MemberEditDialog(self._window, member).exec()
        return self.snapshot()


class TaskCanvasWindow(QDialog):
    """Web 桌宠房间窗口。"""

    def __init__(self, manager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self.setWindowTitle("桌宠房间")
        self.resize(1180, 760)
        self.setMinimumSize(960, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.view = QWebEngineView(self)
        root.addWidget(self.view, 1)

        self.channel = QWebChannel(self.view.page())
        self.bridge = _TaskCanvasBridge(manager, self)
        self.channel.registerObject("taskBridge", self.bridge)
        self.view.page().setWebChannel(self.channel)
        frontend = _frontend_url()
        if frontend is not None:
            self.view.load(frontend)
        else:
            self.view.setHtml(CANVAS_HTML, QUrl("https://personai.local/task-canvas/"))

    def reject(self) -> None:
        self.close()

    def _teardown_web(self) -> None:
        """同步拆掉 WebEngine：先断开 channel、导航到空白页，再删 page/view。

        WebEngine 的渲染进程若在退出时还挂着页面，会拖住主进程退不出去。
        deleteLater 在 aboutToQuit 阶段不会被事件循环处理，所以这里显式删。
        幂等：重复调用直接返回。
        """
        view = getattr(self, "view", None)
        if view is None:
            return
        self.view = None
        try:
            page = view.page()
            if page is not None:
                page.setWebChannel(None)
            view.setUrl(QUrl("about:blank"))
            view.setParent(None)
            view.deleteLater()
            if page is not None:
                page.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event) -> None:  # noqa: N802
        self._teardown_web()
        super().closeEvent(event)
