"""Synchronous MCP tools server. UTF-8 JSON-RPC, one message per stdio line.

The host owns tool selection, schema/business validation and user authorization.
No host discovery, transport logging, network, filesystem or background service.
"""
from contextlib import redirect_stderr, redirect_stdout
import json
import re
import sys


VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
MAX_LINE_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 4 * MAX_LINE_BYTES
_NAME = re.compile(r'[A-Za-z0-9_.-]{1,128}')


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _integer(value):
    # Do not depend on the interpreter's configurable decimal conversion limit.
    if len(value) > 640:
        raise ValueError('integer too large')
    return int(value)


def _parse(line):
    msg = json.loads(line.decode('utf-8'), object_pairs_hook=_object, parse_int=_integer)
    pending = [(msg, 0)]
    while pending:
        value, depth = pending.pop()
        if depth > 64:
            raise ValueError('JSON nesting too deep')
        if isinstance(value, (dict, list)):
            children = value.values() if isinstance(value, dict) else value
            pending.extend((child, depth + 1) for child in children
                           if isinstance(child, (dict, list)))
    # Reject unpaired surrogate escapes, NaN, Infinity and overflowing floats.
    _encode(msg)
    return msg


def _error(code, message, request_id=None):
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}


def _success(request_id, result):
    return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def _catalog(tools):
    catalog = {}
    for tool in tools:
        name = tool.get('name')
        schema = tool.get('inputSchema')
        if (not isinstance(name, str) or not _NAME.fullmatch(name) or name in catalog
                or not isinstance(tool.get('description'), str)
                or not isinstance(schema, dict) or schema.get('type') != 'object'):
            raise ValueError('Invalid MCP tool descriptor')
        # Expose only the three public fields, never application-side metadata.
        catalog[name] = {key: tool[key] for key in ('name', 'description', 'inputSchema')}
    return _parse(_encode(catalog))


class _Discard:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


def _invoke(call, name, arguments, version):
    # stdout is the transport, not a log sink. Do not echo exception details.
    with redirect_stdout(_Discard()), redirect_stderr(_Discard()):
        try:
            value = call(name, arguments)
        except ValueError:
            message = 'Tool request rejected. Check arguments and permissions.'
        except Exception:
            message = 'Tool execution failed. Check local state before retrying.'
        else:
            try:
                if not isinstance(value, dict):
                    raise TypeError
                raw = _encode(value)
                if len(raw) > MAX_REPLY_BYTES:
                    raise ValueError
                result = {'content': [{'type': 'text', 'text': raw.decode('utf-8')}],
                          'isError': False}
                if version >= '2025-06-18':
                    result['structuredContent'] = _parse(raw)
                return result
            except (TypeError, ValueError, OverflowError, RecursionError):
                message = 'Tool result unavailable. Check local state before retrying.'
    return {'content': [{'type': 'text', 'text': message}], 'isError': True}


class _Session:
    def __init__(self, tools, call):
        self.catalog = _catalog(tools)
        self.call = call
        self.version = None
        self.ready = False

    def dispatch(self, msg):
        if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0':
            return _error(-32600, 'Invalid Request')
        if 'method' not in msg and ('result' in msg or 'error' in msg):
            return None  # Never respond to responses.
        method = msg.get('method')
        if not isinstance(method, str) or 'result' in msg or 'error' in msg:
            return _error(-32600, 'Invalid Request')
        params = msg.get('params', {})
        valid = isinstance(params, dict) and isinstance(params.get('_meta', {}), dict)
        if 'id' not in msg:
            if valid and method == 'notifications/initialized' and self.version:
                self.ready = True
            return None  # In particular, never execute a tools/call notification.
        rid = msg['id']
        if type(rid) not in (int, str):
            return _error(-32600, 'Invalid Request')
        if not valid:
            return _error(-32602, 'Invalid params', rid)
        if method == 'ping':
            return _success(rid, {})
        if method == 'initialize':
            if self.version is not None:
                return _error(-32600, 'Session already initialized', rid)
            client = params.get('clientInfo')
            version = params.get('protocolVersion')
            if (not isinstance(version, str) or not version.strip()
                    or not isinstance(params.get('capabilities'), dict)
                    or not isinstance(client, dict)
                    or not all(isinstance(client.get(k), str) and client[k].strip()
                               for k in ('name', 'version'))):
                return _error(-32602, 'Invalid params', rid)
            self.version = version if version in VERSIONS else VERSIONS[0]
            return _success(rid, {
                'protocolVersion': self.version,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'open-pa-go', 'version': '1.0.0-dev'},
            })
        if not self.ready:
            return _error(-32002, 'Server not initialized', rid)
        if method == 'tools/list':
            if 'cursor' in params:
                return _error(-32602, 'Invalid cursor', rid)
            return _success(rid, {'tools': list(self.catalog.values())})
        if method == 'tools/call':
            name = params.get('name')
            arguments = params.get('arguments', {})
            if (not isinstance(name, str) or name not in self.catalog
                    or not isinstance(arguments, dict) or 'task' in params):
                return _error(-32602, 'Unknown tool or invalid params', rid)
            return _success(rid, _invoke(self.call, name, arguments, self.version))
        return _error(-32601, 'Method not found', rid)


def serve(tools, call):
    """Serve a fixed list of tools until EOF; call(name, arguments) returns a dict.

    The callback must be synchronous, must not write to OS descriptors directly,
    and must only return data the client is permitted to receive.
    """
    session = _Session(tools, call)
    reader, writer = sys.stdin.buffer, sys.stdout.buffer
    try:
        while True:
            line = reader.readline(MAX_LINE_BYTES + 1)
            if not line:
                return
            if len(line) > MAX_LINE_BYTES:
                # Drain this frame in bounded chunks. Its suffix is not a new RPC.
                while line and not line.endswith(b'\n'):
                    line = reader.readline(MAX_LINE_BYTES + 1)
                reply = _error(-32700, 'Input line too large')
            else:
                try:
                    msg = _parse(line)
                except (ValueError, RecursionError, OverflowError):
                    reply = _error(-32700, 'Parse error')
                else:
                    try:
                        reply = session.dispatch(msg)
                    except Exception:
                        reply = _error(-32603, 'Internal error')
            if reply is None:
                continue
            data = _encode(reply)
            if len(data) > MAX_REPLY_BYTES:
                data = _encode(_error(-32603, 'Reply too large', reply['id']))
            writer.write(data + b'\n')
            writer.flush()
    except (BrokenPipeError, ConnectionResetError):
        return
