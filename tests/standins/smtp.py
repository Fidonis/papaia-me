"""An in-process SMTP sink standing in for the platform's mail relay.

It speaks the plain SMTP the relay speaks inside the stack (no login, no TLS):
greeting, EHLO or HELO, MAIL FROM, RCPT TO, DATA and QUIT, and keeps every
message it accepted with its envelope. `refuse` makes it answer MAIL FROM with
a permanent error, `silent` makes it accept the connection and never greet (a
relay that hangs). Nothing here leaves the loopback interface.
"""

from __future__ import annotations

import socket
import socketserver
import threading
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import EmailMessage
from types import TracebackType


@dataclass
class Received:
    sender: str
    recipients: list[str]
    data: bytes

    @property
    def message(self) -> EmailMessage:
        parsed = message_from_bytes(self.data, policy=policy.default)
        assert isinstance(parsed, EmailMessage)
        return parsed


@dataclass
class SmtpSink:
    received: list[Received] = field(default_factory=list)
    connections: int = 0
    refuse: bool = False
    silent: bool = False
    host: str = "127.0.0.1"
    port: int = 0
    _server: socketserver.ThreadingTCPServer | None = None
    _thread: threading.Thread | None = None
    _release: threading.Event = field(default_factory=threading.Event)

    def __enter__(self) -> SmtpSink:
        sink = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                sink.connections += 1
                if sink.silent:
                    sink._release.wait(30)
                    return
                sink._session(self.rfile, self.wfile)

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        server = socketserver.ThreadingTCPServer((self.host, 0), Handler)
        server.daemon_threads = True
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._release.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def free_port(self) -> int:
        """A loopback port nothing listens on (a relay that refuses the connection)."""
        with socket.socket() as probe:
            probe.bind((self.host, 0))
            return int(probe.getsockname()[1])

    def _session(self, rfile: object, wfile: object) -> None:
        reader = rfile
        writer = wfile

        def say(line: str) -> None:
            writer.write((line + "\r\n").encode())  # type: ignore[attr-defined]
            writer.flush()  # type: ignore[attr-defined]

        say("220 sink.test ESMTP")
        sender = ""
        recipients: list[str] = []
        while True:
            raw = reader.readline()  # type: ignore[attr-defined]
            if not raw:
                return
            line = raw.decode("ascii", "replace").rstrip("\r\n")
            verb = line[:4].upper()
            if verb in ("EHLO", "HELO"):
                say("250 sink.test")
            elif verb == "MAIL":
                if self.refuse:
                    say("554 5.7.1 refused")
                    continue
                sender = line.split(":", 1)[1].strip().split()[0].strip("<>")
                recipients = []
                say("250 ok")
            elif verb == "RCPT":
                recipients.append(line.split(":", 1)[1].strip().strip("<>"))
                say("250 ok")
            elif verb == "DATA":
                say("354 go on")
                chunks: list[bytes] = []
                while True:
                    part = reader.readline()  # type: ignore[attr-defined]
                    if not part or part in (b".\r\n", b".\n"):
                        break
                    chunks.append(part[1:] if part.startswith(b"..") else part)
                self.received.append(Received(sender, list(recipients), b"".join(chunks)))
                say("250 queued")
            elif verb == "RSET":
                sender, recipients = "", []
                say("250 ok")
            elif verb == "NOOP":
                say("250 ok")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("502 not implemented")
