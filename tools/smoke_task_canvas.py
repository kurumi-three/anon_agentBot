"""真实 QWebEngine 桌宠空间冒烟。

加载打包后的 ui/dist，通过 QWebChannel 连接 Python Bridge，检查关键 DOM
语义并保存截图。脚本使用 os._exit 结束，避免 Windows 上 WebEngine 子进程
析构拖住命令行冒烟。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--no-sandbox --disable-gpu-sandbox --use-angle=swiftshader "
    "--enable-unsafe-swiftshader",
)
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QT_OPENGL", "software")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--screenshot",
        default=str(ROOT / "ui" / "task-canvas-smoke.png"),
    )
    parser.add_argument("--progress", default="")
    parser.add_argument("--timeout", type=float, default=20.0)
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument("--live-controls", action="store_true",
                        help="Exercise real task controls with a simulated model and temporary data")
    scenarios.add_argument("--tool-evidence", action="store_true",
                        help="Execute fake tools, reopen history, expand and page evidence in the real UI")
    scenarios.add_argument("--task-contract", action="store_true",
                        help="Confirm task requirements through the UI, execute, reload and begin acceptance")
    return parser.parse_args()


def main() -> None:
    args = _arguments()
    screenshot = Path(args.screenshot).resolve()
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    progress = Path(args.progress).resolve() if args.progress else screenshot.with_suffix(".log")
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text("", encoding="utf-8")

    def mark(value: str) -> None:
        with progress.open("a", encoding="utf-8") as stream:
            stream.write(value + "\n")

    mark("arguments")
    data_dir = tempfile.TemporaryDirectory(prefix="personai-space-smoke-")
    os.environ["PERSONAI_DATA_DIR"] = data_dir.name
    mark("temporary-data")
    state = {"attempts": 0, "finished": False, "dialog": False}
    control = {"stage": 0, "sessionId": "", "seen": []}
    control_gate = threading.Event()

    def watchdog() -> None:
        threading.Event().wait(max(1.0, args.timeout))
        if state["finished"]:
            return
        state["finished"] = True
        print(
            "SPACE_SMOKE="
            + json.dumps(
                {
                    "ok": False,
                    "code": 4,
                    "dom": {"error": "timeout"},
                    "screenshot": str(screenshot),
                    "screenshotSaved": False,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        os._exit(4)

    threading.Thread(target=watchdog, daemon=True).start()
    mark("watchdog-started")

    QApplication.setAttribute(
        Qt.ApplicationAttribute.AA_ShareOpenGLContexts,
        True,
    )
    QApplication.setAttribute(
        Qt.ApplicationAttribute.AA_UseSoftwareOpenGL,
        True,
    )
    mark("import-window")
    from personai.task_canvas_window import TaskCanvasWindow

    mark("window-imported")
    app = QApplication(sys.argv)
    mark("app-created")
    from personai.workspace_manager import WorkspaceManager

    if args.task_contract:
        from personai import agent_sessions, agent_evaluation, task_service
        from personai.agent_host import get_agent_host
        from personai.runtimes.chat_api import ChatApiRuntimeAdapter
        from unittest.mock import patch

        def contract_model(messages, **kwargs):
            control['seen'].append(list(messages))
            return '已整理安装步骤和启动说明，未修改源码或删除文件。'
        host = get_agent_host()
        host.register_runtime_adapter(ChatApiRuntimeAdapter(stream_fn=contract_model,
            resolve_default=lambda _: object(), tools_enabled=False), replace=True)
        identity_patch = patch('personai.assistant_identity.build_task_prompt', return_value='Test pet')
        identity_patch.start()

    if args.tool_evidence:
        from unittest.mock import patch
        from personai import agent_sessions, event_bus
        from personai.agent_host import AgentHost, get_agent_host
        from personai.agent_runtime import RuntimeEvents
        from personai.assistant_identity import ASSISTANT_TARGET_ID
        from personai.runtimes.chat_api import ChatApiRuntimeAdapter
        from personai.tools.registry import ToolRegistry
        from personai.tools.types import ChatCompletionResult, ToolCall, ToolSpec

        completed = threading.Event()
        registry = ToolRegistry()
        registry.register(ToolSpec(name="smoke_read", description="Read fake notes without disk effects",
            parameters={}, handler=lambda _: "读取成功：这是一条来自工具的实际测试结果。"))
        def tool_model(messages, **kwargs):
            control["seen"].append(list(messages))
            if len(control["seen"]) == 1:
                return ChatCompletionResult(tool_calls=[
                    ToolCall(f"call-{i}", "smoke_read", {"path": f"notes-{i}.md", "token": "test-secret"})
                    for i in range(105)
                ])
            return ChatCompletionResult(content="已读取测试资料，执行记录已保存。")

        host = get_agent_host()
        host.register_runtime_adapter(ChatApiRuntimeAdapter(complete_fn=tool_model,
            stream_fn=lambda *_a, **_k: "unused", resolve_default=lambda _: object(), tools_enabled=True), replace=True)
        with patch("personai.tools.registry.get_default_registry", return_value=registry), \
             patch("personai.assistant_identity.build_task_prompt", return_value="Test pet"):
            run = host.start_agent(ASSISTANT_TARGET_ID, kind="task", content="读取测试资料并保存执行记录",
                events=RuntimeEvents(on_finished=lambda _: completed.set()))
            control["sessionId"] = run["sessionId"]
            if not completed.wait(12):
                raise RuntimeError("Tool evidence execution timed out")
        # No event replay: the window below must query persisted history.
        host.clear_runtime_bindings()
        event_bus.get_event_bus().clear_history()
        import personai.agent_host as host_module
        host_module._default_host = AgentHost()

    if args.live_controls:
        from personai import agent_sessions, event_bus
        from personai.agent_host import get_agent_host
        from personai.assistant_identity import ASSISTANT_TARGET_ID
        from personai.runtimes.chat_api import ChatApiRuntimeAdapter

        def simulated_model(messages, **kwargs):
            control["seen"].append([dict(message) for message in messages])
            if len(control["seen"]) == 1:
                if not control_gate.wait(15):
                    raise RuntimeError("Smoke control request did not arrive")
                return "初步整理结果"
            return "已按补充要求整理：只保留最近一年的资料。"

        event_bus.subscribe(
            lambda event: control_gate.set()
            if event.get("payload", {}).get("command", {}).get("command_type") == "pause" else None,
            event_types={"agent.command.created"},
        )
        host = get_agent_host()
        host.register_runtime_adapter(ChatApiRuntimeAdapter(
            stream_fn=simulated_model, resolve_default=lambda _: object(), tools_enabled=False,
        ), replace=True)
        run = host.start_agent(ASSISTANT_TARGET_ID, kind="task", content="整理资料")
        control["sessionId"] = run["sessionId"]

    window = TaskCanvasWindow(WorkspaceManager())
    mark("window-created")
    window.view.loadStarted.connect(lambda: mark("load-started"))
    window.view.loadProgress.connect(lambda value: mark(f"load-progress:{value}"))
    window.view.loadFinished.connect(lambda ok: mark(f"load-finished:{ok}"))
    window.view.page().renderProcessTerminated.connect(
        lambda status, code: mark(f"render-terminated:{status}:{code}")
    )
    window.show()
    mark("window-shown")

    def finish(code: int, payload: object) -> None:
        if state["finished"]:
            return
        state["finished"] = True
        control_gate.set()
        if args.live_controls:
            host.cancel_session(control["sessionId"])
        saved = False
        if code == 0:
            saved = window.grab().save(str(screenshot))
        output = {
            "ok": code == 0,
            "code": code,
            "dom": payload,
            "screenshot": str(screenshot),
            "screenshotSaved": saved,
        }
        print(
            "SPACE_SMOKE=" + json.dumps(output, ensure_ascii=False),
            flush=True,
        )
        # Windows WebEngine teardown can hang; never leave a smoke GUI alive.
        cleanup_timeout = threading.Timer(3.0, lambda: os._exit(code))
        cleanup_timeout.daemon = True
        cleanup_timeout.start()
        try:
            window._teardown_web()
        except Exception:  # noqa: BLE001
            pass
        logging.shutdown()
        data_dir.cleanup()
        os._exit(code)

    def poll() -> None:
        state["attempts"] += 1
        expression = """
        (() => {
          const text = document.body?.innerText || '';
          return JSON.stringify({
            ready: Boolean(document.querySelector('.app-shell')),
            brand: document.querySelector('.brand')?.textContent?.trim() || '',
            subtitle: document.querySelector('.brand-sub')?.textContent?.trim() || '',
            summary: document.querySelector('.summary')?.textContent?.trim() || '',
            hasAddHelper: [...document.querySelectorAll('button')].some(b => b.textContent.trim() === '新增帮手'),
            hasAssistant: text.includes('我的桌宠'),
            hasDialog: Boolean(document.querySelector('[role="dialog"]')),
            hasMemberChoices: Boolean(document.querySelector('.member-chips')),
            canSubmit: Boolean(document.querySelector('.dialog-actions button:not(:disabled)')),
            hasPrivateChat: text.includes('私聊'),
            hasCoordinatorPersona: text.includes('协调器'),
            hasLiveInput: Boolean(document.querySelector('.composer textarea')),
            hasTargetSelect: Boolean(document.querySelector('.composer select')),
            hasPause: [...document.querySelectorAll('.composer button')].some(b => b.textContent.includes('暂停')),
            hasResume: [...document.querySelectorAll('.composer button')].some(b => b.textContent.includes('继续执行')),
            pausedHint: text.includes('已暂停。可以先补充要求'),
            hasRevisedResult: text.includes('已按补充要求整理'),
            hasApplied: text.includes('已应用'),
            evidenceToggle: document.querySelector('.tool-evidence-toggle')?.textContent || '',
            evidenceRows: document.querySelectorAll('.tool-execution').length,
            evidenceExpanded: Boolean(document.querySelector('.tool-execution[open]')),
            evidenceResult: text.includes('读取成功：这是一条来自工具的实际测试结果。'),
            evidenceSecret: text.includes('test-secret'),
            evidenceLoadMore: [...document.querySelectorAll('.tool-evidence-list button')].some(b => b.textContent.includes('加载更早')),
            contractVisible: Boolean(document.querySelector('.task-contract-panel')),
            contractExpanded: Boolean(document.querySelector('.task-contract-panel[open]')),
            originalCriteria: text.includes('执行前确认的验收条件') && text.includes('包含安装步骤') && text.includes('包含启动说明'),
            bodyLength: text.length,
            href: location.href
          });
        })()
        """

        def received(value: object) -> None:
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            if isinstance(value, dict) and value.get("ready") and (
                "已连接" in str(value.get("summary") or "")
                or ((args.live_controls or args.tool_evidence or args.task_contract) and control["stage"] > 0)
            ):
                if args.task_contract:
                    check_task_contract(value)
                    return
                if args.tool_evidence:
                    check_tool_evidence(value)
                    return
                if args.live_controls:
                    check_live_controls(value)
                    return
                valid = (
                    value.get("brand") == "桌宠空间"
                    and "委托与工作动态" in str(value.get("subtitle") or "")
                    and not bool(value.get("hasAddHelper"))
                    and bool(value.get("hasAssistant"))
                    and not bool(value.get("hasPrivateChat"))
                    and not bool(value.get("hasCoordinatorPersona"))
                    and int(value.get("bodyLength") or 0) > 20
                )
                if not valid:
                    finish(2, value)
                    return
                if not state["dialog"]:
                    state["dialog"] = True
                    window.view.page().runJavaScript("document.querySelector('.topbar .toolbar-btn.primary').click()")
                    QTimer.singleShot(300, fill_dialog)
                    return
                valid = value.get("hasDialog") and not value.get("hasMemberChoices") and value.get("canSubmit")
                QTimer.singleShot(300, lambda: finish(0 if valid else 2, value))
                return
            if state["attempts"] >= 50:
                finish(3, value)
                return
            QTimer.singleShot(250, poll)

        window.view.page().runJavaScript(expression, received)

    def check_task_contract(dom: dict) -> None:
        if control['stage'] == 0:
            control['stage'] = 1
            window.view.page().runJavaScript("document.querySelector('.topbar .toolbar-btn.primary').click()")
        elif control['stage'] == 1 and dom.get('hasDialog'):
            control['stage'] = 2
            window.view.page().runJavaScript("""
            (() => {
              const set = (el, value) => {
                const proto = el.tagName === 'INPUT' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
                Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
                el.dispatchEvent(new Event('input', { bubbles: true }));
              };
              set(document.querySelector('.dialog input'), '整理项目使用文档');
              document.querySelector('.task-confirmation summary').click();
              const fields = document.querySelectorAll('.task-confirmation textarea');
              set(fields[0], '只处理 docs 目录');
              set(fields[1], '不改源码，不删除原文件');
              set(fields[2], ['包含安装步骤', '包含启动说明'].join(String.fromCharCode(10)));
            })()
            """)
        elif control['stage'] == 2 and dom.get('canSubmit'):
            control['stage'] = 3
            def submit_confirmed() -> None:
                # DOM updates can precede the compositor frame captured by grab().
                window.grab().save(str(screenshot.with_stem(screenshot.stem + '-confirmation')))
                window.view.page().runJavaScript("document.querySelector('.dialog-actions button').click()")
                QTimer.singleShot(250, poll)
            QTimer.singleShot(600, submit_confirmed)
            return
        elif control['stage'] == 3 and dom.get('contractVisible') and dom.get('originalCriteria'):
            sessions = agent_sessions.list_sessions()
            if not sessions or sessions[0]['status'] != 'completed':
                QTimer.singleShot(250, poll)
                return
            control['sessionId'] = sessions[0]['id']
            spec = agent_sessions.get_harness_spec(control['sessionId'])
            expected = {'scope': '只处理 docs 目录', 'constraints': '不改源码，不删除原文件',
                        'acceptanceCriteria': ['包含安装步骤', '包含启动说明']}
            contract_text = json.dumps(control['seen'], ensure_ascii=False)
            control['savedVerified'] = (spec.get('taskContract') == expected
                and task_service.list_tasks()[0].get('taskContract') == expected
                and all(text in contract_text for text in [expected['scope'], expected['constraints'], *expected['acceptanceCriteria']]))
            control['stage'] = 4
            window.view.page().runJavaScript("""
                [...document.querySelectorAll('.eval-card button')].find(b => b.textContent.trim() === '开始验收').click()
            """)
        elif control['stage'] == 4:
            record = agent_evaluation.get(control['sessionId'])
            if record:
                control['acceptanceVerified'] = [item['label'] for item in record['criteria']] == ['包含安装步骤', '包含启动说明']
                control['stage'] = 5
                window.view.reload()
        elif control['stage'] == 5 and dom.get('contractVisible'):
            control['stage'] = 6
            window.view.page().runJavaScript("document.querySelector('.task-contract-panel summary').click()")
        elif control['stage'] == 6 and dom.get('contractExpanded'):
            valid = control.get('savedVerified') and control.get('acceptanceVerified') and len(control['seen']) == 1
            control['stage'] = 7
            QTimer.singleShot(400, lambda: finish(0 if valid else 2, {**dom,
                'savedVerified': control.get('savedVerified'), 'acceptanceVerified': control.get('acceptanceVerified'),
                'reloaded': True, 'modelRequests': len(control['seen'])}))
            return
        QTimer.singleShot(250, poll)

    def check_tool_evidence(dom: dict) -> None:
        if control["stage"] == 0 and "105" in str(dom.get("evidenceToggle")):
            control["stage"] = 1
            window.view.page().runJavaScript("document.querySelector('.tool-evidence-toggle').click()")
        elif control["stage"] == 1 and dom.get("evidenceRows") == 100:
            control["stage"] = 2
            window.view.page().runJavaScript("document.querySelector('.tool-execution summary').click()")
        elif control["stage"] == 2 and dom.get("evidenceExpanded"):
            if not dom.get("evidenceResult") or dom.get("evidenceSecret"):
                finish(2, dom)
                return
            control["stage"] = 3
            window.view.page().runJavaScript("""
                [...document.querySelectorAll('.tool-evidence-list button')].find(b => b.textContent.includes('加载更早')).click()
            """)
        elif control["stage"] == 3 and dom.get("evidenceRows") == 105:
            control["stage"] = 4
            window.view.page().runJavaScript("document.querySelector('.tool-execution summary').click()")
        elif control["stage"] == 4 and dom.get("evidenceExpanded"):
            valid = (not dom.get("evidenceLoadMore") and not dom.get("evidenceSecret")
                     and dom.get("evidenceResult") and len(control["seen"]) == 2)
            control["stage"] = 5
            QTimer.singleShot(400, lambda: finish(0 if valid else 2,
                {**dom, "historyWithoutEventReplay": True, "modelRequests": len(control["seen"])}))
            return
        QTimer.singleShot(250, poll)

    def check_live_controls(dom: dict) -> None:
        session_id = control["sessionId"]
        session = agent_sessions.get_session(session_id)
        commands = agent_sessions.list_session_commands(session_id)
        if control["stage"] == 0 and dom.get("hasLiveInput") and dom.get("hasPause"):
            control["stage"] = 1
            window.view.page().runJavaScript("""
            (() => {
              const input = document.querySelector('.composer textarea');
              Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, '只保留最近一年的资料');
              input.dispatchEvent(new Event('input', { bubbles: true }));
            })()
            """)
            QTimer.singleShot(200, lambda: window.view.page().runJavaScript(
                "document.querySelector('.composer form').requestSubmit()"))
        elif control["stage"] == 1 and any(c["command_type"] == "append_instruction" for c in commands):
            control["stage"] = 2
            window.view.page().runJavaScript("""
                [...document.querySelectorAll('.composer button')].find(b => b.textContent.includes('暂停')).click()
            """)
        elif control["stage"] == 2 and session["status"] == "paused" and dom.get("pausedHint"):
            control["stage"] = 3
            control["pausedVerified"] = (
                dom.get("hasLiveInput") and dom.get("hasResume") and not dom.get("hasTargetSelect")
                and any(c["command_type"] == "append_instruction" and c["status"] == "pending" for c in commands)
                and len(control["seen"]) == 1
            )
            def capture_paused_and_resume():
                # WebEngine DOM callbacks can precede compositor presentation.
                window.grab().save(str(screenshot.with_stem(screenshot.stem + "-paused")))
                window.view.page().runJavaScript("""
                    [...document.querySelectorAll('.composer button')].find(b => b.textContent.includes('继续执行')).click()
                """)
            QTimer.singleShot(400, capture_paused_and_resume)
        elif control["stage"] == 3 and session["status"] == "completed" and dom.get("hasRevisedResult"):
            valid = (
                control.get("pausedVerified") and dom.get("hasApplied")
                and len(control["seen"]) == 2
                and control["seen"][1][-1]["content"] == "只保留最近一年的资料"
                and len(commands) == 3 and all(c["status"] == "completed" for c in commands)
            )
            control["stage"] = 4
            payload = {**dom, "pausedVerified": control.get("pausedVerified"),
                       "modelRequests": len(control["seen"]),
                       "commands": [c["status"] for c in commands]}
            QTimer.singleShot(400, lambda: finish(0 if valid else 2, payload))
            return
        QTimer.singleShot(250, poll)

    def fill_dialog() -> None:
        # Exercise React's real input handler without sending a model request.
        window.view.page().runJavaScript("""
        (() => {
          const input = document.querySelector('.dialog input');
          if (!input) return;
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '整理资料');
          input.dispatchEvent(new Event('input', { bubbles: true }));
        })()
        """)
        QTimer.singleShot(300, poll)

    QTimer.singleShot(300, poll)
    app.exec()
    finish(5, {"error": "event_loop_exited"})


if __name__ == "__main__":
    main()
