"""Malformed HTTP framing still gets the error shape, never a dropped connection."""
import socket

import pytest


@pytest.mark.parametrize("length", [b"\xb2", b"1" * 5000, b"-1", b"abc"])
def test_unusable_content_length_is_refused(api, length):
    with socket.create_connection((api.host, api.port), timeout=5) as conn:
        conn.sendall(b"POST /releases HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
                     b"Content-Length: " + length + b"\r\n\r\n")
        answer = b""
        while chunk := conn.recv(4096):
            answer += chunk
    assert answer.startswith(b"HTTP/1.1 422"), answer[:200]
    assert b'"validation_failed"' in answer
