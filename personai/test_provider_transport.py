from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import select
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from personai.provider_transport import post, stream, RequestCancelled, RequestDeadlineExceeded


class TransportTests(unittest.TestCase):
    def setUp(self):
        client_class = httpx.AsyncClient
        self.enterContext(patch('personai.provider_transport.httpx.AsyncClient',
                                side_effect=lambda **kw: client_class(trust_env=False, verify=False, **kw)))
        self.received = threading.Event()
        self.closed = threading.Event()
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                owner.received.set()
                if self.path == '/stream':
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    self.wfile.write(b'data: first\n\n')
                    self.wfile.flush()
                end = time.monotonic() + 4
                while time.monotonic() < end:
                    ready, _, _ = select.select([self.connection], [], [], .05)
                    if ready and not self.connection.recv(1024):
                        owner.closed.set()
                        return
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_cancel_blocked_post_closes_connection(self):
        stop = threading.Event()
        timer = threading.Timer(.4, stop.set)
        timer.start()
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        with self.assertRaises(RequestCancelled):
            post(self.url + '/blocked', headers={}, json={}, timeout=10, should_stop=stop.is_set)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertTrue(self.received.is_set())
        self.assertTrue(self.closed.wait(1))

    def test_cancel_stalled_stream_closes_connection_and_producer(self):
        stop = threading.Event()
        with self.assertRaises(RequestCancelled):
            with stream('POST', self.url + '/stream', headers={}, json={}, timeout=10, should_stop=stop.is_set) as response:
                iterator = response.iter_text()
                self.assertIn('first', next(iterator))
                timer = threading.Timer(.15, stop.set)
                timer.start()
                self.addCleanup(timer.cancel)
                next(iterator)
        self.assertTrue(self.closed.wait(1))
        self.assertFalse(any(t.name == 'provider-http-stream' and t.is_alive() for t in threading.enumerate()))

    def test_total_deadline_interrupts_silent_server(self):
        start = time.monotonic()
        with self.assertRaises(RequestDeadlineExceeded):
            post(self.url + '/blocked', headers={}, json={}, timeout=10, deadline=time.monotonic() + .35)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertTrue(self.closed.wait(1))

    def test_cancel_before_connect_sends_nothing(self):
        with self.assertRaises(RequestCancelled):
            post(self.url + '/blocked', headers={}, json={}, timeout=10, should_stop=lambda: True)
        self.assertFalse(self.received.is_set())

    def test_tool_loop_cancel_or_deadline_does_not_fallback_or_execute_tools(self):
        from functools import partial
        from unittest.mock import Mock
        from personai.provider_client import ModelConfig, complete_chat_result
        from personai.tools.loop import run_tool_loop_with_fallback
        from personai.tools.registry import ToolRegistry
        from personai.tools.types import ToolSpec
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                self.closed.clear()
                self.received.clear()
                stop = threading.Event()
                handler, fallback = Mock(), Mock()
                registry = ToolRegistry()
                registry.register(ToolSpec(name='test_tool', description='test',
                    parameters={'type': 'object', 'properties': {}}, handler=handler))
                if cancel:
                    timer = threading.Timer(.2, stop.set)
                    timer.start()
                    self.addCleanup(timer.cancel)
                complete = partial(complete_chat_result,
                    config=ModelConfig(self.url, '', 'local-test', 0),
                    timeout=5 if cancel else .2, should_stop=stop.is_set)
                with self.assertRaises(RequestCancelled if cancel else RequestDeadlineExceeded):
                    run_tool_loop_with_fallback([{'role': 'user', 'content': 'test'}],
                        registry=registry, complete_fn=complete, stream_fn=None,
                        plain_stream=fallback, max_rounds=3, should_stop=stop.is_set)
                self.assertTrue(self.received.is_set())
                self.assertTrue(self.closed.wait(1))
                handler.assert_not_called()
                fallback.assert_not_called()

    def test_leaving_stream_context_early_closes_connection_and_worker(self):
        with stream('POST', self.url + '/stream', headers={}, json={}, timeout=10) as response:
            self.assertIn('first', next(response.iter_text()))
        self.assertTrue(self.closed.wait(1))
        self.assertFalse(any(t.name == 'provider-http-stream' and t.is_alive() for t in threading.enumerate()))

    def test_stream_deadline_closes_connection_after_first_chunk(self):
        with self.assertRaises(RequestDeadlineExceeded):
            with stream('POST', self.url + '/stream', headers={}, json={}, timeout=.3) as response:
                chunks = response.iter_text()
                self.assertIn('first', next(chunks))
                next(chunks)
        self.assertTrue(self.closed.wait(1))
        self.assertFalse(any(t.name == 'provider-http-stream' and t.is_alive() for t in threading.enumerate()))
