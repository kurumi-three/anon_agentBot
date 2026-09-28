"""Verify application exit while the real Web admin is open, using isolated data.

Runs each scenario in a separate Qt process without a pet model or microphone.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
SCENARIOS = ('visible', 'hidden', 'reopened', 'loading', 'tray')


def run_child(scenario):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    os.environ['QT_OPENGL'] = 'software'
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = '--disable-gpu'
    os.environ['PERSONAI_DECISION_ENABLED'] = '0'
    from personai.desktop.qt_runtime import prepare_qt_application
    prepare_qt_application()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from shiboken6 import isValid
    from personai.services import agent_api_service as api
    from personai.desktop.tray import TrayController

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    service = api.AgentApiService(api.AgentApiSettings(port=port))
    api._default_service = service
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    pet = QWidget()  # No desktop pet, rendering or speech services are started.
    pet.show()
    tray = TrayController(pet)
    tray.quit_requested.connect(app.quit)
    launcher = tray._admin_launcher
    state = {'scenario': scenario, 'cleanupCount': 0, 'failures': []}
    refs = []

    def cleanup():
        state['cleanupCount'] += 1
        try:
            tray.shutdown()
            service.stop()
            if service.running or any(isValid(obj) for obj in refs):
                state['failures'].append('API or WebEngine survived shutdown')
        except Exception as exc:
            state['failures'].append(type(exc).__name__ + ': ' + str(exc))

    def fail(message):
        state['failures'].append(message)
        app.exit(1)

    def request_quit():
        # Only one normal quit request; no app.exit retry can mask rejection.
        state['requestedAt'] = time.monotonic()
        if scenario == 'tray':
            tray._request_quit()
        else:
            app.quit()  # Same entry as the desktop pet's context menu.
        QTimer.singleShot(2000, lambda: fail('Normal quit was ignored'))

    def poll():
        window = launcher._window
        if window is None or not window._loaded:
            return
        timer.stop()
        refs.extend([window._page, window._view, window._profile])
        try:
            if scenario in {'hidden', 'reopened'}:
                assert window.close(), 'Admin window vetoed close'
                assert not window.isVisible()
                assert all(isValid(obj) for obj in refs), 'Closing discarded the page'
            if scenario == 'reopened':
                window.open_url(window._target.toString())
                assert window.isVisible() and window._view is refs[1]
            if scenario == 'loading':
                window._view.loadStarted.connect(lambda: QTimer.singleShot(0, request_quit))
                window._view.reload()
            else:
                QTimer.singleShot(100, request_quit)
        except Exception as exc:
            fail(type(exc).__name__ + ': ' + str(exc))

    app.aboutToQuit.connect(cleanup)
    timer = QTimer()
    timer.setInterval(50)
    timer.timeout.connect(poll)
    timer.start()
    QTimer.singleShot(12000, lambda: fail('Admin page did not become ready'))
    launcher.open()
    code = app.exec()
    if state['cleanupCount'] != 1 or 'requestedAt' not in state:
        state['failures'].append('Normal quit did not complete its cleanup')
    state['exitSeconds'] = round(time.monotonic() - state.pop('requestedAt', time.monotonic()), 3)
    state['ok'] = not code and not state['failures']
    logging.shutdown()
    print('ADMIN_EXIT ' + json.dumps(state, ensure_ascii=True), flush=True)
    # Production also exits here to avoid Chromium global-destructor hangs;
    # window/API cleanup above must have run before a scenario can pass.
    os._exit(0 if state['ok'] else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        if not args.scenario:
            parser.error('--child requires --scenario')
        run_child(args.scenario)
    failed = False
    for scenario in (args.scenario,) if args.scenario else SCENARIOS:
        with tempfile.TemporaryDirectory(prefix='personai-admin-exit-') as temporary:
            env = {**os.environ, 'PERSONAI_DATA_DIR': temporary, 'PYTHONDONTWRITEBYTECODE': '1'}
            try:
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), '--child', '--scenario', scenario],
                    env=env, capture_output=True, timeout=20,
                )
                output = result.stdout.decode('utf-8', errors='replace')
                reports = [line for line in output.splitlines() if line.startswith('ADMIN_EXIT ')]
                ok = result.returncode == 0 and len(reports) == 1 and json.loads(reports[0][11:])['ok']
                if reports:
                    print('\n'.join(reports), flush=True)
                if not ok:
                    print(output + result.stderr.decode('utf-8', errors='replace'), flush=True)
                    print('ADMIN_EXIT failed: ' + scenario, flush=True)
                    failed = True
            except subprocess.TimeoutExpired:
                print('ADMIN_EXIT timed out: ' + scenario, flush=True)
                failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
