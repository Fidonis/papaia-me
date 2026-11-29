"""A registry stand-in behind real mutual TLS on 127.0.0.1 (an ephemeral port).

It asks every caller for a client certificate of the stand-in platform CA, as
the registry does, records the common name of the certificate it was shown and
answers `GET /api/v1/me/accounts` with an empty list. A caller without a
certificate fails in the handshake and never reaches a handler.
"""

from __future__ import annotations

import json
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from standins.pki import Pki


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        peer = self.connection.getpeercert()
        subject = dict(item[0] for item in (peer or {}).get("subject", ()))
        self.server.peers.append(str(subject.get("commonName", "")))
        body = json.dumps({"accounts": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    peers: list[str]


@contextmanager
def tls_registry(pki: Pki) -> Iterator[tuple[str, list[str]]]:
    """The address of a running stand-in and the common names it was shown."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pki.server_cert, pki.server_key)
    context.load_verify_locations(pki.ca)
    context.verify_mode = ssl.CERT_REQUIRED
    server = _Server(("127.0.0.1", 0), _Handler)
    server.peers = []
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}", server.peers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
