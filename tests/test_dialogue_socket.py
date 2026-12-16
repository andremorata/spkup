"""Exercise real PyObjC callback signatures against a local, unauthenticated socket."""

import base64
import hashlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Foundation")


@pytest.fixture
def server():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            paths.append(self.path)
            if self.path == "/redirect":
                self.send_response_only(302)
                self.send_header("Location", url + "/other")
                self.send_header("Content-Length", "0")
                self.end_headers()
                self.close_connection = True
                return
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1(key.encode()).digest()).decode()
            self.send_response_only(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            self.close_connection = True
            self.connection.settimeout(3)
            if self.path == "/ok":
                frame = b'{"is_final":true}'
                self.wfile.write(bytes([0x81, len(frame)]) + frame)
            try:
                while self.connection.recv(1024):
                    pass
            except (TimeoutError, ConnectionError):
                pass

    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        url = f"ws://127.0.0.1:{http.server_port}"
        thread = threading.Thread(target=http.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield url, paths
        finally:
            http.shutdown()
            thread.join()


def test_native_dialogue_callbacks(server):
    from spkup.dialogue_socket import DialogueSocket

    url, _ = server
    socket = DialogueSocket(url + "/ok", 3)
    try:
        socket.send({"voices": ["synthetic"]})
        assert socket.receive() == {"is_final": True}
    finally:
        socket.cancel()


def test_native_dialogue_rejects_redirect(server):
    from spkup.dialogue_socket import DialogueSocket

    url, paths = server
    socket = DialogueSocket(url + "/redirect", 3)
    try:
        with pytest.raises(ConnectionError):
            socket.send({"voices": ["synthetic"]})
            socket.receive()
        assert paths == ["/redirect"]
    finally:
        socket.cancel()


def test_native_dialogue_receive_timeout(server):
    from spkup.dialogue_socket import DialogueSocket

    url, _ = server
    socket = DialogueSocket(url + "/held", 1)
    try:
        socket.send({"voices": ["synthetic"]})
        with pytest.raises((TimeoutError, ConnectionError)):
            socket.receive()
    finally:
        socket.cancel()
