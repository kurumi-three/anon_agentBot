"""Real WebEngine checks for project, pack, backup, usage and QQ pages."""
from __future__ import annotations

import argparse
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
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_OPENGL', 'software')
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')

JOURNEY = r"""
(async () => {
  const state = window.resourceSmoke = {state:'running', step:'start'};
  const text = () => document.body.textContent;
  const buttons = selector => [...document.querySelectorAll(selector || 'button')];
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, message) => {
    const deadline = Date.now()+12000;
    while (!fn()) { if (Date.now()>deadline) throw new Error(message); await wait(80); }
  };
  const click = (label, selector) => {
    const button = buttons(selector).find(b=>b.textContent === label);
    if (!button || button.disabled) throw new Error('Missing/disabled button: '+label);
    button.click();
  };
  const value = (selector, content) => {
    const element = document.querySelector(selector);
    if (!element) throw new Error('Missing field: '+selector);
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set.call(element, content);
    element.dispatchEvent(new Event(element.tagName==='SELECT' ? 'change' : 'input', {bubbles:true}));
  };
  const ready = () => !text().includes('正在读取') && !text().includes('完成后会自动更新');
  const go = async (label, key) => {
    state.step = label;
    const groups = {projects:'workspace', packs:'memory', data:'system', usage:'models', qq:'system', decision:'models', diagnostics:'system'};
    document.querySelector('nav button[data-section="'+groups[key]+'"]').click();
    await until(()=>document.querySelector('button[data-page="'+key+'"]'), 'Page tab missing: '+key);
    document.querySelector('button[data-page="'+key+'"]').click();
    await until(()=>document.querySelector('[data-resource="'+(key==='data'?'backup':key)+'"]') && ready(), 'Page did not load: '+label);
    if (document.querySelector('pre.json-view') || text().includes('"revision":')) throw new Error('Raw resource JSON remains: '+label);
  };
  try {
    await until(()=>buttons('nav button').length, 'Navigation did not load');
    if (buttons('nav button').map(b=>b.textContent).join('|') !== '模型|桌宠|记忆|插件市场|工作区|系统') throw new Error('Unexpected top-level navigation');
    await go('项目','projects');
    if (!text().includes('测试项目甲')) throw new Error('Seeded project missing');
    click('登记项目');
    await until(()=>document.querySelector('dialog[open]'), 'Project form missing');
    value('dialog input[maxlength="200"]','测试项目乙');
    value('dialog input[maxlength="4000"]',__SECOND_PATH__);
    await wait(100); click('登记','dialog button');
    await until(()=>!document.querySelector('dialog[open]') && text().includes('测试项目乙') && ready(), 'Project was not added');
    let row = [...document.querySelectorAll('.resource-row')].find(r=>r.textContent.includes('测试项目乙'));
    [...row.querySelectorAll('button')].find(b=>b.textContent==='设为当前项目').click();
    await until(()=>[...document.querySelectorAll('.resource-row')].some(r=>r.textContent.includes('测试项目乙')&&r.querySelector('.status-badge')?.textContent==='当前项目')&&ready(), 'Active project not switched');
    row = [...document.querySelectorAll('.resource-row')].find(r=>r.textContent.includes('测试项目乙'));
    [...row.querySelectorAll('button')].find(b=>b.textContent==='移除登记').click();
    await until(()=>document.querySelector('dialog[open]'), 'Remove confirmation missing');
    click('移除登记','dialog button');
    await until(()=>!document.querySelector('dialog[open]')&&!text().includes('测试项目乙')&&ready(), 'Project not removed');
    await go('知识包','packs');
    if (!text().includes('回归知识包') || !text().includes('1 份资料')) throw new Error('Knowledge details missing');
    click('停用','[data-resource="packs"] button');
    await until(()=>text().includes('已停用')&&ready(), 'Pack toggle failed');
    click('启用','[data-resource="packs"] button');
    await until(()=>text().includes('已启用')&&ready(), 'Pack reenable failed');
    await go('备份','data');
    if (!buttons().some(b=>b.textContent==='下载备份') || text().includes('总占用') || text().includes('清空')) throw new Error('Backup page was not simplified');
    await go('诊断','diagnostics');
    if (!text().includes('本机管理服务') || !text().includes('项目文件监听') || !text().includes('屏幕感知')) throw new Error('Diagnostic cards missing');
    if (text().includes('[object Object]')) throw new Error('Unrendered object in page');
    if (document.querySelector('[role=alert]')) throw new Error('Unexpected diagnostic error');
    state.state='complete';
  } catch (error) { state.state='failed'; state.error=String(error); }
})();
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--screenshot', default='')
    args = parser.parse_args()
    temporary = tempfile.TemporaryDirectory(prefix='personai-resource-smoke-')
    root = Path(temporary.name)
    os.environ['PERSONAI_DATA_DIR'] = str(root / 'data')
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    os.environ['NO_PROXY'] = '127.0.0.1,localhost,::1'
    from personai import workspaces
    from personai.config import atomic_write_json, get_personai_dir
    first, second = root / 'project-a', root / 'project-b'
    first.mkdir(); second.mkdir()
    (first / 'sample.txt').write_text('before\n', 'utf-8')
    project = workspaces.add_workspace(str(first), '测试项目甲')
    pack = get_personai_dir() / 'packs' / 'smoke-pack'
    atomic_write_json(pack / 'pack.json', {'id':'smoke-pack', 'name':'回归知识包', 'version':'1.0', 'enabled':True, 'description':'界面测试资料', 'keywords':['回归']})
    (pack / 'knowledge').mkdir()
    (pack / 'knowledge' / 'notes.md').write_text('# 测试资料\n内容', 'utf-8')
    from personai.desktop.qt_runtime import prepare_qt_application
    prepare_qt_application()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from personai.admin.desktop import AdminLauncher
    from personai.services import agent_api_service as api
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    service = api.AgentApiService(api.AgentApiSettings(port=port))
    api._default_service = service
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    launcher = AdminLauncher()
    state = {'started':False, 'finished':False, 'pending':False}
    failures = []

    def finish(error=''):
        if state['finished']:
            return
        state['finished'] = True
        timer.stop()
        if error:
            failures.append(error)
        if args.screenshot and launcher._window:
            launcher._window.grab().save(args.screenshot)
        launcher.close()
        service.stop()
        QTimer.singleShot(200, app.quit)

    def result(value):
        state['pending'] = False
        try:
            result = json.loads(value)
            if result.get('step') != state.get('step'):
                state['step'] = result.get('step')
                print('RESOURCE_SMOKE ' + str(result.get('step')), flush=True)
            if result.get('state') == 'failed':
                finish(result.get('error', 'unknown failure'))
            elif result.get('state') == 'complete':
                assert (first / 'sample.txt').read_text('utf-8') == 'before\n'
                assert second.is_dir(), 'Removing registration deleted project files'
                assert len(workspaces.list_workspaces()) == 1
                assert workspaces.get_active()['id'] == project['id']
                assert not (get_personai_dir() / 'reset-request.json').exists()
                finish()
        except Exception as exc:
            finish(type(exc).__name__ + ': ' + str(exc))

    def poll():
        window = launcher._window
        if window is None or not window._loaded or state['pending']:
            return
        if not state['started']:
            state['started'] = True
            window._page.runJavaScript(JOURNEY.replace('__SECOND_PATH__', json.dumps(str(second))))
        state['pending'] = True
        window._page.runJavaScript('JSON.stringify(window.resourceSmoke || {})', result)

    def watchdog():
        threading.Event().wait(60)
        if not state['finished']:
            print('RESOURCE_SMOKE timeout: ' + str(state.get('step')), flush=True)
            os._exit(2)

    timer = QTimer()
    timer.setInterval(150)
    timer.timeout.connect(poll)
    timer.start()
    threading.Thread(target=watchdog, daemon=True).start()
    launcher.open('projects')
    app.exec()
    logging.shutdown()
    temporary.cleanup()
    print('RESOURCE_SMOKE ' + json.dumps({'ok':not failures, 'failures':failures}), flush=True)
    return bool(failures)


if __name__ == '__main__':
    sys.exit(main())
