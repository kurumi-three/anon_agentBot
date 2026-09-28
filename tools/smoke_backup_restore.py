"""Real WebEngine upload/confirmation and restart-time restore in temporary data."""
from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_OPENGL', 'software')
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')

JOURNEY = r"""
(async () => {
  const state = window.restoreSmoke = {state:'running', step:'loading'};
  const panel = () => document.querySelector('[data-resource="restore"]');
  const buttons = () => [...(panel()?.querySelectorAll('button') || [])];
  const button = label => buttons().find(b=>b.textContent===label);
  const wait = ms => new Promise(resolve=>setTimeout(resolve,ms));
  const until = async (fn, message) => {
    const end=Date.now()+12000;
    while(!fn()) { if(Date.now()>end) throw Error(message); await wait(60); }
  };
  const click = label => {
    const b=button(label); if(!b || b.disabled) throw Error('Missing/disabled: '+label); b.click();
  };
  const choose = bytes => {
    const input=panel().querySelector('input[type=file]');
    const data=new DataTransfer(); data.items.add(new File([bytes], 'smoke.zip', {type:'application/zip'}));
    input.files=data.files; input.dispatchEvent(new Event('change',{bubbles:true}));
  };
  const preview = async bytes => {
    choose(bytes); await wait(80); click('检查备份');
    await until(()=>panel().querySelector('input[type=checkbox]'), 'Preview did not appear');
    if(!button('安排下次启动恢复')?.disabled) throw Error('Missing explicit confirmation');
  };
  const schedule = async () => {
    panel().querySelector('input[type=checkbox]').click(); await wait(80);
    click('安排下次启动恢复');
    await until(()=>panel().textContent.includes('已安排恢复'), 'Not scheduled');
    if(!panel().querySelector('input[type=file]').disabled) throw Error('Pending upload was enabled');
  };
  try {
    await until(()=>panel() && !panel().querySelector('input[type=file]').disabled, 'Page did not load');
    state.step='invalid upload';
    choose('invalid zip'); await wait(80); click('检查备份');
    await until(()=>panel().textContent.includes('备份无法读取'), 'Invalid backup error missing');
    const bytes=Uint8Array.from(atob('__ZIP__'),c=>c.charCodeAt(0));
    state.step='preview and changed selection';
    await preview(bytes);
    panel().querySelector('input[type=checkbox]').click(); await wait(80);
    choose(bytes); await wait(80);
    if(button('安排下次启动恢复')) throw Error('Changed file retained old confirmation');
    await preview(bytes);
    state.step='schedule and cancel';
    await schedule(); click('取消恢复');
    await until(()=>panel().textContent.includes('已取消恢复'), 'Not cancelled');
    state.step='schedule for restart';
    await preview(bytes); await schedule();
    state.state='complete';
  } catch(error) { state.state='failed'; state.error=String(error); }
})();
"""


def main():
    temporary = tempfile.TemporaryDirectory(prefix='personai-restore-smoke-')
    root = Path(temporary.name)
    os.environ['PERSONAI_DATA_DIR'] = str(root / 'data')
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    os.environ['NO_PROXY'] = '127.0.0.1,localhost,::1'
    from personai.config import atomic_write_json, get_personai_dir
    from personai.data_manager import export_backup
    from personai.backups import restore
    config = get_personai_dir() / 'app-config.json'
    atomic_write_json(config, {'voiceEnabled': False, 'smokeMarker': 'backup'})
    archive = export_backup(root / 'source.zip')
    encoded = base64.b64encode(archive.read_bytes()).decode('ascii')
    atomic_write_json(config, {'voiceEnabled': True, 'smokeMarker': 'current'})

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
    state = {'started': False, 'finished': False, 'pending': False}
    failures = []

    def finish(error=''):
        if state['finished']:
            return
        state['finished'] = True
        timer.stop()
        if error:
            failures.append(error)
        launcher.close()
        service.stop()
        QTimer.singleShot(200, app.quit)

    def result(value):
        state['pending'] = False
        try:
            current = json.loads(value)
            if current.get('step') != state.get('step'):
                state['step'] = current.get('step')
                print('RESTORE_SMOKE ' + str(state['step']), flush=True)
            if current.get('state') == 'failed':
                finish(current.get('error', 'unknown failure'))
            elif current.get('state') == 'complete':
                assert json.loads(config.read_text('utf-8'))['smokeMarker'] == 'current'
                assert restore.status()['state'] == 'pending'
                finish()
        except Exception as exc:
            finish(type(exc).__name__ + ': ' + str(exc))

    def poll():
        window = launcher._window
        if window is None or not window._loaded or state['pending']:
            return
        if not state['started']:
            state['started'] = True
            window._page.runJavaScript(JOURNEY.replace('__ZIP__', encoded))
        state['pending'] = True
        window._page.runJavaScript('JSON.stringify(window.restoreSmoke || {})', result)

    def watchdog():
        threading.Event().wait(60)
        if not state['finished']:
            print('RESTORE_SMOKE timeout: ' + str(state.get('step')), flush=True)
            os._exit(2)

    timer = QTimer()
    timer.setInterval(150)
    timer.timeout.connect(poll)
    timer.start()
    threading.Thread(target=watchdog, daemon=True).start()
    launcher.open('data')
    app.exec()
    if not failures:
        from personai.app import acquire_instance_lock
        lock = acquire_instance_lock(get_personai_dir())
        assert lock is not None
        try:
            token_path = get_personai_dir() / 'agent-api-token'
            before_token = token_path.read_bytes()
            assert restore.apply_pending_restore()['state'] == 'completed'
            assert json.loads(config.read_text('utf-8'))['smokeMarker'] == 'backup'
            assert token_path.read_bytes() == before_token
            with zipfile.ZipFile(restore.rollback_archive()) as previous:
                assert json.loads(previous.read('app-config.json'))['smokeMarker'] == 'current'
        finally:
            lock.unlock()
    logging.shutdown()
    temporary.cleanup()
    print('RESTORE_SMOKE ' + json.dumps({'ok': not failures, 'failures': failures}), flush=True)
    return bool(failures)


if __name__ == '__main__':
    sys.exit(main())
