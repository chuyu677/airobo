"""Line-delimited JSON (JSONL) protocol codec for PC <-> Robot transport.

Implements fixtures/README.md & transport/README.md:
- Strict integer protocol version check (`type(v) is int and v == 1`)
- Max line byte length guard (`MAX_LINE_BYTES = 16384`, 16 KiB)
- Rejects non-finite JSON constants (`NaN`, `Infinity`)
- Message type validation (`observation`, `request`, `ack`, `hello`)
"""

from __future__ import annotations

import json
import socket
import threading
import queue
from typing import Any

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 16384
VALID_TYPES = frozenset({"hello", "observation", "request", "ack"})


class ProtocolError(ValueError):
    """Raised when an incoming or outgoing JSONL message is malformed."""


def _reject_nonfinite(constant: str) -> Any:
    raise ProtocolError(f"Non-finite JSON constant not allowed: {constant}")


def encode_message(msg: dict[str, Any]) -> bytes:
    if not isinstance(msg, dict):
        raise ProtocolError("Message must be a dict")
    if type(msg.get("v")) is not int or msg.get("v") != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version: {msg.get('v')!r}")
    if type(msg.get("type")) is not str or msg["type"] not in VALID_TYPES:
        raise ProtocolError(f"Unsupported message type: {msg.get('type')!r}")
    try:
        raw = (json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Non-serializable JSON message: {exc}") from exc
    if len(raw) > MAX_LINE_BYTES:
        raise ProtocolError(f"Message exceeds MAX_LINE_BYTES ({len(raw)} > {MAX_LINE_BYTES})")
    return raw


def decode_message(line: bytes) -> dict[str, Any]:
    if len(line) > MAX_LINE_BYTES:
        raise ProtocolError(f"Line exceeds MAX_LINE_BYTES ({len(line)} > {MAX_LINE_BYTES})")
    try:
        msg = json.loads(line.decode("utf-8"), parse_constant=_reject_nonfinite)
    except (UnicodeDecodeError, json.JSONDecodeError, ProtocolError, RecursionError) as exc:
        raise ProtocolError(f"Invalid JSONL frame: {exc}") from exc
    if not isinstance(msg, dict):
        raise ProtocolError("JSONL frame must decode to a JSON object")
    if type(msg.get("v")) is not int or msg.get("v") != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version: {msg.get('v')!r}")
    if type(msg.get("type")) is not str or msg["type"] not in VALID_TYPES:
        raise ProtocolError(f"Unsupported message type: {msg.get('type')!r}")
    return msg


class JsonlSocket:
    """Thread-safe buffered newline-delimited JSON wrapper around a TCP socket."""

    def __init__(self, sock: socket.socket, timeout: float = 5.0) -> None:
        self.sock = sock
        self.sock.settimeout(timeout)
        self._buf = bytearray()
        self._send_lock = threading.Lock()

    def send(self, msg: dict[str, Any]) -> None:
        encoded = encode_message(msg)
        with self._send_lock:
            self.sock.sendall(encoded)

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
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class QueuedLink:
    """FIFO output lets the state machine enqueue ACKs without blocking on TCP."""

    def __init__(self, link, capacity=64):
        self.link = link
        self.outbox = queue.Queue(maxsize=capacity)
        self.closed = threading.Event()
        self.worker = threading.Thread(target=self._write, daemon=True)
        self.worker.start()

    def send(self, message):
        encode_message(message)
        if self.closed.is_set():
            raise ConnectionError("connection closed")
        try:
            self.outbox.put_nowait(message)
        except queue.Full:
            self.close()
            raise ConnectionError("slow client output queue full")

    def recv(self):
        return self.link.recv()

    def _write(self):
        try:
            while not self.closed.is_set():
                try:
                    message = self.outbox.get(timeout=.1)
                except queue.Empty:
                    continue
                self.link.send(message)
        except (OSError, ProtocolError):
            self.close()

    def close(self):
        self.closed.set()
        self.link.close()
