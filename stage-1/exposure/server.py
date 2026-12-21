"""HTTP front end: a threaded standard-library server on 0.0.0.0:$PORT."""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .service import Request, Service

MAX_BODY = 64 * 1024 * 1024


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
        length = self.headers.get("Content-Length", "0")
        if not (length.isascii() and length.isdigit() and len(length) <= 12) \
                or int(length) > MAX_BODY:
            self._send(422, b'{"error":{"code":"validation_failed",'
                            b'"message":"a body needs a valid Content-Length"}}')
            self.close_connection = True
            return
        body = self.rfile.read(int(length))
        url = urlsplit(self.path)
        headers = {name.lower(): value for name, value in self.headers.items()}
        response = self.server.service.handle(
            Request(self.command, url.path, url.query, headers, body))
        self._send(response.status, response.body)

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json")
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
