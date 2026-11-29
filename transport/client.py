"""Persistent, bounded line protocol. A new connection starts a fresh session."""
import json
import socket
import time

from transport.robot import encode


class Link:
    def __init__(self, host, port, timeout=.6):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.stream = self.sock.makefile("rb")
        self.counter = 0

    def exchange(self, kind, **fields):
        t = time.perf_counter()
        self.sock.sendall(encode(dict(v=1, type=kind, **fields)))
        line = self.stream.readline(4097)
        if not line.endswith(b"\n") or len(line) > 4096:
            raise ConnectionError("incomplete or oversized response")
        result = json.loads(line)
        if not isinstance(result, dict) or result.get("v") != 1:
            raise ValueError("invalid robot reply")
        return result, (time.perf_counter()-t)*1000

    def poll(self):
        obs, rtt = self.exchange("poll")
        if obs["type"] != "observation":
            raise ValueError("unexpected reply")
        return obs, rtt

    def request(self, obs, intent):
        self.counter += 1
        reply, _ = self.exchange("request", session=obs["session"], seq=obs["seq"],
                                 id=self.counter, intent=intent)
        if reply.get("id") != self.counter or reply.get("session") != obs["session"]:
            raise ValueError("misassociated reply")
        return reply

    def close(self):
        self.stream.close()
        self.sock.close()
