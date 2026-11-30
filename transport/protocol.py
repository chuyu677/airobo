"""Line-delimited JSON (JSONL) protocol codec for PC <-> Robot transport.

Implements fixtures/README.md & transport/README.md:
- Protocol version check (`v == 1`)
- Max line byte length guard (`MAX_LINE_BYTES = 65536`)
- Message type validation (`observation`, `request`, `ack`, `hello`)
"""

from __future__ import annotations

import json
import socket
from typing import Any

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 65536
VALID_TYPES = {"hello", "observation", "request", "ack"}


class ProtocolError(ValueError):
    """Raised when an incoming or outgoing JSONL message is malformed."""


def encode_message(msg: dict[str, Any]) -> bytes:
    if msg.get("v") != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version: {msg.get('v')}")
    if msg.get("type") not in VALID_TYPES:
        raise ProtocolError(f"Unsupported message type: {msg.get('type')}")
    raw = (json.dumps(msg, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > MAX_LINE_BYTES:
        raise ProtocolError(f"Message exceeds MAX_LINE_BYTES ({len(raw)} > {MAX_LINE_BYTES})")
    return raw


def decode_message(line: bytes) -> dict[str, Any]:
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError(f"Line exceeds MAX_LINE_BYTES ({len(line)} > {MAX_LINE_BYTES})")
    try:
        msg = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"Invalid JSONL frame: {exc}") from exc
    if not isinstance(msg, dict):
        raise ProtocolError("JSONL frame must decode to a JSON object")
    if msg.get("v") != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version: {msg.get('v')}")
    if msg.get("type") not in VALID_TYPES:
        raise ProtocolError(f"Unsupported message type: {msg.get('type')}")
    return msg


class JsonlSocket:
    """Thin buffered newline-delimited JSON wrapper around a TCP socket."""

    def __init__(self, sock: socket.socket, timeout: float = 5.0) -> None:
        self.sock = sock
        self.sock.settimeout(timeout)
        self._buf = bytearray()

    def send(self, msg: dict[str, Any]) -> None:
        self.sock.sendall(encode_message(msg))

    def recv(self) -> dict[str, Any] | None:
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                if not line:
                    continue
                return decode_message(line)
            if len(self._buf) > MAX_LINE_BYTES:
                raise ProtocolError("Receive buffer exceeded MAX_LINE_BYTES without newline")
            chunk = self.sock.recv(4096)
            if not chunk:
                return None
            self._buf.extend(chunk)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
