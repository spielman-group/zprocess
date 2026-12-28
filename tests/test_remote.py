import sys
import subprocess
import runpy
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import pytest
import zmq

THIS_DIR = Path(__file__).absolute().parent

# Add project root to import path
PROJECT_ROOT = THIS_DIR.parent
if PROJECT_ROOT not in [Path(s).absolute() for s in sys.path]:
    sys.path.insert(0, str(PROJECT_ROOT))

from zprocess.remote.server import RemoteProcessServer
from zprocess.remote import RemoteProcessClient, PROTOCOL_VERSION
from zprocess.process_tree import ProcessTree, Process

class TestProcess(Process):
    def run(self):
        item = self.from_parent.get()
        self.to_parent.put(item)


@pytest.mark.parametrize(
    'path', [f'{__name__}.TestProcess', f'{__name__}.TestProcess'.encode()],
    ids=['text', 'bytes'],
)
def test_worker_import_path(path):
    tree = ProcessTree()
    tree.from_parent = Mock()
    tree.to_parent = Mock()
    payload = b'\x00\xff'
    tree.from_parent.get.side_effect = [(None, None, None), path, ((), {}), payload]
    with patch.object(ProcessTree, 'connect_to_parent', return_value=tree):
        runpy.run_module('zprocess.process_class_wrapper', run_name='__main__')
    tree.to_parent.put.assert_called_with(payload)


def test_curses_displays_byte_arguments():
    pytest.importorskip('curses')
    from zprocess.remote import curses_server

    args = [sys.executable, '-I', '-B', '-S', '-c', b'pass']
    with subprocess.Popen(args) as child:
        child.wait(timeout=5)
        server = Mock(
            children={child.pid: child}, parents={child.pid: 'localhost'}, orphans=set()
        )
        with patch.object(curses_server, 'curses') as terminal:
            terminal.color_pair.return_value = terminal.A_BOLD = 0
            lines = curses_server.RemoteProcessServerCurses.get_lines(server)
        assert lines[1][-1][0].endswith('-c pass"')
        assert child.args[-1] == b'pass'


class ZprocessRemoteTests(unittest.TestCase):
    def setUp(self):
        # Run the server on a random port on localhost:
        self.server = RemoteProcessServer(bind_address='tcp://127.0.0.1', silent=True)
        self.port = self.server.port
        self.client = RemoteProcessClient(host='localhost', port=self.port)
        self.process_tree = ProcessTree()

    def tearDown(self):
        self.server.shutdown()
        self.server = None
        self.port = None
        self.client = None
        self.process_tree = None

    def test_hello(self):
        result = self.client.say_hello()
        self.assertEqual(result, 'hello')

    def test_protocol(self):
        result = self.client.get_protocol()
        self.assertEqual(result, PROTOCOL_VERSION)

    def test_basic_process(self):
        proc = Process(
            self.process_tree,
            remote_process_client=self.client,
            # Give by import path relative to zprocess project directory where tests are running from
            subclass_fullname='tests.test_remote.TestProcess',
        )
        to_child, from_child = proc.start()
        self.assertEqual(to_child.sock.type, zmq.PAIR)
        to_child.put('hello')
        self.assertEqual(from_child.get(), 'hello')

    def test_legacy_server_process(self):
        """A remote process server with protocol version 1.0.0 starts children that
        connect with PUSH and PULL sockets, so the parent binds those"""
        self.client.get_protocol = lambda **kwargs: '1.0.0'
        proc = Process(
            self.process_tree,
            remote_process_client=self.client,
            subclass_fullname='tests.test_remote.TestProcess',
        )
        to_child, from_child = proc.start()
        self.assertEqual(to_child.sock.type, zmq.PUSH)
        to_child.put('hello')
        self.assertEqual(from_child.get(), 'hello')

if __name__ == '__main__':
    pytest.main([__file__, '-v'])
