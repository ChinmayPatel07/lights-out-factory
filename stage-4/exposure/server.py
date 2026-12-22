"""HTTP front end: a threaded standard-library server on 0.0.0.0:$PORT."""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .service import Request, Service

MAX_BODY = 64 * 1024 * 1024
# A stage-1 export lists a whole quarter's journal uncompressed, so an import may be far larger.
MAX_IMPORT_BODY = 1024 * 1024 * 1024


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256
    allow_reuse_address = True

    def __init__(self, address, service: Service):
        super().__init__(address, Handler)
        self.service = service


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # small replies must not wait for the peer's delayed ACK
    server: Server

    def do_GET(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_POST(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_PUT(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_PATCH(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_DELETE(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_OPTIONS(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def do_HEAD(self) -> None:  # pylint: disable=invalid-name
        self._serve()

    def send_error(self, code, message=None, explain=None) -> None:
        """Protocol-level refusals (bad request line, unknown method) in the §4 error shape;
        an unsupported method is an unknown route (D-9)."""
        if code == 501:
            code, error = 404, "not_found"
        else:
            error = "validation_failed" if code < 500 else "internal"
        body = json.dumps({"error": {"code": error, "message": message or "bad request"}})
        self.close_connection = True
        self._send(code, body.encode("utf-8"))

    def _serve(self) -> None:
        body = self._read_body()
        if body is None:
            self._send(422, b'{"error":{"code":"validation_failed",'
                            b'"message":"the request body is not readable"}}')
            self.close_connection = True
            return
        url = urlsplit(self.path)
        headers = {name.lower(): value for name, value in self.headers.items()}
        response = self.server.service.handle(
            Request(self.command, url.path, url.query, headers, body))
        self._send(response.status, response.body, response.content_type)

    def _read_body(self) -> bytes | None:
        """The request body by Content-Length or chunked encoding; None when unreadable."""
        limit = MAX_IMPORT_BODY if urlsplit(self.path).path == "/_test/import" else MAX_BODY
        if self.headers.get("Transfer-Encoding", "").strip().lower() == "chunked":
            return self._read_chunked(limit)
        length = self.headers.get("Content-Length", "0")
        if not (length.isascii() and length.isdigit() and len(length) <= 12) \
                or int(length) > limit:
            return None
        return self.rfile.read(int(length))

    def _read_chunked(self, limit: int) -> bytes | None:
        body = bytearray()  # appending to bytes would copy the whole body per chunk
        while True:
            size_line = self.rfile.readline(1024).split(b";", 1)[0].strip()
            try:
                size = int(size_line, 16)
            except ValueError:
                return None
            if size < 0 or len(body) + size > limit:
                return None
            if size == 0:
                while self.rfile.readline(1024).strip():  # trailers end with a blank line
                    pass
                return bytes(body)
            body += self.rfile.read(size)
            if self.rfile.read(2) != b"\r\n":
                return None

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        if self.request_version == "HTTP/0.9":  # a bare or unreadable request line: answer 1.1
            self.request_version = self.protocol_version
            self.close_connection = True
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        # Headers, blank line and body leave in one write (end_headers would flush early).
        self._headers_buffer.append(b"\r\n")
        if status != 204 and self.command != "HEAD":
            self._headers_buffer.append(body)
        self.flush_headers()

    def log_message(self, format, *args) -> None:  # pylint: disable=redefined-builtin
        """Quiet: one line per request would cost more than it tells."""


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    data_dir = os.environ.get("DATA_DIR", "/var/lib/exposure")
    service = Service(os.path.join(data_dir, "journal.jsonl"))
    server = Server(("0.0.0.0", port), service)
    print(json.dumps({"listening": port, "data_dir": data_dir}), file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
