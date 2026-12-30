"""Hermetic tests of the stdio server in an isolated Python process."""
import json
from pathlib import Path
import select
import subprocess
import sys
import unittest


ENGINE = Path(__file__).resolve().parents[1]
SERVER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from mcp_stdio import serve
calls = 0
def call(name, arguments):
    global calls
    calls += 1
    print('private debug: /secret/path')
    print('private diagnostic: /secret/path', file=sys.stderr)
    mode = arguments.get('simulate')
    if mode == 'value':
        raise ValueError('private message /secret/path')
    if mode == 'unexpected':
        raise RuntimeError('private message /secret/path')
    if mode == 'invalid':
        return {'bad': object()}
    if mode == 'large':
        return {'text': 'x' * (5 * 1024 * 1024)}
    return {'called': name, 'input': arguments, 'calls': calls}

serve([{'name': 'echo', 'description': '合成测试', 'inputSchema': {'type': 'object'},
        'internal': '/secret/path'}], call)
'''
CMD = [sys.executable, '-I', '-B', '-c', SERVER, str(ENGINE)]


def req(method, rid=1, **params):
    return {'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params}


def init(version='2025-11-25'):
    return req('initialize', 0, protocolVersion=version, capabilities={},
               clientInfo={'name': 'fixture', 'version': '1'})


def notification(method, **params):
    return {'jsonrpc': '2.0', 'method': method, 'params': params}


READY = notification('notifications/initialized')


def wire(*items):
    return b''.join((x if isinstance(x, bytes) else json.dumps(x, ensure_ascii=False).encode())
                    + b'\n' for x in items)


class StdioTest(unittest.TestCase):
    def exchange(self, *items):
        proc = subprocess.run(CMD, input=wire(*items), capture_output=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b'')
        self.assertNotIn(b'/secret/path', proc.stdout)
        self.assertNotIn(b'Traceback', proc.stdout)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        for r in replies:
            self.assertEqual(r['jsonrpc'], '2.0')
            self.assertIn('id', r)
            self.assertNotEqual('result' in r, 'error' in r)
        return replies

    def test_initialize_list_call_and_ping(self):
        value = {'中文': '第一行\n第二行'}
        hello, listing, reply, ping = self.exchange(
            init(), READY, req('tools/list', 'items'),
            req('tools/call', 'reply', name='echo', arguments=value), req('ping', 27))
        self.assertEqual(hello['id'], 0)
        self.assertEqual(hello['result']['capabilities'], {'tools': {'listChanged': False}})
        self.assertEqual(hello['result']['serverInfo']['name'], 'open-pa-go')
        self.assertEqual(listing['id'], 'items')
        self.assertEqual(listing['result']['tools'], [
            {'name': 'echo', 'description': '合成测试', 'inputSchema': {'type': 'object'}}])
        self.assertEqual(reply['id'], 'reply')
        result = reply['result']
        self.assertFalse(result['isError'])
        self.assertEqual(result['content'][0]['type'], 'text')
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        self.assertEqual(result['structuredContent'], {'called': 'echo', 'input': value, 'calls': 1})
        self.assertEqual(ping, {'jsonrpc': '2.0', 'id': 27, 'result': {}})

    def test_version_negotiation(self):
        for version in ['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25', 'unknown']:
            with self.subTest(version=version):
                hello, called = self.exchange(init(version), READY, req('tools/call', name='echo'))
                negotiated = '2025-11-25' if version == 'unknown' else version
                self.assertEqual(hello['result']['protocolVersion'], negotiated)
                self.assertEqual('structuredContent' in called['result'], negotiated >= '2025-06-18')
                self.assertEqual(json.loads(called['result']['content'][0]['text'])['input'], {})

    def test_lifecycle(self):
        res = self.exchange(READY, req('ping'), req('tools/list'), req('initialize'), init(),
                            req('tools/call', name='echo'), init(), READY, req('tools/list'))
        self.assertEqual(res[0]['result'], {})
        self.assertEqual(res[1]['error']['code'], -32002)
        self.assertEqual(res[2]['error']['code'], -32602)
        self.assertIn('result', res[3])
        self.assertEqual(res[4]['error']['code'], -32002)
        self.assertEqual(res[5]['error']['code'], -32600)
        self.assertIn('tools', res[6]['result'])

    def test_notifications_and_protocol_errors_never_execute(self):
        res = self.exchange(init(), READY, notification('tools/call', name='echo'),
                            notification('notifications/cancelled', requestId=17),
                            notification('ping'), notification('unknown'),
                            {'jsonrpc': '2.0', 'id': 'response', 'result': {}},
                            req('unknown'), req('tools/list', cursor='bogus'),
                            req('tools/call', name='other'), req('tools/call', name=[]),
                            req('tools/call', name='echo', arguments=None),
                            req('tools/call', name='echo', task={}),
                            req('tools/call', name='echo', _meta=1), req('tools/call', name='echo'))
        self.assertEqual([r['error']['code'] for r in res[1:-1]], [-32601] + [-32602] * 6)
        self.assertEqual(res[-1]['result']['structuredContent']['calls'], 1)

    def test_errors_are_redacted_and_server_recovers(self):
        res = self.exchange(init(), READY, *[
            req('tools/call', mode, name='echo', arguments={'simulate': mode})
            for mode in ('value', 'unexpected', 'invalid', 'large')], req('ping'))
        for r in res[1:-1]:
            self.assertTrue(r['result']['isError'])
            self.assertNotIn('structuredContent', r['result'])
        self.assertEqual(res[-1]['result'], {})

    def test_malformed_frames(self):
        res = self.exchange(b'{', b'\xff', b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e9999}',
                            b'"\\ud800"', b'[' * 2000 + b']' * 2000, {}, [], True,
                            req('ping', True), req('ping', None), req('ping', 1.5),
                            dict(req('ping'), params=[]), req('ping', 22))
        self.assertEqual([r['error']['code'] for r in res[:-1]],
                         [-32700] * 7 + [-32600] * 6 + [-32602])
        self.assertEqual(res[-1]['id'], 22)

    def test_oversize_line_is_drained_not_executed(self):
        huge = b' ' * (2 * 1024 * 1024 + 2) + wire(req('tools/call', name='echo')).strip()
        _, error, real = self.exchange(init(), READY, huge, req('tools/call', name='echo'))
        self.assertEqual(error['error']['code'], -32700)
        self.assertIsNone(error['id'])
        self.assertEqual(real['result']['structuredContent']['calls'], 1)

    def test_empty_eof(self):
        self.assertEqual(self.exchange(), [])

    def test_interactive_flush_before_eof(self):
        with subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(wire(init()))
                proc.stdin.flush()
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertEqual(json.loads(proc.stdout.readline())['id'], 0)
                stdout, stderr = proc.communicate(wire(READY, req('ping', 'next')), timeout=5)
                self.assertEqual(json.loads(stdout)['id'], 'next')
                self.assertEqual(stderr, b'')
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()


if __name__ == '__main__':
    unittest.main(verbosity=2)
