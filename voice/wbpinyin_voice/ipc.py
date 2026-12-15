"""Unix-socket IPC helpers (JSON-lines protocol over AF_UNIX).

Two endpoints live under $XDG_RUNTIME_DIR/wbpinyin/:
  engine.sock  - the IBus engine component process (text injection endpoint)
  daemon.sock  - the voice daemon (toggle/status/transcribe endpoint)

The engine's Ctrl+Alt+V and the wbpinyin-voice CLI are clients of daemon.sock;
the voice daemon is a client of engine.sock. Sockets are 0600 in a 0700 dir,
so only the same user can talk to them.
"""

import json
import os
import socket

from gi.repository import GLib

SOCKET_DIR = os.path.join(
    os.environ.get('XDG_RUNTIME_DIR') or '/tmp', 'wbpinyin')
ENGINE_SOCK = os.path.join(SOCKET_DIR, 'engine.sock')
DAEMON_SOCK = os.path.join(SOCKET_DIR, 'daemon.sock')


def ensure_dir():
    os.makedirs(SOCKET_DIR, exist_ok=True)
    try:
        os.chmod(SOCKET_DIR, 0o700)
    except OSError:
        pass


class UnixLineServer:
    """JSON-lines server on a unix socket, driven by the GLib main loop.

    on_line(sock, obj) receives the decoded request and may return a
    JSON-serialisable response object (sent back as one line).
    """

    def __init__(self, path, on_line):
        self.path = path
        self.on_line = on_line
        self._srv = None
        self._listen_source = 0
        self._conns = {}  # fd -> [sock, bytearray]

    def start(self):
        ensure_dir()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.path)
        srv.listen(16)
        srv.setblocking(False)
        self._srv = srv
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._listen_source = GLib.io_add_watch(
            srv.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN,
            self._accept)

    def stop(self):
        if self._listen_source:
            GLib.source_remove(self._listen_source)
            self._listen_source = 0
        for fd in list(self._conns):
            self._close(fd)
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
            self._srv = None
        try:
            os.unlink(self.path)
        except (FileNotFoundError, OSError):
            pass

    # -- internals ---------------------------------------------------------

    def _accept(self, fd, cond):
        while True:
            try:
                conn, _ = self._srv.accept()
            except (BlockingIOError, InterruptedError):
                return True
            except OSError:
                return False
            conn.setblocking(False)
            cfd = conn.fileno()
            self._conns[cfd] = [conn, bytearray()]
            GLib.io_add_watch(cfd, GLib.PRIORITY_DEFAULT,
                              GLib.IOCondition.IN, self._read)

    def _read(self, fd, cond):
        entry = self._conns.get(fd)
        if entry is None:
            return False
        conn, buf = entry
        try:
            data = conn.recv(65536)
        except (BlockingIOError, InterruptedError):
            return True
        except OSError:
            data = b''
        if not data:
            self._close(fd)
            return False
        buf.extend(data)
        while True:
            idx = buf.find(b'\n')
            if idx < 0:
                break
            line = bytes(buf[:idx])
            del buf[:idx + 1]
            try:
                obj = json.loads(line.decode('utf-8'))
            except (ValueError, UnicodeDecodeError):
                continue
            try:
                resp = self.on_line(conn, obj)
            except Exception:  # noqa: BLE001
                resp = {'ok': False, 'error': 'handler error'}
            if resp is not None:
                try:
                    conn.sendall((json.dumps(resp, ensure_ascii=False)
                                  + '\n').encode('utf-8'))
                except OSError:
                    self._close(fd)
                    return False
        return True

    def _close(self, fd):
        entry = self._conns.pop(fd, None)
        if entry:
            try:
                entry[0].close()
            except OSError:
                pass


def unix_call(path, payload, timeout=3.0):
    """One-shot client call; returns the parsed response dict or {} on failure."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
        sock.sendall((json.dumps(payload, ensure_ascii=False)
                      + '\n').encode('utf-8'))
        buf = bytearray()
        while b'\n' not in buf:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            buf.extend(data)
        line = bytes(buf).split(b'\n', 1)[0]
        return json.loads(line.decode('utf-8')) if line else {}
    except OSError:
        return {}
    finally:
        sock.close()