"""Exercise the real standalone admin window with isolated data and local API.

Run with the project Python; no model API, microphone or desktop pet is used.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_OPENGL', 'software')
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--screenshot', default='')
    parser.add_argument('--plugin-screenshot', default='')
    args = parser.parse_args()
    temporary = tempfile.TemporaryDirectory(prefix='personai-admin-smoke-')
    os.environ['PERSONAI_DATA_DIR'] = temporary.name
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    from personai.desktop.qt_runtime import prepare_qt_application
    prepare_qt_application()
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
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
    failures = []
    state = {'step': 0, 'pending': False, 'finished': False}
    pages = ['overview', 'logs', 'usage', 'capabilities', 'vision', 'speech',
             'appearance', 'recall', 'qq', 'projects', 'packs', 'plugins', 'data', 'diagnostics',
             'decision', 'behavior', 'execution', 'permissions', 'pet', 'system', 'workspace', 'memory', 'models']
    from personai.admin.desktop import PAGES
    backup = Path(temporary.name) / 'download.zip'
    saved = patch('personai.admin.window.QFileDialog.getSaveFileName', return_value=(str(backup), ''))
    saved.start()
    refs = []

    def fail(message):
        failures.append(message)
        finish()

    def finish():
        if state['finished']:
            return
        state['finished'] = True
        timer.stop()
        if launcher._window is not None:
            refs.extend([launcher._window._page, launcher._window._view, launcher._window._profile])
        launcher.close()
        if any(isValid(obj) for obj in refs):
            failures.append('WebEngine objects survived shutdown')
        service.stop()
        if service.running:
            failures.append('API did not stop')
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QTimer.singleShot(300, app.quit)

    def watchdog():
        threading.Event().wait(60)
        print('ADMIN_SMOKE timeout at step ' + str(state['step']) + ', page index ' + str(state.get('page_index')), flush=True)
        os._exit(2)

    def result(value):
        state['pending'] = False
        try:
            data = json.loads(value)
            if state.get('reported_step') != state['step']:
                state['reported_step'] = state['step']
                print('ADMIN_SMOKE step ' + str(state['step']) + ', page index ' + str(state.get('page_index')), flush=True)
            step = state['step']
            window = launcher._window
            if step == 0 and data['page'] == 'settings' and data['controls']:
                assert data['hash'] == ''
                assert data['navLabels'] == ['模型', '桌宠', '记忆', '插件市场', '工作区', '系统']
                assert '自动提取长期记忆' not in data['text']
                assert '学习对话习惯' not in data['text']
                assert window.parent() is None
                assert window._profile.isOffTheRecord()
                state['window'] = window
                state['view'] = window._view
                if args.screenshot:
                    assert window.grab().save(args.screenshot)
                launcher.open('speech')
                state['step'] = 1
            elif step == 1 and data['page'] == 'speech' and data['controls']:
                window._page.runJavaScript("document.querySelector('input:not([type=checkbox])').value='draft-check'; window.adminSmokeMarker=42")
                assert window.close(), 'Admin window vetoed the close request'
                assert not window.isVisible()
                launcher.open()
                state['step'] = 2
            elif step == 2 and window.isVisible():
                assert window is state['window'] and window._view is state['view']
                assert data['draft'] == 'draft-check' and data['marker'] == 42
                window.showMinimized()
                launcher.open()
                state['step'] = 3
            elif step == 3 and not window.isMinimized():
                launcher.open('memories')
                state['step'] = 4
            elif step == 4 and data['page'] == 'memories':
                assert data['marker'] == 42, 'Harness navigation reloaded the page'
                launcher.open('data')
                state['step'] = 5
            elif step == 5 and data['page'] == 'data' and data['backup']:
                window._page.runJavaScript("[...document.querySelectorAll('button')].find(b=>b.textContent==='下载备份').click()")
                state['step'] = 6
            elif step == 6 and backup.is_file() and zipfile.is_zipfile(backup):
                state['step'] = 7
                state['page_index'] = 0
                launcher.open(pages[0])
            elif step == 7 and data['page'] == PAGES[pages[state['page_index']]] and data['ready']:
                assert not data['error'], 'Management page error: ' + data['page']
                if data['page'] in {'vision', 'speech', 'recall'}:
                    assert '[object Object]' not in data['optionValues'], 'Invalid default model option'
                if data['page'] == 'decision':
                    assert '允许显式调用本地模型' in data['text']
                    assert '启动时预热' not in data['text']
                if data['page'] == 'recall':
                    assert '自动提取长期记忆' in data['text'] and '学习对话习惯' in data['text']
                if data['page'] == 'permissions':
                    assert '联网搜索与网页读取' in data['text'] and '系统通知' not in data['text']
                if data['page'] == 'behavior':
                    assert '系统通知' in data['text'] and '联网搜索与网页读取' not in data['text']
                if data['page'] == 'execution':
                    assert '自动验收' in data['text'] and '定时任务' in data['text']
                assert data['navLabels'] == ['模型', '桌宠', '记忆', '插件市场', '工作区', '系统']
                state['page_index'] += 1
                if state['page_index'] == len(pages):
                    state['step'] = 8
                    launcher.open('plugins')
                else:
                    launcher.open(pages[state['page_index']])
            elif step == 8 and data['page'] == 'plugins' and data['ready']:
                assert data['pluginCards'] == 1, 'Bundled catalog missing'
                assert '人设' not in data['navLabels'], 'Retired persona page remains'
                if args.plugin_screenshot:
                    assert window.grab().save(args.plugin_screenshot)
                window._page.runJavaScript("document.querySelector('.plugin-card button.primary').click()")
                state['step'] = 9
            elif step == 9 and '插件已安装' in data['text']:
                window._page.runJavaScript("[...document.querySelectorAll('.tabs button')].find(b=>b.textContent==='已安装').click()")
                state['step'] = 10
            elif step == 10 and '已停用' in data['text'] and not data['busy']:
                window._page.runJavaScript("[...document.querySelectorAll('.plugin-card button')].find(b=>b.textContent==='启用').click()")
                state['step'] = 11
            elif step == 11 and data['dialog']:
                window._page.runJavaScript("document.querySelector('dialog button.primary').click()")
                state['step'] = 12
            elif step == 12 and '已启用' in data['cardText'] and not data['busy']:
                assert '1 个已发现工具' in data['cardText'], 'Plugin tools not discovered'
                window._page.runJavaScript("[...document.querySelectorAll('.plugin-card button')].find(b=>b.textContent==='停用').click()")
                state['step'] = 13
            elif step == 13 and '已停用' in data['cardText'] and not data['busy']:
                window._page.runJavaScript("window.confirm=()=>true; [...document.querySelectorAll('.plugin-card button')].find(b=>b.textContent==='卸载').click()")
                state['step'] = 14
            elif step == 14 and not data['pluginCards'] and '尚无匹配' in data['text'] and not data['busy']:
                assert not data['error'], 'Plugin lifecycle UI reported an error'
                launcher.open('recall')
                state['step'] = 15
            elif step == 15 and data['page'] == 'recall' and data['ready']:
                window._page.runJavaScript("const label=[...document.querySelectorAll('label')].find(l=>l.textContent.includes('自动提取长期记忆')); label.querySelector('input').click();")
                state['step'] = 16
            elif step == 16 and data['page'] == 'recall' and data['memoryEnabled'] is False:
                window._page.runJavaScript("document.querySelector('[data-admin-page] button.primary').click()")
                state['step'] = 17
            elif step == 17 and data['ready'] and '已保存' in data['text']:
                from personai.config import load_app_config
                assert load_app_config()['autoMemoryEnabled'] is False
                window._page.runJavaScript("document.querySelector('nav button[data-section=models]').click()")
                state['step'] = 18
            elif step == 18 and data['page'] == 'settings' and data['ready']:
                assert '自动提取长期记忆' not in data['text']
                window._page.runJavaScript("document.querySelector('nav button[data-section=memory]').click()")
                state['step'] = 19
            elif step == 19 and data['page'] == 'recall' and data['ready']:
                assert data['memoryEnabled'] is False, 'Memory setting did not persist after tab navigation'
                window._page.runJavaScript("document.querySelector('button[data-page=memories]').focus(); document.querySelector('button[data-page=memories]').dispatchEvent(new KeyboardEvent('keydown', {key:'End', bubbles:true}))")
                state['step'] = 20
            elif step == 20 and data['page'] == 'packs' and data['ready']:
                assert data['activeSection'] == 'memory'
                finish()
        except Exception as exc:
            fail(type(exc).__name__ + ': ' + str(exc))

    def poll():
        window = launcher._window
        if state['pending'] or window is None or not window._loaded:
            return
        state['pending'] = True
        window._page.runJavaScript("JSON.stringify({page:new URLSearchParams(location.search).get('page'),hash:location.hash,controls:document.querySelectorAll('input,select').length,draft:document.querySelector('input:not([type=checkbox])')?.value,marker:window.adminSmokeMarker,backup:[...document.querySelectorAll('button')].some(b=>b.textContent==='下载备份'),ready:!!document.querySelector('section.panel, .log-view, .memory-list')&&!document.body.textContent.includes('正在读取'),error:!!document.querySelector('[role=alert]'),optionValues:[...document.querySelectorAll('option')].map(o=>o.value),codingToggle:[...document.querySelectorAll('label')].some(l=>l.textContent.includes('启用编码委托')&&l.querySelector('input[type=checkbox]')),text:document.body.textContent,cardText:[...document.querySelectorAll('.plugin-card')].map(c=>c.textContent).join(' '),pluginCards:document.querySelectorAll('.plugin-card').length,dialog:!!document.querySelector('dialog[open]'),busy:document.body.textContent.includes('正在处理插件操作'),navLabels:[...document.querySelectorAll('nav button')].map(b=>b.textContent),activeSection:document.querySelector('nav button.active')?.dataset.section,memoryEnabled:[...document.querySelectorAll('label')].find(l=>l.textContent.includes('自动提取长期记忆'))?.querySelector('input')?.checked})", result)

    timer = QTimer()
    timer.setInterval(150)
    timer.timeout.connect(poll)
    timer.start()
    threading.Thread(target=watchdog, daemon=True).start()
    launcher.open('models')
    app.exec()
    saved.stop()
    logging.shutdown()
    temporary.cleanup()
    print('ADMIN_SMOKE ' + json.dumps({'ok': not failures, 'step': state['step'], 'failures': failures}), flush=True)
    sys.exit(bool(failures))


if __name__ == '__main__':
    main()
