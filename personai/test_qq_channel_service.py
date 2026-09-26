"""Real loopback OneBot WebSocket tests with a fake model/QQ server only."""
import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import Mock

try:
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
except ImportError as exc:
    raise unittest.SkipTest('Optional QQ transport requires websockets >= 15') from exc

from personai.qq_channel import QQSettings, QQStore
from personai.services.qq_channel_service import OneBotConnection, OneBotError, QQChannelService, local_connector


class QQTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_interrupts_reconnect_backoff(self):
        attempted = asyncio.Event()
        calls = []
        @asynccontextmanager
        async def unavailable(*args, **kwargs):
            calls.append(True)
            attempted.set()
            raise OSError('local gateway unavailable')
            yield  # pragma: no cover - async context manager protocol
        with tempfile.TemporaryDirectory() as temp:
            service = QQChannelService(host=Mock())
            config = QQSettings(True, bot_id='1234567', owner_id='7654321', token='local-testing-token')
            task = asyncio.create_task(service._main(config, QQStore(Path(temp)/'db'), unavailable))
            try:
                await asyncio.wait_for(attempted.wait(), 2)
                self.assertEqual(service.status()['state'], 'reconnecting')
                service._async_stop.set()
                await asyncio.wait_for(task, 1)
                self.assertEqual(len(calls), 1)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_redirect_is_not_followed_with_channel_token(self):
        calls = []
        async def target(socket):
            calls.append(True)
            await socket.close()
        async with serve(target, '127.0.0.1', 0) as destination:
            port = destination.sockets[0].getsockname()[1]
            def redirect(connection, request):
                response = connection.respond(302, 'redirect')
                response.headers['Location'] = f'ws://127.0.0.1:{port}/'
                return response
            async with serve(target, '127.0.0.1', 0, process_request=redirect) as server:
                url = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'
                from websockets.exceptions import InvalidStatus
                with self.assertRaises(InvalidStatus):
                    async with local_connector()(url, additional_headers={'Authorization':'Bearer test-secret'}, proxy=None):
                        pass
        self.assertEqual(calls, [])

    async def test_echo_auth_identity_filter_and_wire_text(self):
        seen = []
        headers = []
        async def handler(socket):
            headers.append(socket.request.headers.get('Authorization'))
            async for raw in socket:
                request = json.loads(raw)
                seen.append(request)
                if request['action'] == 'get_login_info':
                    await socket.send(json.dumps({'echo':request['echo'], 'status':'ok', 'retcode':0, 'data':{'user_id':1234567}}))
                    await asyncio.sleep(0.03)
                    for peer in [1111111, 7654321]:
                        await socket.send(json.dumps({'post_type':'message','message_type':'private', 'self_id':1234567,
                            'user_id':peer, 'message_id':1, 'message':[{'type':'text','data':{'text':'hi'}}]}))
                else:
                    await socket.send(json.dumps({'echo':request['echo'], 'status':'ok', 'retcode':0, 'data':{'message_id':42}}))
        async with serve(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = QQSettings(True, f'ws://127.0.0.1:{port}', '1234567','7654321','a-test-token-value')
            async with connect(settings.url, additional_headers={'Authorization':'Bearer '+settings.token}, proxy=None) as socket:
                inbox = asyncio.Queue(maxsize=2)
                channel = OneBotConnection(socket, settings, inbox)
                reader = asyncio.create_task(channel.read())
                try:
                    self.assertEqual((await channel.call('get_login_info', {}))['user_id'], 1234567)
                    channel.verified = True
                    message = await asyncio.wait_for(inbox.get(), 2)
                    self.assertEqual(message.peer_id, '7654321')
                    self.assertTrue(inbox.empty())
                    result = await channel.call('send_private_msg', {'user_id':7654321,
                        'message':[{'type':'text','data':{'text':'[CQ:image,file=private]'}}]})
                    self.assertEqual(result['message_id'], 42)
                finally:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
        self.assertEqual(headers, ['Bearer a-test-token-value'])
        self.assertEqual(seen[-1]['params']['message'][0]['type'], 'text')

    async def test_timeout_disconnect_fail_pending_without_hanging(self):
        class Socket:
            async def send(self, raw): pass
        channel = OneBotConnection(Socket(), QQSettings(), asyncio.Queue())
        with self.assertRaises(TimeoutError):
            await channel.call('no-response', {}, timeout=0.02)
        self.assertFalse(channel.pending)

    async def test_sender_does_not_retry_unknown_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            store = QQStore(Path(temp)/'qq.db')
            settings = QQSettings(True, bot_id='1234567',owner_id='7654321')
            store.enqueue(settings.bot_id, settings.owner_id, 'reply', 'hi')
            class Channel:
                calls = 0
                async def call(self, *args):
                    self.calls += 1
                    raise TimeoutError()
            channel = Channel()
            service = QQChannelService()
            with self.assertRaises(TimeoutError):
                await service._send(channel, store, settings, asyncio.Event())
            self.assertEqual(channel.calls, 1)
            self.assertIsNone(store.pending(settings.bot_id, settings.owner_id))
            self.assertEqual(service.status()['error'], 'delivery_unconfirmed')

    async def test_real_reconnect_dedups_request_and_sends_final(self):
        connections, calls, replies = [], [], []
        completed = asyncio.Event()
        event = {'post_type':'message','message_type':'private','self_id':1234567,'user_id':7654321,
                 'message_id':99,'message':[{'type':'text','data':{'text':'你好'}}]}
        async def handler(socket):
            connections.append(1)
            this_connection = len(connections)
            async for raw in socket:
                request = json.loads(raw)
                if request['action'] == 'get_login_info':
                    await socket.send(json.dumps({'echo':request['echo'],'status':'ok','retcode':0,'data':{'user_id':1234567}}))
                    await asyncio.sleep(0.03)
                    await socket.send(json.dumps(event))
                    await socket.send(json.dumps(event))
                else:
                    replies.append(request['params']['message'])
                    await socket.send(json.dumps({'echo':request['echo'],'status':'ok','retcode':0,'data':{'message_id':11}}))
                    if this_connection == 1:
                        await socket.close()
                if this_connection >= 2:
                    completed.set()
        host = Mock()
        def start(*args, **kwargs):
            calls.append(kwargs['content'])
            kwargs['events'].on_message('你好，我是桌宠。')
            kwargs['events'].on_finished('completed')
            return {'sessionId':'bound','turnId':'turn'}
        host.start_agent.side_effect = start
        with tempfile.TemporaryDirectory() as temp:
            store = QQStore(Path(temp)/'qq.db')
            async with serve(handler,'127.0.0.1',0) as server:
                config = QQSettings(True, f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}',
                                    '1234567','7654321','local-testing-token')
                service = QQChannelService(host=host)
                task = asyncio.create_task(service._main(config, store, connect))
                try:
                    await asyncio.wait_for(completed.wait(), 5)
                    await asyncio.sleep(0.1)
                    self.assertGreaterEqual(len(connections), 2)
                    self.assertEqual(calls, ['你好'])
                    self.assertEqual(len(replies), 1)
                finally:
                    service._async_stop.set()
                    await asyncio.wait_for(task, 3)

    async def test_mismatched_bot_refuses_ingress(self):
        async def handler(socket):
            raw = json.loads(await socket.recv())
            await socket.send(json.dumps({'echo':raw['echo'],'status':'ok','retcode':0,'data':{'user_id':9999999}}))
            await socket.wait_closed()
        host = Mock()
        with tempfile.TemporaryDirectory() as temp:
            async with serve(handler,'127.0.0.1',0) as server:
                config = QQSettings(True, f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}',
                                    '1234567','7654321','local-testing-token')
                service = QQChannelService(host=host)
                await asyncio.wait_for(service._main(config, QQStore(Path(temp)/'db'), connect), 3)
                self.assertEqual(service.status()['error'], 'bot_mismatch')
                host.start_agent.assert_not_called()


class QQServiceLifecycleTest(unittest.TestCase):
    def test_disabled_never_loads_secret_or_opens_store(self):
        loader = Mock(return_value=QQSettings())
        factory = Mock()
        service = QQChannelService(settings_loader=loader, store_factory=factory)
        service._run()
        loader.assert_called_once_with(with_token=False)
        factory.assert_not_called()
        self.assertEqual(service.status()['state'], 'disabled')


if __name__ == '__main__':
    unittest.main()
