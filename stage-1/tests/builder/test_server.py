"""HTTP framing: every reply, including protocol-level refusals, is a complete JSON response."""
import json
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from exposure.server import Server  # pylint: disable=wrong-import-position
from exposure.service import Service  # pylint: disable=wrong-import-position


@pytest.fixture(name="port")
def running_server(tmp_path):
    server = Server(("127.0.0.1", 0), Service(str(tmp_path / "journal.jsonl")))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def exchange(port: int, raw: bytes) -> tuple[bytes, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(raw)
        sock.shutdown(socket.SHUT_WR)
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    return head, body


@pytest.mark.parametrize("raw,status,code", [
    (b"GET /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", b"200", None),
    (b"OPTIONS /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", b"404", "not_found"),
    (b"BREW /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", b"404", "not_found"),
    (b"POST /releases HTTP/1.1\r\nHost: x\r\nContent-Length: \xc2\xb2\r\n\r\n", b"422",
     "validation_failed"),
    (b"POST /releases HTTP/1.1\r\nHost: x\r\nContent-Length: " + b"9" * 400 + b"\r\n\r\n",
     b"422", "validation_failed"),
])
def test_reply_is_framed_json(port, raw, status, code):
    head, body = exchange(port, raw)
    assert head.split(b" ")[1] == status
    length = int(next(line.split(b":")[1] for line in head.split(b"\r\n")
                      if line.lower().startswith(b"content-length")))
    assert len(body) == length
    parsed = json.loads(body)
    if code is not None:
        assert parsed["error"]["code"] == code


def test_head_has_headers_only(port):
    head, body = exchange(port, b"HEAD /nothing HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    assert head.split(b" ")[1] == b"404" and body == b""


def test_chunked_body_is_read(port):
    body = b'{"teams":[],"deployments":[],"feed_token":"f","scanner_token":"s","ops_token":"o"}'
    chunks = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
    head, _ = exchange(port, b"POST /_test/reset HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n" + chunks)
    assert head.split(b" ")[1] == b"204"


def test_malformed_chunk_is_refused(port):
    head, body = exchange(port, b"POST /releases HTTP/1.1\r\nHost: x\r\n"
                                b"Transfer-Encoding: chunked\r\n\r\nzz\r\n")
    assert head.split(b" ")[1] == b"422"
    assert json.loads(body)["error"]["code"] == "validation_failed"


@pytest.mark.parametrize("line", [b"garbage", b"GET /health HTTP/9"])
def test_unreadable_request_line_gets_json(port, line):
    head, body = exchange(port, line + b"\r\n\r\n")
    assert head.split(b" ")[1] in (b"400", b"505")
    assert json.loads(body)["error"]["code"] == "validation_failed"


def test_versionless_request_line_gets_a_full_reply(port):
    head, body = exchange(port, b"GET /health\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200") and json.loads(body) == {"status": "ok"}
