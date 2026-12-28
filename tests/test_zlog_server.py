import sys
from pathlib import Path
import os
import uuid
import shutil
import zmq
import unittest
from unittest.mock import patch
import pytest

THIS_DIR = Path(__file__).absolute().parent

# Add project root to import path
PROJECT_ROOT = THIS_DIR.parent
if PROJECT_ROOT not in [Path(s).absolute() for s in sys.path]:
    sys.path.insert(0, str(PROJECT_ROOT))

from zprocess.zlog.server import (
    ZMQLogServer,
    FileHandler,
    ERR_INVALID_COMMAND,
    ERR_WRONG_NUM_ARGS,
    ERR_BAD_ENCODING,
    RotatingFileHandler,
    TimedRotatingFileHandler,
)


@pytest.mark.parametrize('handler_class', [
    FileHandler, RotatingFileHandler, TimedRotatingFileHandler,
])
@pytest.mark.parametrize('prefix, options, encoding, errors', [
    pytest.param(None, {}, 'utf8', 'strict', id='new'),
    pytest.param(b'caf\xc3\xa9\n', {}, 'utf8', 'strict', id='utf8-append'),
    pytest.param(b'caf\xe9\n', {}, 'ascii', 'backslashreplace', id='legacy-append'),
    pytest.param(
        b'x' * (64 * 1024) + b'\xe9\n',
        {},
        'ascii',
        'backslashreplace',
        id='large-legacy-append',
    ),
    pytest.param(
        'café\n'.encode('utf-16-le'),
        {'encoding': 'utf-16-le'},
        'utf-16-le',
        'strict',
        id='explicit-encoding',
    ),
])
def test_unicode_log_message(tmp_path, handler_class, prefix, options, encoding, errors):
    path = tmp_path / 'zlog.log'
    if prefix is not None:
        path.write_bytes(prefix)
    builtin_open = open

    def open_with_legacy_locale(path, mode, encoding, **kwargs):
        if encoding in (None, 'locale'):
            encoding = 'cp1252'
        return builtin_open(path, mode, encoding=encoding, **kwargs)

    with (
        patch('builtins.open', open_with_legacy_locale),
        patch('zprocess.zlog.server.os.open', wraps=os.open) as probe,
        patch('zprocess.zlog.server.logger', create=True),
    ):
        handler = handler_class(path, **options)
        try:
            probe.assert_not_called()
            handler.log(b'client', '1 μA')
        finally:
            handler.close()

    if prefix is None or options or len(prefix) > 64 * 1024:
        probe.assert_not_called()
    expected = ('1 μA' + os.linesep).encode(encoding, errors)
    assert path.read_bytes() == (prefix or b'') + expected


def test_rotated_log_starts_in_utf8(tmp_path):
    path = tmp_path / 'zlog.log'
    legacy = b'caf\xe9\n'
    path.write_bytes(legacy)

    with patch('zprocess.zlog.server.logger', create=True):
        handler = RotatingFileHandler(path, maxBytes=len(legacy), backupCount=1)
        try:
            handler.log(b'client', '1 μA')
        finally:
            handler.close()

    assert (tmp_path / 'zlog.log.1').read_bytes() == legacy
    assert path.read_bytes() == ('1 μA' + os.linesep).encode('utf8')


class Client(object):
    """Context manager for a mock client"""

    def __init__(self, testcase, port, filepath):
        context = zmq.Context.instance()
        self.sock = context.socket(zmq.DEALER)
        self.port = port
        self.filepath = filepath
        self.client_id = uuid.uuid4().hex.encode('utf8')
        self.testcase = testcase

    def __enter__(self):
        self.sock.connect('tcp://127.0.0.1:%d' % self.port)
        return self

    def send(self, msg, *args, **kwargs):
        return self.sock.send_multipart([b'', msg], *args, **kwargs)

    def send_multipart(self, msg, *args, **kwargs):
        return self.sock.send_multipart([b''] + msg, *args, **kwargs)

    def recv(self, *args, **kwargs):
        response = self.sock.recv_multipart(*args, **kwargs)
        self.testcase.assertEqual(response[0], b'')
        self.testcase.assertEqual(len(response), 2)
        return response[1]

    def recv_multipart(self, *args, **kwargs):
        response = self.sock.recv_multipart(*args, **kwargs)
        self.testcase.assertEqual(response[0], b'')
        return response[1:]

    def poll(self, *args, **kwargs):
        return self.sock.poll(*args, **kwargs)

    def assertReceived(self, response):
        self.testcase.assertEqual(self.recv(), response)

    def assertNoResponse(self):
        self.testcase.assertEqual(self.poll(100, zmq.POLLIN), 0)

    def __exit__(self, *args, **kwargs):
        self.sock.close()


class ZLogServerTests(unittest.TestCase):
    def setUp(self):
        # Run the server on a random port on localhost:
        self.server = ZMQLogServer(
            bind_address='tcp://127.0.0.1',
            handler_class=RotatingFileHandler,
            handler_kwargs={'maxBytes': 256, 'backupCount': 3},
            silent=True,
        )
        self.server.run_in_thread()
        self.port = self.server.port

    def tearDown(self):
        self.server.stop()
        self.server = None
        self.port = None
        if os.path.exists('testdir'):
            if os.name == 'posix':
                os.system('chmod +w testdir')
            shutil.rmtree('testdir')

    def client(self, filepath):
        return Client(self, self.port, filepath)

    def test_hello(self):
        with self.client(None) as client:
            client.send(b'hello')
            client.assertReceived(b'hello')

    def test_protocol(self):
        with self.client(None) as client:
            client.send(b'protocol')
            client.assertReceived(b'1.0.0')

    def test_bad_request(self):
        with self.client(None) as client:
            # Bad command:
            client.send(b'not a command')
            client.assertReceived(ERR_INVALID_COMMAND)

            # Bad num args for check_access:
            client.send_multipart([b'check_access', b'1', b'2', b'3'])
            client.assertReceived(ERR_WRONG_NUM_ARGS)

            # Bad num args for done:
            client.send_multipart([b'done', b'1', b'2', b'3'])
            client.assertReceived(ERR_WRONG_NUM_ARGS)

            # Bad num args for log. No response, but we test the server doesn't crash.
            client.send_multipart([b'log', b'1', b'2'])
            # Still running?
            client.send(b'hello')
            client.assertReceived(b'hello')

            # Bad filepath (contains nulls):
            client.send_multipart([b'check_access', b'\x00'])
            client.assertReceived(ERR_BAD_ENCODING)

            # Bad filepath (not UTF8 encoded):
            client.send_multipart([b'check_access', b'\xff'])
            client.assertReceived(ERR_BAD_ENCODING)

    @pytest.mark.skipif(os.name == 'nt', reason='Skip on Windows')
    def test_no_access(self):
        with self.client(None) as client:
            client.send_multipart([b'check_access', b'/test.log'])
            reply = client.recv()
            # The root directory is read-only on macOS and not writable on Linux:
            self.assertTrue(
                b'[Errno 13] Permission denied' in reply
                or b'[Errno 30] Read-only file system' in reply,
                reply,
            )

    @pytest.mark.skipif(os.name == 'nt', reason='Skip on Windows')
    def test_cant_create_files(self):
        os.mkdir('testdir')
        os.system('touch testdir/foo.log')
        os.system('chmod -w testdir')
        with self.client(None) as client:
            client.send_multipart([b'check_access', b'testdir/foo.log'])
            self.assertIn(b'[Errno 13] Permission denied', client.recv())


    def test_access(self):
        os.mkdir('testdir')
        with self.client(None) as client:
            client.send_multipart([b'check_access', b'testdir/foo.log'])
            client.assertReceived(b'ok')

    def test_log(self):
        os.mkdir('testdir')
        with self.client(None) as client:

            client.send_multipart([b'check_access', b'testdir/foo.log'])
            client.assertReceived(b'ok')

            msg = "test message"
            client.send_multipart(
                [b'log', client.client_id, b'testdir/foo.log', msg.encode('utf8')]
            )

            # Since things are asynchronous, we need to get a response to something to
            # know that our logging request was handled. Also, this will have the server
            # close the file so that its contents will be flushed.
            client.send_multipart([b'done', client.client_id, b'testdir/foo.log'])
            client.assertReceived(b'ok')

            with open('testdir/foo.log', 'r') as f:
                self.assertEqual(f.read(), msg + '\n')

if __name__ == '__main__':
    pytest.main([__file__, '-v'])
