"""Real management window + local embedding/summary mock; disposable memory."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_OPENGL'] = 'software'
os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = '--disable-gpu'
os.environ['NO_PROXY'] = '127.0.0.1,localhost,::1'

SCRIPT = r"""
(async()=>{
  const state=window.memorySmoke={state:'running',step:'load'};
  const text=()=>document.body.textContent || '';
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(fn,message)=>{const end=Date.now()+15000;while(!fn()){if(Date.now()>end)throw Error(message);await wait(70);}};
  const buttons=()=>[...document.querySelectorAll('button')];
  const button=label=>buttons().filter(b=>b.textContent===label).at(-1);
  const click=label=>{const b=button(label);if(!b||b.disabled)throw Error('Missing/disabled '+label);b.click();};
  const field=label=>[...document.querySelectorAll('label')].find(l=>l.textContent.startsWith(label))?.querySelector('input,select,textarea');
  const value=(label,next)=>{const el=field(label);if(!el)throw Error('Missing field '+label);Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,next);el.dispatchEvent(new Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));};
  try {
    await until(()=>field('摘要模型') && document.querySelector('[data-resource=memory-health]'),'Memory settings not loaded');
    if(!text().includes('FAISS / HNSW'))throw Error('Acceleration status missing');
    state.step='save memory controls';
    field('向量语义检索').click();
    value('向量服务 Provider','local-memory'); value('Embedding 模型名','embed-test');
    value('摘要模型','local-memory'); value('摘要触发轮数','2'); value('摘要长度上限','800');
    await wait(100);
    if(!button('建立向量索引').disabled)throw Error('Unsaved settings allowed indexing');
    click('保存'); await until(()=>!button('建立向量索引').disabled,'Settings not saved');
    state.step='index and status';
    click('建立向量索引');
    await until(()=>text().includes('匹配当前向量模型 6 条'),'Vector coverage not updated');
    if(!text().includes('1 个会话摘要'))throw Error('Summary count missing');
    state.step='semantic recall';
    window.dispatchEvent(new CustomEvent('personai:admin-navigate',{detail:'memories'}));
    await until(()=>button('召回试搜'),'Recall entry missing'); click('召回试搜');
    await until(()=>field('对话范围')?.querySelector('option[value="__SESSION__"]'),'Recall scope missing');
    value('对话范围','__SESSION__'); value('要试搜的问题','饮食禁忌'); await wait(100); click('查看召回结果');
    await until(()=>text().includes('1 条会进入提示词'),'Semantic paraphrase did not match');
    if(!text().includes('我对花生过敏'))throw Error('Expected semantic memory missing');
    state.state='complete';
  }catch(error){state.state='failed';state.error=String(error);}
})();
"""


def main():
    temporary = tempfile.TemporaryDirectory(prefix='personai-memory-smoke-')
    os.environ['PERSONAI_DATA_DIR'] = temporary.name
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    from personai.memory import store, summary, vector_index
    from personai.config import atomic_write_json, get_personai_dir
    from personai.provider_client import ModelConfig
    from personai.agent import sessions
    from personai.assistant_identity import ASSISTANT_TARGET_ID
    if not vector_index.available():
        raise SystemExit('Install requirements-memory.txt before this FAISS smoke test.')

    class ModelHandler(BaseHTTPRequestHandler):
        calls = []
        def log_message(self, *_):
            pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.calls.append(self.path)
            if self.path.endswith('/embeddings'):
                vectors = [[1,0,0] if '花生' in t or '饮食禁忌' in t else [0,1,0] for t in body['input']]
                value = {'data': [{'index': i, 'embedding': vector} for i, vector in enumerate(vectors)],
                         'usage': {'prompt_tokens': 20, 'total_tokens': 20}}
            else:
                value = {'choices': [{'message': {'content': '用户对花生过敏；出行预算3000元，待订票。来源 t0。'}, 'finish_reason': 'stop'}],
                         'usage': {'prompt_tokens': 30, 'completion_tokens': 20, 'total_tokens': 50}}
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    model = ThreadingHTTPServer(('127.0.0.1',0),ModelHandler)
    threading.Thread(target=model.serve_forever,daemon=True).start()
    base_url = f'http://127.0.0.1:{model.server_port}/v1'
    atomic_write_json(get_personai_dir() / 'model-providers.json', [{'id':'local-memory','name':'本地测试记忆模型',
        'baseUrl':base_url,'model':'summary-test','enabled':True,'temperature':0}])
    def session(title):
        return sessions.create_session(kind='chat',title=title,workspace_id='memory-smoke',
            agent_target_id=ASSISTANT_TARGET_ID,runtime_kind='chat-api',harness_spec={'conversation':{'channel':'desktop'}})['id']
    source, current = session('原始对话'), session('召回测试')
    for i in range(6):
        store.insert(session_id=source,turn_id=f't{i}',channel='desktop',scope='memory-smoke',created_at='2026-09-28',
            user_text='我对花生过敏' if i==0 else f'出行安排 {i}',assistant_text='已记录')
    assert '3000元' in summary.context(source,config=ModelConfig(base_url,'','summary-test',0))

    from personai.desktop.qt_runtime import prepare_qt_application
    prepare_qt_application()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from personai.admin.desktop import AdminLauncher
    from personai.services import agent_api_service as api
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    service=api.AgentApiService(api.AgentApiSettings(port=port))
    api._default_service=service
    app=QApplication([])
    app.setQuitOnLastWindowClosed(False)
    launcher=AdminLauncher()
    state={'started':False,'pending':False,'finished':False}
    failures=[]
    def finish(error=''):
        if state['finished']:
            return
        state['finished']=True
        timer.stop()
        if error:
            failures.append(error)
        launcher.close()
        service.stop()
        model.shutdown()
        model.server_close()
        QTimer.singleShot(200,app.quit)
    def receive(value):
        state['pending']=False
        result=json.loads(value)
        if result.get('step')!=state.get('step'):
            state['step']=result.get('step')
            print('MEMORY_SMOKE '+str(state['step']),flush=True)
        if result.get('state')=='failed':
            finish(result.get('error','unknown error'))
        elif result.get('state')=='complete':
            finish()
    def poll():
        window=launcher._window
        if window is None or not window._loaded or state['pending']:
            return
        if not state['started']:
            state['started']=True
            window._page.runJavaScript(SCRIPT.replace('__SESSION__',current))
        state['pending']=True
        window._page.runJavaScript('JSON.stringify(window.memorySmoke || {})',receive)
    def watchdog():
        threading.Event().wait(60)
        if not state['finished']:
            print('MEMORY_SMOKE timeout: '+str(state.get('step')),flush=True)
            os._exit(2)
    timer=QTimer()
    timer.setInterval(150)
    timer.timeout.connect(poll)
    timer.start()
    threading.Thread(target=watchdog,daemon=True).start()
    launcher.open('recall')
    app.exec()
    vector_index.clear_cache()
    logging.shutdown()
    temporary.cleanup()
    print('MEMORY_SMOKE '+json.dumps({'ok':not failures,'failures':failures,'modelCalls':ModelHandler.calls}),flush=True)
    return bool(failures)


if __name__=='__main__':
    sys.exit(main())
