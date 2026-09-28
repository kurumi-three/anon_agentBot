"""Real Qt Web admin, local mock model HTTP service and isolated memory fixtures.

No external API, speech synthesis, microphone, pet rendering or task is used.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_OPENGL'] = 'software'
os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = '--disable-gpu'
os.environ['NO_PROXY'] = '127.0.0.1,localhost,::1'

SCRIPT = r'''
(async () => {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const text = () => document.body.textContent || '';
  const until = async (condition, message) => { const end = Date.now()+10000; while (!condition()) { if (Date.now()>end) throw new Error(message + ': ' + [...document.querySelectorAll('.notice')].map(n=>n.textContent).join(' | ')); await sleep(60); } };
  const click = (label, root=document) => { const button=[...root.querySelectorAll('button')].find(b=>b.textContent===label); if (!button || button.disabled) throw new Error('Missing/disabled: '+label); button.click(); };
  const value = (label, next, root=document) => { const field=[...root.querySelectorAll('label')].find(l=>l.textContent.startsWith(label))?.querySelector('input,textarea,select'); if (!field) throw new Error('Field missing: '+label); const proto = field instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : field instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype; Object.getOwnPropertyDescriptor(proto,'value').set.call(field,next); field.dispatchEvent(new Event(field instanceof HTMLSelectElement ? 'change' : 'input', {bubbles:true})); };
  const page = name => document.querySelector('[data-admin-page]')?.dataset.adminPage===name && !text().includes('正在读取');
  const navigate = async name => { window.dispatchEvent(new CustomEvent('personai:admin-navigate',{detail:name})); await until(()=>page(name), 'Page not ready: '+name); };
  const api = async path => { const response=await fetch('/api/v1/admin'+path,{headers:{Authorization:'Bearer '+sessionStorage.getItem('personai-admin-token')}}); const body=await response.json(); if (!body.ok) throw new Error('API check failed'); return body.data; };
  click('添加模型服务');
  await until(()=>document.querySelector('dialog[open]'), 'Model editor missing');
  value('名称','本地回归服务'); value('服务地址',MODEL_URL); value('API Key','isolated-fake-key');
  await sleep(80); click('读取模型列表');
  await until(()=>text().includes('已读取 2 个模型'), 'Model list did not load');
  value('从列表选择','smoke-model'); await sleep(80); click('测试连接');
  await until(()=>text().includes('连接成功'), 'Draft probe failed');
  if ((await api('/settings')).providers.length) throw new Error('Draft test saved configuration');
  click('保存',document.querySelector('dialog'));
  await until(()=>!document.querySelector('dialog[open]') && text().includes('本地回归服务'), 'Provider save failed');
  await navigate('speech');
  if (!text().includes('重启桌宠')) throw new Error('Speech restart hint missing');
  value('试听文字','隔离语音回归'); await sleep(80); click('播放试听');
  await until(()=>text().includes('模拟播放中'), 'Preview did not play');
  click('停止试听'); await until(()=>text().includes('模拟试听已停止'), 'Preview did not stop');
  value('Edge 语速','+9%'); await sleep(80);
  if (![...document.querySelectorAll('button')].find(b=>b.textContent==='播放试听').disabled) throw new Error('Dirty speech config allowed preview');
  click('保存'); await until(()=>text().includes('已保存。') && !text().includes('正在读取'), 'Speech save failed');
  click('播放试听'); await until(()=>text().includes('模拟播放中'), 'Second preview did not play');
  await navigate('memories');
  await until(()=>text().includes('云南旅行住洱海边'), 'Memory list missing fixture');
  // The default tab is facts; select conversations before checking its rows.
})().then(()=>window.experienceResult={ok:true}).catch(e=>window.experienceResult={ok:false,error:String(e)});
'''


def main():
    temporary = tempfile.TemporaryDirectory(prefix='personai-admin-experience-')
    os.environ['PERSONAI_DATA_DIR'] = temporary.name
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    from personai.desktop.qt_runtime import prepare_qt_application
    prepare_qt_application()
    from PySide6.QtCore import QTimer, Signal
    from PySide6.QtWidgets import QApplication, QWidget
    from personai.agent import sessions as agent_sessions
    from personai.memory import store as memory_store
    from personai.assistant_identity import ASSISTANT_TARGET_ID
    from personai.services import agent_api_service as api
    from personai.desktop.tray import TrayController

    class ModelHandler(BaseHTTPRequestHandler):
        calls = []
        def log_message(self, *_):
            pass
        def respond(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            self.calls.append(self.path)
            self.respond({'data': [{'id': 'smoke-model'}, {'id': 'embedding-model'}]})
        def do_POST(self):
            self.calls.append(self.path)
            self.rfile.read(int(self.headers.get('Content-Length', '0')))
            self.respond({'choices': [{'message': {'content': 'OK'}, 'finish_reason': 'stop'}],
                          'usage': {'prompt_tokens': 5, 'completion_tokens': 1, 'total_tokens': 6}})

    model = ThreadingHTTPServer(('127.0.0.1', 0), ModelHandler)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    service = api.AgentApiService(api.AgentApiSettings(port=port))
    api._default_service = service
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)

    class FakePet(QWidget):
        tts_preview_state = Signal(str, str, str)
        starts = 0
        cancels = 0
        def preview_voice(self, request_id, text, config):
            self.starts += 1
            self.tts_preview_state.emit(request_id, 'synthesizing', '模拟语音生成中')
            QTimer.singleShot(800, lambda: self.tts_preview_state.emit(request_id, 'playing', '模拟播放中'))
        def cancel_voice_preview(self, request_id):
            self.cancels += 1
            self.tts_preview_state.emit(request_id, 'cancelled', '模拟试听已停止')

    def session(title):
        return agent_sessions.create_session(kind='chat', title=title, workspace_id='smoke-project',
            agent_target_id=ASSISTANT_TARGET_ID, runtime_kind='chat-api', harness_spec={'conversation': {'channel': 'desktop'}})['id']
    source = session('旅行计划来源')
    current = session('用于试搜的新对话')
    turn = agent_sessions.start_turn(source)
    agent_sessions.append_message(source, role='user', kind='message', content='云南旅行住洱海边', turn_id=turn['id'])
    agent_sessions.append_message(source, role='assistant', kind='response', content='原始旅行回复', turn_id=turn['id'])
    agent_sessions.finish_turn(turn['id'])
    for index in range(51):
        memory_store.insert(session_id=source, turn_id='paging-' + str(index), channel='desktop', scope='smoke-project',
                            created_at='2026-09-01', user_text='翻页记录 ' + str(index), assistant_text='分页样例')
    memory_store.insert(session_id=source, turn_id=turn['id'], channel='desktop', scope='smoke-project',
                        created_at='2026-09-28', user_text='云南旅行住洱海边', assistant_text='保存的旅行回复')
    pet = FakePet()
    tray = TrayController(pet)
    launcher = tray._admin_launcher
    state = {'started': False, 'pending': False, 'finished': False, 'failures': []}

    script = SCRIPT.replace('MODEL_URL', json.dumps(f'http://127.0.0.1:{model.server_port}/v1'))
    script = script.replace("  await until(()=>text().includes('云南旅行住洱海边'), 'Memory list missing fixture');", """
  click('过往对话');
  await until(()=>text().includes('云南旅行住洱海边'), 'Memory list missing fixture');
  click('下一页'); await until(()=>text().includes('翻页记录 0') && !text().includes('云南旅行住洱海边'), 'Next memory page missing');
  click('上一页'); await until(()=>text().includes('云南旅行住洱海边'), 'Previous memory page missing');
  click('查看来源'); await until(()=>text().includes('原始旅行回复'), 'Source did not load');
  if (!text().includes('保存的旅行回复')) throw new Error('Current memory missing in source');
  click('×',document.querySelector('dialog'));
  click('召回试搜'); await until(()=>[...document.querySelectorAll('option')].some(o=>o.value===CURRENT_SESSION), 'Recall sessions missing');
  value('对话范围',CURRENT_SESSION); value('要试搜的问题','云南旅行住哪里'); await sleep(80);
  click('查看召回结果'); await until(()=>text().includes('1 条会进入提示词'), 'Recall result missing');
  click('查看来源'); await until(()=>text().includes('原始旅行回复'), 'Recall source missing');
  click('×',document.querySelector('dialog'));
  value('对话范围',SOURCE_SESSION); await sleep(80); click('查看召回结果');
  await until(()=>text().includes('0 条会进入提示词'), 'Recent-turn exclusion failed');
  await navigate('appearance');
  if (!text().includes('更换 Live2D 形象需重启')) throw new Error('Appearance restart hint missing');
""").replace('CURRENT_SESSION', json.dumps(current)).replace('SOURCE_SESSION', json.dumps(source))

    def finish(result):
        if state['finished']:
            return
        state['finished'] = True
        timer.stop()
        if not result.get('ok'):
            state['failures'].append(result.get('error', 'Smoke failed'))
        if pet.starts != 2 or pet.cancels < 2:
            state['failures'].append(f'Voice start/stop/navigation cleanup: {pet.starts}/{pet.cancels}')
        if ModelHandler.calls != ['/v1/models', '/v1/chat/completions']:
            state['failures'].append('Unexpected model calls: ' + repr(ModelHandler.calls))
        tray.shutdown()
        service.stop()
        model.shutdown()
        model.server_close()
        QTimer.singleShot(200, app.quit)

    def receive(value):
        state['pending'] = False
        result = json.loads(value) if value else None
        if result:
            finish(result)

    def poll():
        window = launcher._window
        if window is None or not window._loaded or state['pending']:
            return
        state['pending'] = True
        if not state['started']:
            def ready(value):
                state['pending'] = False
                if value:
                    state['started'] = True
                    window._page.runJavaScript(script)
            window._page.runJavaScript("!!document.querySelector('.provider-row') || [...document.querySelectorAll('button')].some(b=>b.textContent==='添加模型服务')", ready)
        else:
            window._page.runJavaScript('JSON.stringify(window.experienceResult || null)', receive)

    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(poll)
    timer.start()
    QTimer.singleShot(45000, lambda: finish({'ok': False, 'error': 'UI smoke timed out'}))
    launcher.open('models')
    app.exec()
    logging.shutdown()
    temporary.cleanup()
    print('ADMIN_EXPERIENCE ' + json.dumps({'ok': not state['failures'], 'failures': state['failures']}, ensure_ascii=True), flush=True)
    os._exit(int(bool(state['failures'])))


if __name__ == '__main__':
    main()
